"""Stage 6b batch quote, atomic parent reservation, sequential A/B/C incremental render & recovery.

Strict guarantees:
- Offline simulation only (requires WEB_FAKE_PIPELINE=1 and SCENE_RENDER_WORKSPACES opt-in).
- Read-only quotes, lists, and reconciliation remain available even when generation is disabled.
- All money arithmetic uses integer cents (Decimal ROUND_HALF_UP -> int cents), never binary floats.
- One parent UsageCharge(kind="experiment_batch") per batch; child actions & audit SceneOrders never double-hold.
- Shared actions are deduplicated by action_key with a single billing owner_label.
- Dry voice tracks are strictly separated from mixed tracks (mixed audio is never reused as dry voice).
- Conservation invariant always holds: total_limit_cents == settled_cents + unverified_cents + released_cents + frozen_cents.
- Never modifies R, Studio selection, 4b, 4d, 5e, publish_records, or imports.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import time
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from config.settings import get_settings
from db import connection
from db.models import (
    Experiment,
    ExperimentBatch,
    ExperimentBatchAction,
    ExperimentVariant,
    SceneBranch,
    SceneOrder,
    SceneRevision,
    UsageCharge,
    WebAsset,
    WebProject,
    Workspace,
)
from layers.L3_visual.providers.fake_scene import FakeSceneProvider
from layers.L3_visual.providers.kling_scene import encode_shots
from layers.L3_visual.scene_contract import Shot, fingerprint
from services.accounts import context, usage
from services.accounts.purchase_risk import (
    billing_flags as _billing_flags,
    closed_without_delivery,
    contradicts_closure,
    disputed_attempt as _disputed_attempt,
    historical_dispute as _historical_dispute,
    needs_projection,
    unprojected_batches,
)
from services.accounts.store import lock_workspace_availability
from services.generation import (
    experiments as exp_mod,
    graph,
    scene_budget as budget,
    scene_composition as comp,
    scene_graph as sg,
    scene_music,
    scene_store as store,
    subjects,
)
from services.generation.fakes import is_fake_pipeline_enabled
from services.generation.gate import QueueBusy, get_generation_queue
from services.generation.web_notifier import append_project_event, resolve_safe_asset_path

log = logging.getLogger(__name__)

RULE_VERSION = "exp-batch-v1"
RATE_VERSION = "offline-cents-v1"
ACTIVE_STATUSES = ("queued", "running")
_batch_workers: dict[str, asyncio.Task] = {}
# Only coalesce in-flight reads in this event loop. Correctness across processes
# comes from the attempt identity and row locks at writeback, never this set.
_polling: set[tuple] = set()

# Optional test hook: callable(event_name, batch_id, action_key, action_dict) -> None (or raise)
_fault_hook: Callable[[str, str, str, dict[str, Any]], Any] | None = None
_tts_call_log: list[dict[str, str]] = []


def set_fault_hook(hook: Callable[[str, str, str, dict[str, Any]], Any] | None) -> None:
    global _fault_hook
    _fault_hook = hook


def clear_tts_call_log() -> None:
    _tts_call_log.clear()


def get_tts_call_log() -> list[dict[str, str]]:
    return list(_tts_call_log)


def to_cents(value: Any) -> int:
    if value is None:
        return 0
    d = Decimal(str(value))
    return int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def cents_decimal(cents: int) -> Decimal:
    return (Decimal(int(cents)) / Decimal(100)).quantize(Decimal("0.0001"))


def cents_yuan(cents: int) -> float:
    return float((Decimal(int(cents)) / Decimal(100)).quantize(Decimal("0.01")))


def _text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


LEASE_TTL_SEC = 60
LEASE_HEARTBEAT_SEC = 10


def _new_lease(prev: dict[str, Any] | None = None) -> dict[str, Any]:
    """Mint a new cross-process execution lease with a strictly increasing fencing token (P1-01)."""
    now = datetime.now(timezone.utc)
    prev_tok = int((prev or {}).get("token") or 0)
    host = socket.gethostname()
    pid = os.getpid()
    return {
        "owner": f"{host}:{pid}:{uuid4().hex[:12]}",
        "host": host,
        "pid": pid,
        "token": prev_tok + 1,
        "heartbeat_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=LEASE_TTL_SEC)).isoformat(),
    }


def _renew_lease(lease: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {
        **lease,
        "heartbeat_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=LEASE_TTL_SEC)).isoformat(),
    }


def _revoke_lease(prev: dict[str, Any] | None) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    prev_tok = int((prev or {}).get("token") or 0)
    return {
        "owner": None,
        "host": None,
        "pid": None,
        "token": prev_tok + 1,
        "heartbeat_at": now.isoformat(),
        "expires_at": None,
    }


def _lease_matches(batch: ExperimentBatch, lease_token: int | None) -> bool:
    if lease_token is None:
        return True
    cur = (batch.outcome or {}).get("lease") or {}
    return int(cur.get("token") or 0) == int(lease_token)


def _is_api_ok_code(code: Any) -> bool:
    """R7 P1-07: Strict numeric 0 success code — explicitly rejects JSON booleans (False == 0 in Python!)."""
    return type(code) is int and code == 0


def _is_proven_pre_submit(a: ExperimentBatchAction) -> bool:
    """True only when durable evidence proves an action has not yet entered external submission (P1-05)."""
    rec = a.receipt or {}
    return (
        a.state == "submitting"
        and rec.get("phase") == "pre_submit"
        and not a.task_id
        and not rec.get("provider_task_id")
        and not rec.get("media")
    )


def _is_lease_alive(batch_id: str, outcome: dict[str, Any] | None) -> bool:
    """Cross-process liveness check: never release an active batch held by another live worker (P1-01)."""
    if batch_id in _batch_workers and not _batch_workers[batch_id].done():
        return True
    lease = (outcome or {}).get("lease") or {}
    if not lease or not lease.get("owner") or not lease.get("expires_at"):
        return False
    try:
        exp = datetime.fromisoformat(str(lease["expires_at"]))
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    if exp <= datetime.now(timezone.utc):
        return False
    host = lease.get("host")
    pid = lease.get("pid")
    if host == socket.gethostname() and isinstance(pid, int) and pid > 0:
        if pid == os.getpid():
            # Same process and task is NOT in _batch_workers -> definitely finished/dead.
            return False
        if os.name == "nt":
            # Windows os.kill(pid, 0) is not a read-only liveness probe.
            import _winapi

            try:
                handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
            except OSError as exc:
                return exc.winerror != 87  # ERROR_INVALID_PARAMETER for an exited PID
            try:
                return _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0
            except OSError:
                return True  # Ambiguous ownership: wait for lease expiry.
            finally:
                _winapi.CloseHandle(handle)
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            # Exact PID on this host already exited (e.g. os._exit crash) -> safe to recover immediately!
            return False
        except PermissionError:
            return True
    return True


def render_enabled() -> bool:
    return exp_mod.enabled() and store.studio_enabled() and budget.enabled() and is_fake_pipeline_enabled()


def _write_durable_provider_receipt(
    b_folder: Path,
    batch_id: str,
    action_key: str,
    attempt_no: int,
    local_task_id: str,
    provider_task_id: str,
) -> None:
    """Persist provider task ID atomically on local disk before DB receipt commit (R8 P1-04)."""
    prov_dir = b_folder / "provider"
    prov_dir.mkdir(parents=True, exist_ok=True)
    safe_key = re.sub(r"[^A-Za-z0-9_.-]+", "_", local_task_id)
    target = prov_dir / f"{safe_key}.receipt.json"
    tmp = prov_dir / f".{safe_key}.{uuid4().hex[:8]}.tmp"
    payload = {
        "batch_id": batch_id,
        "action_key": action_key,
        "attempt_no": int(attempt_no),
        "local_task_id": local_task_id,
        "provider_task_id": provider_task_id,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        with tmp.open("x", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _load_durable_provider_receipt(
    b_folder: Path,
    batch_id: str,
    arow: ExperimentBatchAction,
) -> str | None:
    """Recover exact provider_task_id from durable sidecar receipt if DB commit failed (R8 P1-04)."""
    rec = dict(arow.receipt or {})
    attempt_no = int(rec.get("attempt_no") or 1)
    candidates: list[str] = []
    if rec.get("local_task_id") and not str(rec["local_task_id"]).startswith("mock-"):
        candidates.append(str(rec["local_task_id"]))
    if arow.task_id and not str(arow.task_id).startswith("mock-"):
        candidates.append(str(arow.task_id))
    default_local = f"exp6b-{batch_id}-{arow.seq}" if attempt_no <= 1 else f"exp6b-{batch_id}-{arow.seq}-a{attempt_no}"
    if default_local not in candidates:
        candidates.append(default_local)
    prov_dir = b_folder / "provider"
    for loc_tid in candidates:
        safe_key = re.sub(r"[^A-Za-z0-9_.-]+", "_", loc_tid)
        fp = prov_dir / f"{safe_key}.receipt.json"
        if not fp.is_file():
            continue
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if (
            isinstance(data, dict) and data.get("batch_id") == batch_id
            and data.get("action_key") == arow.action_key
            and type(data.get("attempt_no")) is int and data["attempt_no"] == attempt_no
            and data.get("local_task_id") == loc_tid
            and isinstance(data.get("provider_task_id"), str)
            and data["provider_task_id"].strip()
        ):
            return data["provider_task_id"].strip()
    return None


def _is_lock_not_available(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if sqlstate == "55P03":
        return True
    msg = str(exc).lower()
    return "could not obtain lock" in msg or "lock not available" in msg or "database is locked" in msg


async def _lock_workspace(db, ws_id: str) -> Workspace | None:
    return (
        await db.execute(select(Workspace).where(Workspace.id == ws_id).with_for_update())
    ).scalar_one_or_none()


def _parse_finite_decimal(raw: Any, label: str = "费率") -> Decimal:
    try:
        d = Decimal(str(raw))
    except Exception as exc:
        raise ValueError(f"{label}不是有效数值") from exc
    if not d.is_finite():
        raise ValueError(f"{label}必须为有限数值")
    return d


class BatchQuoteRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    transition: str | None = Field(default=None, pattern=r"^(cut|fade)$")


class BatchConfirmRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    request_id: str = Field(min_length=1, max_length=80, pattern=r"^\S+$")
    quote_id: str = Field(min_length=64, max_length=64)
    input_hash: str = Field(min_length=64, max_length=64)
    rule_version: str = Field(min_length=1, max_length=32)
    rate_version: str = Field(min_length=1, max_length=32)
    maximum_cny: float = Field(ge=0, le=99_999_999.99, allow_inf_nan=False)
    transition: str | None = Field(default=None, pattern=r"^(cut|fade)$")

    @field_validator("maximum_cny", mode="before")
    @classmethod
    def checked_maximum(cls, value: Any) -> Any:
        # The persisted authorization is Numeric(12, 4), in whole spendable cents.
        amount = _parse_finite_decimal(value, "确认额度")
        if not 0 <= amount <= Decimal("99999999.99"):
            raise ValueError("确认额度必须在 0 到 99999999.99 元之间")
        if amount != amount.quantize(Decimal("0.0001")):
            raise ValueError("确认额度最多保留四位小数")
        return value


class BatchCancelRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    reason: str = Field(default="", max_length=200)


class BatchResumeRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    action_keys: list[str] | None = None


def _batch_folder(batch: ExperimentBatch) -> Path:
    root = get_settings().output_dir.resolve()
    proj_ns = hashlib.sha256(f"{batch.workspace_id}/{batch.project_id}".encode()).hexdigest()[:24]
    path = (root / "experiment_batches" / proj_ns / batch.experiment_id / batch.id).resolve()
    if not path.is_relative_to(root):
        raise ValueError("批次目录不可用")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _variant_folder(batch: ExperimentBatch, label: str) -> Path:
    if label not in ("A", "B", "C"):
        raise ValueError(f"非法变体标签：{label}")
    path = _batch_folder(batch) / label
    path.mkdir(parents=True, exist_ok=True)
    return path


def _dry_voice_index(orders: list[SceneOrder], assets: dict[str, WebAsset]) -> dict[str, dict[str, Any]]:
    """Collect ONLY verified pure dry voice tracks from completed compose orders / batch receipts.

    Mixed tracks (is_dry != True) are strictly rejected.
    """
    out: dict[str, dict[str, Any]] = {}
    ordered = sorted(
        orders,
        key=lambda o: (o.created_at or datetime.min.replace(tzinfo=timezone.utc), o.id),
        reverse=True,
    )
    for row in ordered:
        if row.status != "completed":
            continue
        dry_list = (row.outcome or {}).get("dry_voices") or []
        for dv in dry_list:
            if not isinstance(dv, dict):
                continue
            if dv.get("is_dry") is not True:
                continue
            if dv.get("voice_version", comp.DRY_VOICE_VERSION) != comp.DRY_VOICE_VERSION:
                continue
            sid = dv.get("shot_id")
            aid = dv.get("asset_id")
            sha = dv.get("sha256")
            if not sid or not aid or not sha:
                continue
            k_full = f"{sid}|{dv.get('text_hash','')}|{dv.get('voice','')}"
            dur_key = f"{k_full}|{round(float(dv.get('duration', 0)), 2):.2f}"
            asset_key = f"{dur_key}|{aid}"
            if asset_key in out:
                continue
            if aid not in assets:
                continue
            try:
                path = resolve_safe_asset_path(assets[aid].rel_path)
                if not path.is_file() or store._hash(path) != sha:
                    continue
            except (OSError, ValueError):
                continue
            rec = {**dv, "source_order_id": row.id}
            # Preserve EVERY verified distinct asset even within the exact same duration window (P2-01)!
            out[asset_key] = rec
            if dur_key not in out:
                out[dur_key] = rec
            if k_full not in out:
                out[k_full] = rec
            if sid not in out:
                out[sid] = rec
    return out


def _find_dry_voice(
    cache: dict[str, dict[str, Any]],
    shot_id: str,
    text: str,
    voice: str,
    duration: float,
) -> dict[str, Any] | None:
    th = _text_sha(text.strip())
    k_full = f"{shot_id}|{th}|{voice}"
    dur_key = f"{k_full}|{round(float(duration), 2):.2f}"
    # Prefer exact (shot, text, voice, duration) match first, then scan all compatible candidates in cache.
    candidates: list[dict[str, Any]] = []
    for key in (dur_key, k_full, shot_id):
        v = cache.get(key)
        if isinstance(v, dict):
            candidates.append(v)
    prefix = f"{k_full}|"
    for key, v in cache.items():
        if key.startswith(prefix) and isinstance(v, dict):
            candidates.append(v)
    seen_aids: set[str] = set()
    for cand in candidates:
        aid = cand.get("asset_id") or ""
        if aid in seen_aids:
            continue
        seen_aids.add(aid)
        if cand.get("is_dry") is not True:
            continue
        if cand.get("shot_id") != shot_id:
            continue
        if cand.get("text_hash") != th:
            continue
        if cand.get("voice") != voice:
            continue
        if cand.get("voice_version", comp.DRY_VOICE_VERSION) != comp.DRY_VOICE_VERSION:
            continue
        if abs(float(cand.get("duration", 0)) - duration) > 0.15:
            continue
        return cand
    return None


def _validate_rate_card(card: dict[str, Any]) -> None:
    for key in ("per_shot", "whole_scene", "exchange", "image", "check", "review", "voice", "post"):
        if key not in card:
            raise ValueError(f"缺少费率项：{key}")
        d = _parse_finite_decimal(card[key], f"费率 {key}")
        if d < 0:
            raise ValueError(f"费率 {key} 不能为负数：{d}")
        if key == "exchange" and d <= 0:
            raise ValueError("汇率 exchange 必须大于 0")


def _verify_rate_cents(raw_cny: Any, *, allow_zero: bool = False) -> int:
    d = _parse_finite_decimal(raw_cny, "金额/费率")
    if d < 0:
        raise ValueError("模拟费率或金额不能为负数")
    c = int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if c < 0 or (not allow_zero and c == 0):
        raise ValueError("模拟费率未配置或无效，无法确认新增费用上限")
    return c


def _voice_cost_cents(card: dict[str, Any], char_count: int) -> int:
    rate = _parse_finite_decimal(card["voice"], "配音费率 voice")
    if rate < 0:
        raise ValueError("配音费率不能为负数")
    if char_count <= 0:
        return 0
    raw = rate * Decimal(char_count)
    c = int((raw * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    # Any non-zero billable TTS call with a positive rate costs at least 1 cent so it is never silently free.
    if raw > 0 and c == 0:
        return 1
    return c


def _video_cost_cents(card: dict[str, Any], mode: str, seconds: int) -> int:
    rate = _parse_finite_decimal(card[mode], f"视频费率 {mode}")
    ex = _parse_finite_decimal(card["exchange"], "汇率 exchange")
    if rate < 0 or ex <= 0:
        raise ValueError("视频费率或汇率无效")
    raw = rate * ex * Decimal(seconds)
    return _verify_rate_cents(raw, allow_zero=False)


def _baseline_history_info(
    exp: Experiment,
    all_orders: list[SceneOrder],
    r_doc: dict[str, Any] | None = None,
) -> tuple[int | None, int, list[dict[str, Any]]]:
    """Compute historical paid baseline cost strictly from R's actual final/in-cut asset receipts, deduplicated."""
    unknowns: list[dict[str, Any]] = []
    known_cents = 0
    r_branch = exp.parent_branch_id
    r_asset_ids: set[str] = set()
    if exp.final_asset_id:
        r_asset_ids.add(exp.final_asset_id)
    if r_doc:
        for sc in sg.included(r_doc):
            if sc.get("whole"):
                frame = (sc["whole"].get("source") or {}).get("frame") or {}
                if frame.get("asset_id"):
                    r_asset_ids.add(frame["asset_id"])
                for m in (sc["whole"].get("assets") or []):
                    if m and m.get("asset_id"):
                        r_asset_ids.add(m["asset_id"])
            else:
                for k in sc["members"]:
                    take = sg._take(r_doc["shots"][k])
                    media = (take or {}).get("media")
                    frame = ((take or {}).get("used_source") or {}).get("frame") or {}
                    if frame.get("asset_id"):
                        r_asset_ids.add(frame["asset_id"])
                    if media and media.get("asset_id"):
                        r_asset_ids.add(media["asset_id"])

    seen_ids: set[str] = set()
    r_orders: list[SceneOrder] = []

    def _order_media_ids(o: SceneOrder) -> set[str]:
        ids: set[str] = set()
        outcome = o.outcome or {}
        if (outcome.get("media") or {}).get("asset_id"):
            ids.add(outcome["media"]["asset_id"])
        if (outcome.get("dry_voice") or {}).get("asset_id"):
            ids.add(outcome["dry_voice"]["asset_id"])
        for dv in (outcome.get("dry_voices") or []):
            if isinstance(dv, dict) and dv.get("asset_id"):
                ids.add(dv["asset_id"])
        for act in (o.actions or []):
            if not isinstance(act, dict):
                continue
            rec = act.get("receipt") or {}
            maid = (act.get("media") or rec.get("media") or {}).get("asset_id")
            if maid:
                ids.add(maid)
            dvid = (act.get("dry_voice") or rec.get("dry_voice") or {}).get("asset_id")
            if dvid:
                ids.add(dvid)
            for dv in (act.get("dry_voices") or rec.get("dry_voices") or []):
                if isinstance(dv, dict) and dv.get("asset_id"):
                    ids.add(dv["asset_id"])
        return ids

    # Pass 1: Match baseline compose/post final order and collect its actually-composed dry_voices (P2-01)!
    for o in all_orders:
        if o.id in seen_ids:
            continue
        outcome = o.outcome or {}
        final_info = outcome.get("final") or {}
        final_aid = final_info.get("asset_id")
        final_sha = final_info.get("sha256")
        if exp.final_asset_id and final_aid == exp.final_asset_id:
            if not exp.final_sha256 or not final_sha or final_sha == exp.final_sha256:
                seen_ids.add(o.id)
                r_orders.append(o)
                for dv in (outcome.get("dry_voices") or []):
                    if isinstance(dv, dict) and dv.get("asset_id"):
                        r_asset_ids.add(dv["asset_id"])
                for act in (o.actions or []):
                    if isinstance(act, dict):
                        for dv in ((act.get("receipt") or {}).get("dry_voices") or act.get("dry_voices") or []):
                            if isinstance(dv, dict) and dv.get("asset_id"):
                                r_asset_ids.add(dv["asset_id"])

    # Pass 2: Match non-final video/whole/voice child orders whose produced assets are actually in R (deduplicated).
    for o in all_orders:
        if o.id in seen_ids:
            continue
        is_child = bool((o.quote or {}).get("parent_hold"))
        outcome = o.outcome or {}
        final_aid = (outcome.get("final") or {}).get("asset_id")
        if not final_aid and (o.branch_id == r_branch or is_child):
            if _order_media_ids(o) & r_asset_ids:
                seen_ids.add(o.id)
                r_orders.append(o)

    if not r_orders:
        unknowns.append({"scope": "baseline", "field": "history_paid_cny", "reason": "未找到与 R 实际成片/入片资产匹配的历史订单回执"})
        return None, 0, unknowns
    has_missing = False
    for o in r_orders:
        outcome = o.outcome or {}
        if outcome.get("settled_cny") is None:
            has_missing = True
            unknowns.append({"scope": f"order:{o.id}", "field": "settled_cny", "reason": "历史订单缺少结算金额回执"})
        else:
            known_cents += to_cents(outcome["settled_cny"])
        if to_cents(outcome.get("additional_risk_cny") or 0) > 0:
            has_missing = True
            unknowns.append({"scope": f"order:{o.id}", "field": "additional_risk_cny",
                             "reason": f"历史尝试额外风险 ¥{outcome['additional_risk_cny']:.2f} 待核实"})
        elif to_cents(outcome.get("unverified_cny") or 0) > 0 or outcome.get("billing_status") == "unverified":
            has_missing = True
            unknowns.append({"scope": f"order:{o.id}", "field": "unverified_cny", "reason": "历史订单仍有待核实金额"})
    return (None if has_missing else known_cents), known_cents, unknowns


async def _load_experiment_bundle(db, pid: str, exp_id: str, *, lock_project: bool = False):
    owner = await exp_mod._project(db, pid, lock=lock_project)
    exp = (
        await db.execute(
            select(Experiment).filter_by(
                id=exp_id,
                workspace_id=owner.workspace_id,
                project_id=owner.id,
            )
        )
    ).scalar_one_or_none()
    if not exp:
        raise LookupError("实验不存在")
    variants = (
        await db.execute(
            select(ExperimentVariant).filter_by(
                workspace_id=owner.workspace_id,
                project_id=owner.id,
                experiment_id=exp.id,
            )
        )
    ).scalars().all()
    by_label = {v.label: v for v in variants}
    if not {"R", "A", "B", "C"}.issubset(by_label.keys()):
        raise store.Conflict("实验变体记录不完整")
    return owner, exp, by_label


def _cut_visual_units(doc: dict):
    """Yield whole scenes or individual shots in dependency order, even off the timeline."""
    owners, deps, sequence = sg.validate(doc)
    needed = {owners[k] for scene in sg.included(doc) for k in scene["members"]}
    stack = list(needed)
    while stack:
        for parent in deps[stack.pop()] - needed:
            needed.add(parent)
            stack.append(parent)
    units = {}
    for scene in doc["scenes"]:
        for k in scene["members"]:
            units[owners[k]] = scene if scene["whole"] else {**scene, "members": [k]}
    for node in sequence:
        if node in needed:
            yield node, units[node], deps[node]


def _shot_subjects(shot):
    return set(shot["refs"]).difference(shot.get("detached", ()))


def _cut_subject_ids(doc: dict) -> set[str]:
    """Only subjects of the final cut and the upstream media it actually consumes."""
    return {
        pid for _, unit, _ in _cut_visual_units(doc) for k in unit["members"]
        for pid in _shot_subjects(doc["shots"][k])
    }


def _visual_plan(doc, latest, missing, label):
    """Resolve fallbacks on a private draft before assigning any shared purchases."""
    cleared = []
    while True:
        report = sg.analyze(doc, latest, missing)
        planned = set(report["planned"])
        units = list(_cut_visual_units(doc))
        for node, scene, parents in units:
            if parents & planned:
                planned.add(node)
            if not scene["whole"]:
                take = sg._take(doc["shots"][scene["members"][0]])
                media = (take or {}).get("media")
                # Missing media is an error in analyze(), not necessarily a
                # planned replacement. Its consumers still need a fresh take.
                if not media or media["asset_id"] in missing:
                    planned.add(node)
                continue
            if node not in planned:
                continue
            available = {"latest": latest, "unavailable_assets": sorted(missing)}
            reason = budget.check_scene_material_availability(doc, scene, {**report, **available})
            if not reason:
                try:
                    encode_shots(tuple(
                        Shot(shot_id=k, seconds=doc["shots"][k]["seconds"], visual=doc["shots"][k]["visual"])
                        for k in scene["members"]
                    ))
                    continue
                except ValueError:
                    pass
            # Splitting a whole unit can change both the active members of an
            # excluded scene and the graph edges. Recompute the closure.
            scene["whole"] = None
            if reason:
                fallback = sg.analyze(doc, latest, missing)
                error = budget.check_scene_material_availability(doc, scene, {**fallback, **available})
                if error:
                    raise ValueError(f"变体 {label} 场景「{scene['name']}」无可执行路径（整场：{reason}；逐镜：{error}）")
            cleared.append(scene["id"])
            break
        else:
            return units, planned, cleared, report


def _tail_dependency(doc, shot_id, video_keys):
    upstream = doc["shots"][shot_id]["source"].get("shot")
    if not upstream:
        return {}
    if upstream in video_keys:
        return {"shot": upstream, "action_key": video_keys[upstream]}
    binding = sg.binding(doc, shot_id)
    if not binding.get("asset_id") or not binding.get("sha256"):
        raise ValueError(f"接续镜头 {shot_id} 缺少上游尾帧")
    return binding


async def build_batch_quote(
    db,
    owner,
    exp: Experiment,
    by_label: dict[str, ExperimentVariant],
    *,
    transition_override: str | None = None,
    exclude_batch: str | None = None,
) -> dict[str, Any]:
    """Single source of truth for batch action plan, reuse list, shared deduplication & integer-cent quote."""
    card = budget.rates()
    _validate_rate_card(card)
    transition = transition_override or (exp.baseline_snapshot or {}).get("final", {}).get("transition") or "cut"
    if transition not in ("cut", "fade"):
        transition = "cut"

    assets_list = await store._assets(db, owner.id)
    assets = {a.id: a for a in assets_list}
    all_orders = list(
        (
            await db.execute(
                select(SceneOrder).filter_by(workspace_id=owner.workspace_id, project_id=owner.id)
            )
        ).scalars().all()
    )
    dry_cache = _dry_voice_index(all_orders, assets)

    # Verify R baseline final file is still intact and matches frozen SHA-256.
    r_branch = await store._branch(db, owner.id, exp.parent_branch_id)
    r_rev = await store._revision(db, r_branch, exp.parent_revision)
    r_report = await store._view(db, r_branch, r_rev)
    history_paid_cents, known_history_cents, unknowns = _baseline_history_info(exp, all_orders, r_rev.snapshot)
    if not exp.final_asset_id or exp.final_asset_id not in assets:
        raise ValueError("基准成片 R 资产不存在或不属于当前项目")
    r_path = resolve_safe_asset_path(assets[exp.final_asset_id].rel_path)
    if not r_path.is_file() or store._hash(r_path) != exp.final_sha256:
        raise ValueError("基准成片 R 文件已缺失或内容已变化")

    latest_subjects = subjects.latest_versions([{"id": pid} for pid in r_rev.snapshot.get("subjects", {})])
    missing_assets = set(r_report.get("unavailable_assets") or ())
    bgm_catalog = exp_mod.load_bgm_catalog()
    baseline_bgm = (exp.baseline_snapshot or {}).get("bgm") or r_rev.snapshot.get("bgm")

    # Build deduplicated action plan across A, B, C in deterministic order.
    actions_by_key: dict[str, dict[str, Any]] = {}
    variant_summaries: dict[str, dict[str, Any]] = {}
    shared_savings_cents = 0

    def register_action(
        action_key: str,
        label: str,
        kind: str,
        target_node: str,
        limit_cents: int,
        payload: dict[str, Any],
    ) -> tuple[bool, int]:
        """Returns (is_newly_billed, limit_cents)."""
        if action_key in actions_by_key:
            act = actions_by_key[action_key]
            if label not in act["consumers"]:
                act["consumers"].append(label)
            return False, act["limit_cents"]
        actions_by_key[action_key] = {
            "action_key": action_key,
            "seq": len(actions_by_key),
            "kind": kind,
            "owner_label": label,
            "consumers": [label],
            "target_node": target_node,
            "limit_cents": limit_cents,
            "limit_cny": cents_yuan(limit_cents),
            "payload": payload,
        }
        return True, limit_cents

    can_confirm = True
    blockers: list[str] = []

    prior_unverified = await _unresolved_actions(db, owner)
    if prior_unverified:
        can_confirm = False
        blockers.append(f"存在 {len(prior_unverified)} 个待核实的已提交动作，请先对账后再发起新批次")
        for a in prior_unverified:
            if a.batch_id == exclude_batch:
                continue
            if _historical_dispute(a.receipt):
                reason = "历史购买尝试存在矛盾计费回执，请先核对原账，禁止重买"
            else:
                reason = f"原任务 {a.task_id or '未知'} 结果待核实，禁止重买（¥{cents_yuan(_net_hold(a)):.2f}）"
            unknowns.append({"scope": f"batch:{a.batch_id}", "field": a.action_key, "reason": reason})

    for label in ("A", "B", "C"):
        v = by_label[label]
        v_branch = await store._branch(db, owner.id, v.branch_id)
        if v_branch.archived:
            raise store.Conflict(f"变体 {label} 分支已归档，请先恢复")
        if v_branch.head != v.branch_revision:
            raise store.Conflict(
                f"变体 {label} 分支已存在新修订（当前头 r{v_branch.head}，实验绑定 r{v.branch_revision}），请勿覆盖用户手动编辑"
            )
        v_rev = await store._revision(db, v_branch, v.branch_revision)
        v_report = await store._view(db, v_branch, v_rev)
        v_doc = v_rev.snapshot
        v_missing = set(v_report.get("unavailable_assets") or ()) | missing_assets

        v_reused: list[dict[str, Any]] = []
        v_actions: list[str] = []
        v_shared_refs: list[dict[str, Any]] = []
        v_new_video_count = 0
        v_new_image_count = 0
        v_new_voice_count = 0
        v_owned_cents = 0
        v_gross_cents = 0
        # Only included shots consume time, narration and captions. Off-cut
        # ancestors contribute video actions, in graph order, to the same plan.
        eff_doc = deepcopy(v_doc)
        units, planned_map, cleared_whole_scenes, eff_analyze = _visual_plan(
            eff_doc, latest_subjects, v_missing, label,
        )
        v_total_seconds = sum(
            eff_doc["shots"][k]["seconds"] for s in sg.included(eff_doc) for k in s["members"]
        )
        video_keys: dict[str, str] = {}
        legacy_video_keys: dict[str, str] = {}
        shots = eff_doc["shots"]
        upstream_subjects: dict[str, set[str]] = {}
        whole_subject_ids: dict[str, list[str]] = {}
        for snode, s, parents in units:
            referenced = {pid for k in s["members"] for pid in _shot_subjects(shots[k])}
            upstream_subjects[snode] = referenced.union(*(upstream_subjects[p] for p in parents))
            if s["whole"] and snode in planned_map:
                secs = sum(eff_doc["shots"][k]["seconds"] for k in s["members"])
                first_k = s["members"][0]
                tail = _tail_dependency(eff_doc, first_k, video_keys)
                src = shots[first_k]["source"]
                identity = {
                    "members": s["members"], "src": src,
                    "visuals": [shots[k]["visual"] for k in s["members"]],
                    "seconds": [shots[k]["seconds"] for k in s["members"]],
                    "subjects": {p: latest_subjects.get(p) for p in referenced},
                }
                v_key = f"vid_whole:{s['id']}:{fingerprint(identity)[:16]}"
                if tail:
                    legacy_key = v_key
                    identity["source_tail"] = tail
                    v_key = f"vid_whole:{s['id']}:{fingerprint(identity)[:16]}"
                    legacy_video_keys[v_key] = legacy_key
                video_keys.update(dict.fromkeys(s["members"], v_key))
                whole_subject_ids[v_key] = sorted(upstream_subjects[snode])
                if not src:
                    first_refs = {p: latest_subjects.get(p) for p in _shot_subjects(shots[first_k])}
                    img_key = f"img:{fingerprint({'shot': first_k, 'visual': shots[first_k]['visual'], 'subjects': first_refs})[:16]}"
                    ic = _verify_rate_cents(card["image"])
                    rc = _verify_rate_cents(card["check"])
                    is_new, amt = register_action(img_key, label, "image", f"shot:{first_k}", ic, {"variant": label, "shot_id": first_k, "visual": eff_doc["shots"][first_k]["visual"]})
                    v_gross_cents += amt
                    if is_new:
                        v_owned_cents += amt
                        v_new_image_count += 1
                    else:
                        shared_savings_cents += amt
                        v_shared_refs.append({"action_key": img_key, "owner_label": actions_by_key[img_key]["owner_label"], "saved_cny": cents_yuan(amt)})
                    v_actions.append(img_key)
                    chk_key = f"chk:{img_key}"
                    is_new_c, amt_c = register_action(chk_key, label, "review", f"shot:{first_k}", rc, {"variant": label, "review_of": img_key})
                    v_gross_cents += amt_c
                    if is_new_c:
                        v_owned_cents += amt_c
                    else:
                        shared_savings_cents += amt_c
                        v_shared_refs.append({"action_key": chk_key, "owner_label": actions_by_key[chk_key]["owner_label"], "saved_cny": cents_yuan(amt_c)})
                    v_actions.append(chk_key)
                elif not tail.get("action_key"):
                    v_reused.append({"kind": "frame_or_tail", "shot_id": first_k, "source": src})
                vc = _video_cost_cents(card, "whole_scene", secs)
                rev_c = _verify_rate_cents(card["review"])
                payload = {"variant": label, "mode": "whole_scene", "scene_id": s["id"], "members": list(s["members"]), "seconds": secs}
                if tail:
                    payload["source_tail"] = tail
                is_new_v, amt_v = register_action(v_key, label, "video", snode, vc, payload)
                v_gross_cents += amt_v
                if is_new_v:
                    v_owned_cents += amt_v
                    v_new_video_count += 1
                else:
                    shared_savings_cents += amt_v
                    v_shared_refs.append({"action_key": v_key, "owner_label": actions_by_key[v_key]["owner_label"], "saved_cny": cents_yuan(amt_v)})
                v_actions.append(v_key)
                rv_key = f"rev:{v_key}"
                is_new_r, amt_r = register_action(rv_key, label, "review", snode, rev_c, {"variant": label, "review_of": v_key})
                v_gross_cents += amt_r
                if is_new_r:
                    v_owned_cents += amt_r
                else:
                    shared_savings_cents += amt_r
                    v_shared_refs.append({"action_key": rv_key, "owner_label": actions_by_key[rv_key]["owner_label"], "saved_cny": cents_yuan(amt_r)})
                v_actions.append(rv_key)
            elif s["whole"]:
                # Reuse intact whole-scene video
                media = s["whole"]["assets"][0]
                if not media or media["asset_id"] in v_missing:
                    raise ValueError(f"变体 {label} 整场视频不可用：{s['name']}")
                v_reused.append({"kind": "whole_scene_video", "scene_id": s["id"], "asset_id": media["asset_id"], "sha256": media["sha256"], "estimated_boundaries": True})
            else:
                for k in s["members"]:
                    sh = eff_doc["shots"][k]
                    knode = f"shot:{k}"
                    take = sg._take(sh)
                    take_media = (take or {}).get("media")
                    if knode not in planned_map:
                        v_reused.append({"kind": "video", "shot_id": k, "clip_no": sh["clip_no"], "asset_id": take_media["asset_id"], "sha256": take_media["sha256"]})
                        if sh["source"].get("frame"):
                            fid = sh["source"]["frame"]
                            fmedia = sh["frames"].get(fid)
                            if fmedia:
                                v_reused.append({"kind": "frame", "shot_id": k, "asset_id": fmedia["asset_id"], "sha256": fmedia["sha256"]})
                        continue
                    # Shot needs video redo: check first frame source (reuses picked frame or tail -> NO new image!)
                    src = sh["source"]
                    if "frame" in src:
                        fid = src["frame"]
                        if fid in v_missing or fid not in assets:
                            raise ValueError(f"变体 {label} 镜 {sh['clip_no']} 首帧不可用")
                        fmedia = sh["frames"].get(fid)
                        v_reused.append({"kind": "frame", "shot_id": k, "asset_id": fid, "sha256": fmedia["sha256"] if fmedia else None})
                    elif "shot" in src:
                        if src["shot"] not in video_keys:
                            v_reused.append({"kind": "tail_source", "shot_id": k, "upstream_shot": src["shot"]})
                    else:
                        img_key = f"img:{fingerprint({'shot': k, 'visual': sh['visual'], 'subjects': {p: latest_subjects.get(p) for p in sh['refs']}})[:16]}"
                        ic = _verify_rate_cents(card["image"])
                        rc = _verify_rate_cents(card["check"])
                        is_new, amt = register_action(img_key, label, "image", knode, ic, {"variant": label, "shot_id": k, "clip_no": sh["clip_no"], "visual": sh["visual"]})
                        v_gross_cents += amt
                        if is_new:
                            v_owned_cents += amt
                            v_new_image_count += 1
                        else:
                            shared_savings_cents += amt
                            v_shared_refs.append({"action_key": img_key, "owner_label": actions_by_key[img_key]["owner_label"], "saved_cny": cents_yuan(amt)})
                        v_actions.append(img_key)
                        chk_key = f"chk:{img_key}"
                        is_new_c, amt_c = register_action(chk_key, label, "review", knode, rc, {"variant": label, "review_of": img_key})
                        v_gross_cents += amt_c
                        if is_new_c:
                            v_owned_cents += amt_c
                        else:
                            shared_savings_cents += amt_c
                            v_shared_refs.append({"action_key": chk_key, "owner_label": actions_by_key[chk_key]["owner_label"], "saved_cny": cents_yuan(amt_c)})
                        v_actions.append(chk_key)
                    if type(sh["seconds"]) is not int or not 3 <= sh["seconds"] <= 15:
                        raise ValueError(f"变体 {label} 镜 {sh['clip_no']} 时长须为 3–15 整秒")
                    tail = _tail_dependency(eff_doc, k, video_keys)
                    identity = {"visual": sh["visual"], "seconds": sh["seconds"], "src": src,
                                "subjects": {p: latest_subjects.get(p) for p in sh["refs"]}}
                    v_key = f"vid:{k}:{fingerprint(identity)[:16]}"
                    if tail:
                        legacy_key = v_key
                        identity["src"] = tail
                        v_key = f"vid:{k}:{fingerprint(identity)[:16]}"
                        legacy_video_keys[v_key] = legacy_key
                    video_keys[k] = v_key
                    vc = _video_cost_cents(card, "per_shot", sh["seconds"])
                    rev_c = _verify_rate_cents(card["review"])
                    payload = {"variant": label, "mode": "per_shot", "scene_id": s["id"], "shot_id": k, "clip_no": sh["clip_no"], "seconds": sh["seconds"]}
                    if tail:
                        payload["source_tail"] = tail
                    is_new_v, amt_v = register_action(v_key, label, "video", knode, vc, payload)
                    v_gross_cents += amt_v
                    if is_new_v:
                        v_owned_cents += amt_v
                        v_new_video_count += 1
                    else:
                        shared_savings_cents += amt_v
                        v_shared_refs.append({"action_key": v_key, "owner_label": actions_by_key[v_key]["owner_label"], "saved_cny": cents_yuan(amt_v)})
                    v_actions.append(v_key)
                    rv_key = f"rev:{v_key}"
                    is_new_r, amt_r = register_action(rv_key, label, "review", knode, rev_c, {"variant": label, "review_of": v_key})
                    v_gross_cents += amt_r
                    if is_new_r:
                        v_owned_cents += amt_r
                    else:
                        shared_savings_cents += amt_r
                        v_shared_refs.append({"action_key": rv_key, "owner_label": actions_by_key[rv_key]["owner_label"], "saved_cny": cents_yuan(amt_r)})
                    v_actions.append(rv_key)

        # Dry voice actions per shot (STRICT dry-voice reuse; zero TTS calls for verified unchanged shots!)
        voice_id = eff_doc.get("voice") or ""
        caption_lines: list[str] = []
        for s in sg.included(eff_doc):
            for k in s["members"]:
                sh = eff_doc["shots"][k]
                nar = (sh.get("narration") or "").strip()
                if not nar:
                    continue
                if len(nar) > sh["seconds"] * get_settings().narration_chars_per_sec:
                    raise ValueError(f"变体 {label} 镜 {sh['clip_no']} 旁白超出时长窗口")
                caption_lines.append(f"{k}:{nar}")
                cached_dv = _find_dry_voice(dry_cache, k, nar, voice_id, float(sh["seconds"]))
                if cached_dv is not None:
                    v_reused.append({
                        "kind": "dry_voice",
                        "shot_id": k,
                        "clip_no": sh["clip_no"],
                        "asset_id": cached_dv["asset_id"],
                        "sha256": cached_dv["sha256"],
                        "is_dry": True,
                        "source_order_id": cached_dv.get("source_order_id"),
                    })
                else:
                    vc_cents = _voice_cost_cents(card, len(nar))
                    vk = f"voice:{k}:{_text_sha(nar)[:12]}:{voice_id or 'default'}"
                    is_new_t, amt_t = register_action(
                        vk, label, "voice", f"voice:{k}", vc_cents,
                        {"variant": label, "shot_id": k, "clip_no": sh["clip_no"], "text": nar, "voice": voice_id, "seconds": sh["seconds"]},
                    )
                    v_gross_cents += amt_t
                    if is_new_t:
                        v_owned_cents += amt_t
                        v_new_voice_count += 1
                    else:
                        shared_savings_cents += amt_t
                        v_shared_refs.append({"action_key": vk, "owner_label": actions_by_key[vk]["owner_label"], "saved_cny": cents_yuan(amt_t)})
                    v_actions.append(vk)

        # Captions action
        cap_key = f"cap:{label}:{fingerprint({'lines': caption_lines})[:12]}"
        register_action(cap_key, label, "captions", f"captions:{label}", 0, {"variant": label, "lines": caption_lines})
        v_actions.append(cap_key)

        # Live BGM verification & mix action (supports BOTH explicit variant BGM and inherited baseline R BGM!)
        r_bgm_src = v_doc.get("bgm") or baseline_bgm
        effective_bgm_intent = v.bgm_intent if v.bgm_intent is not None else r_bgm_src
        bgm_inherited = bool(v.bgm_intent is None and r_bgm_src is not None)
        bgm_norm = None
        if effective_bgm_intent:
            try:
                _, bgm_norm = scene_music.verify_bgm_live(effective_bgm_intent, v_total_seconds, catalog=bgm_catalog)
            except ValueError as exc:
                raise ValueError(f"变体 {label} 背景音乐校验失败：{exc}") from exc
            bgm_key = f"bgm:{label}:{bgm_norm['fingerprint'][:12]}"
            register_action(bgm_key, label, "bgm", f"bgm:{label}", 0, {"variant": label, "bgm": bgm_norm, "inherited": bgm_inherited})
            v_actions.append(bgm_key)
            mix_key = f"mix:{label}:{bgm_norm['fingerprint'][:12]}"
            register_action(mix_key, label, "mix", f"mix:{label}", 0, {"variant": label, "bgm": bgm_norm, "inherited": bgm_inherited})
            v_actions.append(mix_key)
            if bgm_inherited:
                v_reused.append({"kind": "bgm", "filename": bgm_norm["filename"], "sha256": bgm_norm["sha256"], "inherited": True})
        else:
            v_reused.append({"kind": "bgm_none", "label": "保持无背景音乐"})

        # Final compose action
        post_cents = _verify_rate_cents(card["post"], allow_zero=False)
        post_key = f"post:{label}"
        register_action(
            post_key, label, "post", f"final:{label}", post_cents,
            {
                "variant": label,
                "branch_id": v.branch_id,
                "branch_revision": v.branch_revision,
                "transition": transition,
                "has_bgm": bool(bgm_norm),
                "total_seconds": v_total_seconds,
            },
        )
        v_gross_cents += post_cents
        v_owned_cents += post_cents
        v_actions.append(post_key)

        # The original input hash already binds these versions. Retain the
        # evidence as well: a later catalogue read cannot identify a paid take.
        used_subjects = _cut_subject_ids(eff_doc)
        if not used_subjects.issubset(latest_subjects):
            raise store.Conflict(f"变体 {label} 引用的商品或图片已缺失，请先恢复或解除引用")
        variant_summaries[label] = {
            "subject_versions": {pid: latest_subjects[pid] for pid in sorted(used_subjects)},
            "label": label,
            "branch_id": v.branch_id,
            "branch_revision": v.branch_revision,
            "factor": v.factor,
            "title": v.title,
            "intentional_changes": v.intentional_changes,
            "cascade_redos": v.cascade_redos,
            "reused_items": v_reused,
            "shared_refs": v_shared_refs,
            "action_keys": v_actions,
            "legacy_video_keys": legacy_video_keys,
            "whole_subject_ids": whole_subject_ids,
            "new_image_count": v_new_image_count,
            "new_video_count": v_new_video_count,
            "new_voice_count": v_new_voice_count,
            "gross_limit_cny": cents_yuan(v_gross_cents),
            "owned_limit_cny": cents_yuan(v_owned_cents),
            "owned_limit_cents": v_owned_cents,
            "bgm": bgm_norm,
            "total_seconds": v_total_seconds,
            "cleared_whole_scenes": cleared_whole_scenes,
            "effective_edges": eff_analyze.get("edges", []),
        }

    # Exact total across deduplicated actions in integer cents!
    actions_list_out = list(actions_by_key.values())
    if exclude_batch is None:
        duplicates = await _completed_purchases(
            db, owner, exp.id, variant_summaries, set(actions_by_key),
        )
        if duplicates:
            can_confirm = False
            blockers.append(_duplicate_reason(duplicates))
    total_limit_cents = sum(a["limit_cents"] for a in actions_list_out)

    balances = await budget.funds(db, owner, exclude_batch=exclude_batch)
    proj_rem_cents = budget.spendable_cents(balances["project_remaining_cny"]) if balances["project_remaining_cny"] is not None else None
    ws_rem_cents = budget.spendable_cents(balances["workspace_remaining_cny"]) if balances["workspace_remaining_cny"] is not None else None
    is_affordable = (
        not balances["disabled"]
        and can_confirm
        and (proj_rem_cents is None or total_limit_cents <= proj_rem_cents)
        and (ws_rem_cents is None or total_limit_cents <= ws_rem_cents)
    )
    if balances["disabled"]:
        blockers.append("当前工作区已停用")
    if proj_rem_cents is not None and total_limit_cents > proj_rem_cents:
        blockers.append(f"项目可用预算不足（需 ¥{cents_yuan(total_limit_cents):.2f}，剩 ¥{cents_yuan(proj_rem_cents):.2f}）")
    if ws_rem_cents is not None and total_limit_cents > ws_rem_cents:
        blockers.append(f"工作区月额度不足（需 ¥{cents_yuan(total_limit_cents):.2f}，剩 ¥{cents_yuan(ws_rem_cents):.2f}）")

    input_payload = {
        "experiment_id": exp.id,
        "experiment_preview_hash": exp.preview_hash,
        "final_sha256": exp.final_sha256,
        "transition": transition,
        "variants": {
            lbl: {
                "branch_id": by_label[lbl].branch_id,
                "branch_revision": by_label[lbl].branch_revision,
                "diff_hash": by_label[lbl].diff_hash,
                "bgm_fp": variant_summaries[lbl]["bgm"]["fingerprint"] if variant_summaries[lbl]["bgm"] else None,
            }
            for lbl in ("A", "B", "C")
        },
        "subjects": latest_subjects,
        "dry_voice_hashes": {
            lbl: [x.get("sha256") for x in variant_summaries[lbl]["reused_items"] if x.get("kind") == "dry_voice"]
            for lbl in ("A", "B", "C")
        },
    }
    input_hash = fingerprint(input_payload)
    quote_core = {
        "rule_version": RULE_VERSION,
        "rate_version": RATE_VERSION,
        "workspace_id": owner.workspace_id,
        "project_id": owner.id,
        "experiment_id": exp.id,
        "input_hash": input_hash,
        "rates": card,
        "actions": [{k: a[k] for k in ("action_key", "kind", "owner_label", "consumers", "target_node", "limit_cents")} for a in actions_list_out],
        "total_limit_cents": total_limit_cents,
    }
    quote_id = fingerprint(quote_core)

    return {
        "quote_id": quote_id,
        "input_hash": input_hash,
        "rule_version": RULE_VERSION,
        "rate_version": RATE_VERSION,
        "is_simulated": True,
        "offline": True,
        "experiment_id": exp.id,
        "project_id": owner.id,
        "workspace_id": owner.workspace_id,
        "transition": transition,
        "rates": card,
        "control": {
            "label": "R",
            "branch_id": exp.parent_branch_id,
            "branch_revision": exp.parent_revision,
            "final_asset_id": exp.final_asset_id,
            "final_sha256": exp.final_sha256,
            "new_cost_cny": 0.0,
            "bgm": baseline_bgm,
            "history_paid_cny": cents_yuan(history_paid_cents) if history_paid_cents is not None else None,
            "known_history_subtotal_cny": cents_yuan(known_history_cents),
        },
        "variants": variant_summaries,
        "actions": actions_list_out,
        "shared_savings_cny": cents_yuan(shared_savings_cents),
        "history_paid_cny": cents_yuan(history_paid_cents) if history_paid_cents is not None else None,
        "known_history_subtotal_cny": cents_yuan(known_history_cents),
        "unknowns": unknowns,
        "total_limit_cny": cents_yuan(total_limit_cents),
        "total_limit_cents": total_limit_cents,
        "project_remaining_cny": balances["project_remaining_cny"],
        "workspace_remaining_cny": balances["workspace_remaining_cny"],
        "disabled": balances["disabled"],
        "can_confirm": can_confirm and render_enabled(),
        "affordable": is_affordable,
        "blockers": blockers,
    }


def _serialize_action(a: ExperimentBatchAction) -> dict[str, Any]:
    lim = to_cents(a.limit_cny)
    set_c = to_cents(a.settled_cny) if a.settled_cny is not None else None
    unv_c = to_cents(a.unverified_cny)
    rel_c = to_cents(a.released_cny)
    frozen_c = max(0, lim - (set_c or 0) - unv_c - rel_c) if a.state in ("ready", "submitting", "submitted") else 0
    receipt = a.receipt
    if _historical_dispute(receipt):
        receipt = {**receipt, "history_billing_conflict": True}
    return {
        "id": a.id,
        "action_key": a.action_key,
        "seq": a.seq,
        "kind": a.kind,
        "owner_label": a.owner_label,
        "consumers": a.consumers,
        "target_node": a.target_node,
        "order_id": a.order_id,
        "task_id": a.task_id,
        "state": a.state,
        "limit_cny": cents_yuan(lim),
        "settled_cny": cents_yuan(set_c) if set_c is not None else None,
        "unverified_cny": cents_yuan(unv_c),
        "released_cny": cents_yuan(rel_c),
        "frozen_cny": cents_yuan(frozen_c),
        "receipt": receipt,
    }


def _serialize_batch(batch: ExperimentBatch, actions: list[ExperimentBatchAction]) -> dict[str, Any]:
    ordered = sorted(actions, key=lambda x: x.seq)
    lim_c = to_cents(batch.total_limit_cny)
    set_c = to_cents(batch.settled_cny)
    unv_c = to_cents(batch.unverified_cny)
    rel_c = to_cents(batch.released_cny)
    frozen_c = max(0, lim_c - set_c - unv_c - rel_c)
    return {
        "id": batch.id,
        "experiment_id": batch.experiment_id,
        "project_id": batch.project_id,
        "workspace_id": batch.workspace_id,
        "request_id": batch.request_id,
        "quote_id": batch.quote_id,
        "input_hash": batch.input_hash,
        "rule_version": batch.rule_version,
        "rate_version": batch.rate_version,
        "status": batch.status,
        "is_simulated": batch.is_simulated,
        "total_limit_cny": cents_yuan(lim_c),
        "confirmed_cny": cents_yuan(to_cents(batch.confirmed_cny)),
        "settled_cny": cents_yuan(set_c),
        "unverified_cny": cents_yuan(unv_c),
        "released_cny": cents_yuan(rel_c),
        "frozen_cny": cents_yuan(frozen_c),
        "conservation_ok": (lim_c == set_c + unv_c + rel_c + frozen_c),
        "usage_charge_id": batch.usage_charge_id,
        "quote": batch.quote_snapshot,
        "outcome": {k: v for k, v in (batch.outcome or {}).items() if k != "billing_readers"},
        "actions": [_serialize_action(a) for a in ordered],
        "created_at": batch.created_at.isoformat() if batch.created_at else None,
        "updated_at": batch.updated_at.isoformat() if batch.updated_at else None,
    }


async def _delivery_assets(db, batches: list[ExperimentBatch]) -> dict[str, WebAsset]:
    """Load only the registered finals of these same-project batches."""
    ids = {
        variant["asset_id"] for batch in batches
        for variant in ((batch.outcome or {}).get("variants") or {}).values()
        if variant.get("status") == "completed" and variant.get("asset_id")
    }
    if not ids:
        return {}
    rows = (await db.execute(select(WebAsset).where(
        WebAsset.project_id == batches[0].project_id, WebAsset.id.in_(ids),
    ))).scalars()
    return {asset.id: asset for asset in rows}


def _inspect_delivery(recorded, assets):
    # Timestamp the observation in the verifier, not when the event loop
    # happens to collect its result (another request may already be newer).
    available = _verify_hydrated_media(recorded, assets)
    return available, datetime.now(timezone.utc).isoformat(timespec="microseconds")


async def _present_batch(db, batch, actions, assets=None) -> dict[str, Any]:
    """Project current deliverability without changing paid actions or historical results."""
    result = _serialize_batch(batch, actions)
    result["execution_status"] = batch.status
    # Legacy completed batches can still own a disputed, archived attempt.
    result["needs_reconciliation"] = bool(_needs_reconciliation(actions)
                                          or (batch.outcome or {}).get("billing_readers"))
    if assets is None:
        assets = await _delivery_assets(db, [batch])
    variants = {}
    for label, recorded in ((batch.outcome or {}).get("variants") or {}).items():
        item = dict(recorded, deliverable=False, delivery_error=None)
        if recorded.get("status") == "completed":
            item["deliverable"], item["delivery_checked_at"] = await asyncio.to_thread(
                _inspect_delivery, recorded, assets
            )
            if not item["deliverable"]:
                item["status"] = "delivery_unavailable"
                item["delivery_error"] = f"变体 {label} 已完成，但成片缺失或内容已变化，请恢复原文件。原结算保留。"
                if batch.status == "completed":
                    result["status"] = "delivery_unavailable"
        variants[label] = item
    result["outcome"] = {**result["outcome"], "variants": variants}
    return result


async def quote_experiment(pid: str, exp_id: str, req: BatchQuoteRequest | None = None) -> dict[str, Any]:
    async with connection.get_session_factory()() as db:
        owner, exp, by_label = await _load_experiment_bundle(db, pid, exp_id)
        return await build_batch_quote(
            db, owner, exp, by_label, transition_override=req.transition if req else None
        )


async def list_batches(pid: str, exp_id: str) -> dict[str, Any]:
    """Read-only batch listing (always available even when generation is disabled)."""
    async with connection.get_session_factory()() as db:
        owner, exp, _ = await _load_experiment_bundle(db, pid, exp_id)
        # Only truncate empty history. A resumed owner can fall outside the
        # recent page as soon as it finishes, even if it is the only way to
        # access a paid clip, finish its composition or view the final.
        b = ExperimentBatch
        scope = dict(workspace_id=owner.workspace_id, project_id=owner.id, experiment_id=exp.id)
        ordering = (b.created_at.desc(), b.id.desc())
        recent = select(b.id).filter_by(**scope).order_by(*ordering).limit(20)
        purchases = select(ExperimentBatchAction.batch_id).filter_by(**scope, state="done").where(
            ExperimentBatchAction.kind.in_(("video", "image", "voice", "review", "post"))
        )
        disputes = {a.batch_id for a in await _unresolved_actions(db, owner)
                    if a.experiment_id == exp.id}
        # One statement snapshot even under READ COMMITTED: never pair a
        # pre-refund parent balance with post-refund action receipts.
        a = ExperimentBatchAction
        pairs = await db.execute(
            select(b, a).select_from(b).where(
                b.workspace_id == owner.workspace_id, b.project_id == owner.id, b.experiment_id == exp.id,
                b.id.in_(recent.correlate(None)) | b.id.in_(disputes) | b.id.in_(purchases.correlate(None))
                | b.status.in_((*ACTIVE_STATUSES, "unverified", "completed"))
                | (b.settled_cny > 0) | (b.unverified_cny > 0)
            ).outerjoin(a, (a.batch_id == b.id) & (a.workspace_id == b.workspace_id)
                        & (a.project_id == b.project_id) & (a.experiment_id == b.experiment_id))
            .order_by(*ordering, a.seq)
        )
        rows = []
        by_batch: dict[str, list[ExperimentBatchAction]] = {}
        for batch, action in pairs:
            if batch.id not in by_batch:
                rows.append(batch)
                by_batch[batch.id] = []
            if action is not None:
                by_batch[batch.id].append(action)
        if not rows:
            return {"batches": []}
        assets = await _delivery_assets(db, rows)
        return {"batches": [await _present_batch(db, b, by_batch.get(b.id, []), assets) for b in rows]}


def _net_zero_proof(rec: dict) -> str | None:
    """Delivery conflicts alone cannot turn a verified free purchase into a debit."""
    if rec.get("billing_reversed") is True or rec.get("billing_proof") == "refunded":
        return "refunded"
    if (rec.get("billing_resolution") == "unbilled"
            and rec.get("billing_proof") not in ("charged", "conflict")
            and not rec.get("billing_ever_charged") and not rec.get("billing_confirmed_charged")):
        return "unbilled"
    return None


def _net_hold(a: ExperimentBatchAction) -> int:
    # Availability and money are independent. A free completed task can
    # require media repair without consuming quota or authorizing another buy.
    rec = a.receipt or {}
    if _net_zero_proof(rec):
        return 0
    return to_cents(a.limit_cny)


def _pending_reads(batch, action, receipt):
    """An outstanding query owns no money itself. Multiple readers share one risk per purchase."""
    return _has_reader((batch.outcome or {}).get("billing_readers", ()), action, receipt)


def _has_reader(readers, action, receipt):
    if receipt.get("billing_reversed") or receipt.get("billing_proof") == "refunded":
        return False
    return any(_same_purchase(r, action, receipt) for r in readers)


def _same_purchase(r, action, receipt):
    return (r["action_id"] == action.id and r["attempt_no"] == int(receipt.get("attempt_no") or 1)
            and r["provider_task_id"] == receipt.get("provider_task_id")
            and ("local_task_id" not in r or r["local_task_id"] == (receipt.get("local_task_id") or action.task_id)))


def _retire_refunded_readers(batch, actions):
    """Only an explicit reversal is final even against a delayed debit."""
    readers = (batch.outcome or {}).get("billing_readers") or []
    if not readers:
        return []
    refunds = [(a, proof) for a in actions
               for proof in [a.receipt or {}, *((a.receipt or {}).get("attempts") or ())]
               if _net_zero_proof(proof) == "refunded" and proof.get("provider_task_id")]
    now = time.time()
    keep = [r for r in readers if r["until"] > now
            or not any(_same_purchase(r, a, proof) for a, proof in refunds)]
    if len(keep) == len(readers):
        return []
    batch.outcome = {**batch.outcome, "billing_readers": keep}
    return [r for r in readers if r not in keep]


def _clean_retired(folder, readers):
    # Only delete journals after the exact refund and retirement have committed.
    for reader in readers:
        if reader.get("journal") and all(k in reader for k in _POLL_ID):
            _remove_journal(_poll_journal_path(folder, reader["reader"], reader))


async def _reconcile_batch_financials(db, batch: ExperimentBatch, actions: list[ExperimentBatchAction], *, terminal: bool) -> None:
    """Project each purchase onto its own parent, never onto a remainder for this month.

    The quoted action still conserves its limit. If two distinct attempts overlap,
    the earlier exposure in excess of that limit is a separate *risk*, never a
    settlement or an increase of the user's authorization.
    """
    charges = list((await db.execute(
        select(UsageCharge).filter_by(workspace_id=batch.workspace_id, kind="experiment_batch", ref_id=batch.id)
        .order_by(UsageCharge.created_at, UsageCharge.id).execution_options(populate_existing=True)
    )).scalars())
    if not charges and batch.usage_charge_id:
        original = await db.get(UsageCharge, batch.usage_charge_id)
        if original and original.workspace_id == batch.workspace_id:
            charges = [original]
    by_id = {c.id: c for c in charges}
    now = datetime.now(timezone.utc)
    month = usage.month_start()
    current = next((c for c in reversed(charges) if c.created_at and
                    c.created_at.replace(tzinfo=c.created_at.tzinfo or timezone.utc) >= month), None)
    if not current and any((a.receipt or {}).get("pending_current_period") for a in actions):
        current = UsageCharge(
            workspace_id=batch.workspace_id, kind="experiment_batch", ref_id=batch.id,
            title="实验批量续办（跨月增量）", amount_cny=Decimal(0), status="reserved",
            user_id=batch.actor, created_at=now, updated_at=now,
        )
        db.add(current)
        await db.flush()

    # Pin legacy rows only when the original charge is unambiguous. The
    # current-period marker belongs exclusively to newly authorized work.
    sole = charges[0].id if len(charges) == 1 else None
    if current:
        by_id[current.id] = current
    totals = {cid: [0, 0, 0] for cid in by_id}  # settled, unsettled, active
    unresolved = set()
    settled = pending = released = extra = 0
    for a in actions:
        rec = dict(a.receipt or {})
        limit = to_cents(a.limit_cny)
        if terminal:
            if a.state in ("submitting", "submitted"):
                a.state = "unknown"
            elif a.state == "ready":
                a.state = "released"
        active = a.state in ("ready", "submitting", "submitted")
        done = a.state == "done"
        if rec.pop("pending_current_period", None):
            rec["billing_charge_id"] = current.id
        elif sole and rec.get("billing_charge_id") is None and (active or done or a.state == "unknown"):
            rec["billing_charge_id"] = sole
        cid = rec.get("billing_charge_id")
        if cid not in by_id and (active or done or a.state == "unknown"):
            unresolved.add(a.action_key)
        paid = min(limit, max(0, to_cents(a.settled_cny) if a.settled_cny is not None else limit)) if done else 0
        hold = _net_hold(a) if a.state == "unknown" else 0
        if not active and not paid and _pending_reads(batch, a, rec):
            hold = limit
        if cid in totals:
            totals[cid][0] += paid
            totals[cid][1] += hold
            totals[cid][2] += limit if active else 0

        history = 0
        if _historical_dispute(rec):
            rec["history_billing_conflict"] = True
        if sole and rec.get("attempts"):
            rec["attempts"] = [
                prev if prev.get("billing_charge_id") else {**prev, "billing_charge_id": sole}
                for prev in rec["attempts"]
            ]
        for previous in rec.get("attempts") or ():
            if not (_disputed_attempt(previous) or _pending_reads(batch, a, previous)):
                continue
            old_id = previous.get("billing_charge_id") or sole
            if old_id not in totals:
                unresolved.add(a.action_key)
            else:
                totals[old_id][1] += limit
            history += limit

        # Keep the in-limit balance visible even for a stopped or free action.
        available = 0 if active else limit - paid
        held = min(available, hold + history)
        over = hold + history - held
        release = available - held
        previous_risk = rec.pop("additional_risk_cny", None)
        if over:
            rec["additional_risk_cny"] = cents_yuan(over)
        if rec != a.receipt:
            a.receipt = rec
        old_held = to_cents(a.unverified_cny or 0)
        a.settled_cny = None if active or a.state == "unknown" else cents_decimal(paid)
        a.unverified_cny = cents_decimal(held)
        a.released_cny = cents_decimal(release)
        if a.order_id and (history or old_held != held or previous_risk or rec.get("attempts")
                           or _pending_reads(batch, a, rec)):
            child = await db.get(SceneOrder, a.order_id)
            if child:
                await _sync_child_order(db, a, status=child.status)
        settled += paid
        pending += held
        released += release
        extra += over

    batch.settled_cny = cents_decimal(settled)
    batch.unverified_cny = cents_decimal(pending)
    batch.released_cny = cents_decimal(released)
    # Ambiguous legacy parentage must not increase the project balance.
    # Do not count those same amounts again if they already fit the quote.
    projected = to_cents(batch.total_limit_cny) - released
    if unresolved:
        extra = max(extra, sum(to_cents(c.amount_cny) for c in charges) - projected)
    batch.outcome = {**(batch.outcome or {}), "additional_risk_cny": cents_yuan(extra),
                     "unattributed_actions": sorted(unresolved)}
    if unresolved:
        # Never redistribute a pre-upgrade ledger with ambiguous ownership.
        log.warning("batch %s preserving unattributed parent charges: %s", batch.id, sorted(unresolved))
        return
    for cid, (paid, held, active) in totals.items():
        charge = by_id[cid]
        amount = paid + held + active
        charge.amount_cny = cents_decimal(amount)
        charge.status = ("unverified" if held else "reserved" if active else "settled" if paid else "released")
        charge.updated_at = now


def _project_scope(owner: WebProject | ExperimentBatch) -> dict[str, str]:
    return {"workspace_id": owner.workspace_id,
            "project_id": owner.project_id if isinstance(owner, ExperimentBatch) else owner.id}


def _needs_reconciliation(actions: list[ExperimentBatchAction]) -> bool:
    return any(a.state == "unknown" or _historical_dispute(a.receipt) for a in actions)


async def _unresolved_actions(db, owner, keys: set[str] | None = None, *, dispatching_id=None):
    """Use the same purchase evidence for quotes, reservations and final dispatch."""
    action = ExperimentBatchAction
    unresolved = ("unknown", "submitting", "submitted")
    query = select(action).filter_by(**_project_scope(owner)).add_columns(
        ExperimentBatch.outcome["billing_readers"]
    ).join(ExperimentBatch, action.batch_id == ExperimentBatch.id).where(
        action.state.in_(unresolved)
        | action.receipt["history_billing_conflict"].as_boolean().is_(True)
        | action.receipt["attempts"].as_string().is_not(None)
    )
    if keys is not None:
        match = action.action_key.in_(keys)
        # Old whole-scene hashes also depended on unrelated catalogue entries.
        for prefix in {k.rpartition(":")[0] for k in keys if k.startswith("vid_whole:")}:
            match |= action.action_key.startswith(prefix + ":", autoescape=True)
        query = query.where(match)
    rows = await db.execute(query.execution_options(populate_existing=True))
    # The current durable intent is expected. Its earlier attempts are not exempt.
    return [a for a, readers in rows if _historical_dispute(a.receipt)
            or (a.state in unresolved and a.id != dispatching_id)
            or any(closed_without_delivery(prev)
                   and _has_reader(readers or (), a, prev) for prev in (a.receipt or {}).get("attempts", ()))]


def _purchase_keys(variants, keys):
    """Legacy tail keys are ambiguous. Match them only to prevent a second charge,
    never as authorization to reuse media or merge two new upstream identities.
    """
    expanded = set(keys)
    for spec in variants.values():
        for key, old in spec.get("legacy_video_keys", {}).items():
            if key in keys:
                expanded.add(old)
            if f"rev:{key}" in keys:
                expanded.add(f"rev:{old}")
    return expanded


def _legacy_whole_match(key, previous, current, keys):
    # On an immutable branch revision the old hash included the *entire*
    # catalogue. Compare only consumed versions, including upstream tails.
    # Missing evidence may block a rebuy but never authorizes media reuse.
    if not key.startswith("vid_whole:"):
        return False
    for candidate in keys.intersection(current.get("action_keys", ())):
        if key.rpartition(":")[0] != candidate.rpartition(":")[0]:
            continue
        old_ids = previous.get("whole_subject_ids", {}).get(key)
        new_ids = current.get("whole_subject_ids", {}).get(candidate)
        if old_ids is not None and new_ids is not None:
            continue
        old = previous.get("subject_versions", {})
        new = current.get("subject_versions", {})
        if not any(p in old and p in new and old[p] != new[p] for p in (new_ids or old_ids or ())):
            return True
    return False


async def _completed_purchases(db, owner, experiment_id, variants, keys, *, exclude_batch=None):
    """A paid clip may not yet appear in the branch graph if composition failed.

    Do not borrow an asset from another receipt or bill it twice. Only the owning
    batch can verify its media, restore dependencies and finish its own revision.
    """
    a = ExperimentBatchAction
    scope = _project_scope(owner)
    matches = a.action_key.in_(_purchase_keys(variants, keys))
    if any(k.startswith("vid_whole:") for k in keys):
        matches |= a.action_key.startswith("vid_whole:", autoescape=True)
    query = select(a, ExperimentBatch.quote_snapshot).join(
        ExperimentBatch, ExperimentBatch.id == a.batch_id
    ).where(
        a.workspace_id == scope["workspace_id"], a.project_id == scope["project_id"],
        a.experiment_id == experiment_id, a.kind.in_(("video", "image", "voice", "review", "post")),
        a.state == "done", matches,
    ).order_by(a.batch_id, a.seq)
    if exclude_batch:
        query = query.where(a.batch_id != exclude_batch)
    duplicates = []
    for action, original in await db.execute(query):
        for label in action.consumers or [action.owner_label]:
            prev = (original.get("variants") or {}).get(label) or {}
            cur = variants.get(label) or {}
            exact = _purchase_keys({label: cur}, keys.intersection(cur.get("action_keys", ())))
            if action.action_key not in exact and not _legacy_whole_match(action.action_key, prev, cur, keys):
                continue
            if prev.get("branch_id") and prev.get("branch_revision") and (
                prev["branch_id"] != cur.get("branch_id")
                or prev["branch_revision"] != cur.get("branch_revision")
            ):
                continue
            duplicates.append(action)
            break
    return duplicates


def _duplicate_reason(duplicates) -> str:
    ids = sorted({a.batch_id for a in duplicates})
    return f"相同修订的购买动作已完成，禁止重买。请核对并续办原批次 {'、'.join(ids)}"


async def _guard_purchase(db, batch, action_id, key):
    # The caller holds the batch lock through the provider call. Late writeback
    # needs that same lock, so no earlier receipt can slip past this last check.
    keys = _purchase_keys(batch.quote_snapshot["variants"], {key})
    if await _unresolved_actions(db, batch, keys, dispatching_id=action_id):
        raise _BatchInputChanged("购买前发现同一动作存在待核实的任务或历史计费争议，禁止重买")
    duplicates = await _completed_purchases(
        db, batch, batch.experiment_id, batch.quote_snapshot["variants"], {key}, exclude_batch=batch.id,
    )
    if duplicates:
        raise _BatchInputChanged(_duplicate_reason(duplicates))


async def _check_project_dispatch(
    db, owner: WebProject, *, resume_id: str | None = None, keys: set[str] | None = None,
) -> None:
    """Check competing work inside the workspace/project reservation transaction.

    A fresh purchase requires a clear project. A resume may continue independent
    work but must not duplicate a purchase whose result is still unknown.
    """
    scope = {"workspace_id": owner.workspace_id, "project_id": owner.id}
    active = select(ExperimentBatch.id).filter_by(**scope).where(ExperimentBatch.status.in_(ACTIVE_STATUSES))
    orders = select(SceneOrder.id).filter_by(**scope).where(SceneOrder.status.in_(budget.ACTIVE))
    if resume_id is not None:
        active = active.where(ExperimentBatch.id != resume_id)
        own_orders = select(ExperimentBatchAction.order_id).filter_by(**scope, batch_id=resume_id).where(
            ExperimentBatchAction.order_id.is_not(None)
        )
        orders = orders.where(SceneOrder.id.not_in(own_orders))
    if (await db.execute(active.limit(1))).first():
        raise store.Conflict("项目已有正在执行的实验批量渲染")
    if await _unresolved_actions(db, owner, keys):
        raise store.Conflict("项目存在待核实的已提交实验动作，请先核对原任务，禁止重买")
    if (await db.execute(orders.limit(1))).first():
        raise store.Conflict("项目已有未结束的场景订单")


async def confirm_batch(
    pid: str,
    exp_id: str,
    req: BatchConfirmRequest,
    *,
    execute_inline: bool = False,
) -> dict[str, Any]:
    """Atomically lock project + workspace, verify exact quote & budget, create 1 parent hold & batch."""
    if not render_enabled():
        raise LookupError("当前工作区未开放离线批量渲染")
    req_hash = fingerprint({"experiment_id": exp_id, "body": req.model_dump()})
    ticket = None
    batch_id = None
    owner_ws = context.current_workspace()

    async with usage.reservation_lock, connection.get_session_factory()() as db:
        owner_ws = context.current_workspace()
        await _lock_workspace(db, owner_ws)
        owner, exp, by_label = await _load_experiment_bundle(db, pid, exp_id, lock_project=True)
        owner_ws = owner.workspace_id
        existing = (
            await db.execute(
                select(ExperimentBatch).filter_by(
                    workspace_id=owner.workspace_id,
                    project_id=owner.id,
                    request_id=req.request_id,
                )
            )
        ).scalar_one_or_none()
        if existing:
            if existing.request_hash != req_hash:
                raise store.Conflict("相同请求 ID 已用于其他批次参数")
            acts = (
                await db.execute(select(ExperimentBatchAction).filter_by(batch_id=existing.id))
            ).scalars().all()
            return await _present_batch(db, existing, list(acts))

        await _check_project_dispatch(db, owner)

        q = await build_batch_quote(db, owner, exp, by_label, transition_override=req.transition)
        if (
            q["quote_id"] != req.quote_id
            or q["input_hash"] != req.input_hash
            or q["rule_version"] != req.rule_version
            or q["rate_version"] != req.rate_version
        ):
            raise store.Conflict("报价、输入或费率已变化，请重新报价后再确认")

        if not q["can_confirm"]:
            raise store.Conflict("；".join(q["blockers"]) or "当前报价不可确认")
        total_cents = q["total_limit_cents"]
        confirmed_cents = budget.spendable_cents(req.maximum_cny)
        if confirmed_cents < total_cents:
            raise usage.QuotaExceeded(
                f"确认上限 ¥{cents_yuan(confirmed_cents):.2f} 低于报价总额 ¥{cents_yuan(total_cents):.2f}"
            )

        queue = get_generation_queue()
        try:
            ticket = queue.claim(pid, owner.workspace_id, "实验批量渲染")
        except QueueBusy:
            raise store.Conflict("项目正在执行任务") from None

        try:
            # Lock workspace row and check monthly limit inside the SAME transaction!
            batch_id = uuid4().hex[:16].upper()
            await usage.place_hold(
                db,
                owner.workspace_id,
                "experiment_batch",
                batch_id,
                cents_decimal(total_cents),
                f"{exp.name} 批量渲染",
                context.current(),
            )
            await db.flush()
            uc = (
                await db.execute(
                    select(UsageCharge)
                    .filter_by(workspace_id=owner.workspace_id, kind="experiment_batch", ref_id=batch_id)
                    .order_by(UsageCharge.id.desc())
                    .limit(1)
                )
            ).scalar_one()
            # Also re-check project budget atomically under project lock.
            if q["project_remaining_cny"] is not None and total_cents > budget.spendable_cents(q["project_remaining_cny"]):
                raise usage.QuotaExceeded("项目可用预算不足")

            initial_lease = _new_lease()
            lease_token = initial_lease["token"]
            batch = ExperimentBatch(
                id=batch_id,
                workspace_id=owner.workspace_id,
                project_id=owner.id,
                experiment_id=exp.id,
                request_id=req.request_id,
                request_hash=req_hash,
                quote_id=q["quote_id"],
                input_hash=q["input_hash"],
                rule_version=q["rule_version"],
                rate_version=q["rate_version"],
                status="queued",
                is_simulated=True,
                total_limit_cny=cents_decimal(total_cents),
                confirmed_cny=cents_decimal(confirmed_cents),
                settled_cny=Decimal("0"),
                unverified_cny=Decimal("0"),
                released_cny=Decimal("0"),
                usage_charge_id=uc.id,
                quote_snapshot=q,
                outcome={"sequence": 0, "lease": initial_lease, "variants": {lbl: {"status": "queued"} for lbl in ("A", "B", "C")}},
                actor=context.current().user_id or "system",
            )
            db.add(batch)
            action_rows: list[ExperimentBatchAction] = []
            for a in q["actions"]:
                order_id = None
                if a["kind"] in ("image", "video", "voice", "review", "post"):
                    order_id = f"eb{batch_id[:10]}{a['seq']:03d}"
                    owner_var = by_label[a["owner_label"]]
                    db.add(SceneOrder(
                        id=order_id,
                        workspace_id=owner.workspace_id,
                        project_id=owner.id,
                        branch_id=owner_var.branch_id,
                        revision=owner_var.branch_revision,
                        request_id=f"eb:{batch_id}:{a['seq']}:{a['action_key']}"[:80],
                        request_hash=fingerprint({"batch_id": batch_id, "action_key": a["action_key"], "limit_cents": a["limit_cents"]}),
                        status="queued",
                        quote={
                            "parent_hold": True,
                            "parent_batch_id": batch_id,
                            "parent_usage_charge_id": uc.id,
                            "mode": a["kind"],
                            "action_key": a["action_key"],
                            "owner_label": a["owner_label"],
                            "consumers": a["consumers"],
                            "target_node": a["target_node"],
                            "total_cny": cents_yuan(a["limit_cents"]),
                            "offline": True,
                            "rates": q["rates"],
                        },
                        actions=[],
                        outcome={
                            "settled_cny": None,
                            "unverified_cny": 0.0,
                            "released_cny": 0.0,
                            "billing_status": "reserved",
                        },
                    ))
                    await db.flush()
                arow = ExperimentBatchAction(
                    id=uuid4().hex[:16].upper(),
                    batch_id=batch_id,
                    workspace_id=owner.workspace_id,
                    project_id=owner.id,
                    experiment_id=exp.id,
                    action_key=a["action_key"],
                    seq=a["seq"],
                    kind=a["kind"],
                    owner_label=a["owner_label"],
                    consumers=a["consumers"],
                    target_node=a["target_node"],
                    order_id=order_id,
                    state="ready",
                    limit_cny=cents_decimal(a["limit_cents"]),
                    settled_cny=None,
                    unverified_cny=Decimal("0"),
                    released_cny=Decimal("0"),
                    receipt={"payload": a["payload"], "billing_charge_id": uc.id, "attempt_no": 1, "attempts": []},
                )
                db.add(arow)
                action_rows.append(arow)
            await db.commit()
            await db.refresh(batch)
            action_rows = list(
                (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=batch_id).order_by(ExperimentBatchAction.seq))).scalars().all()
            )
            result = await _present_batch(db, batch, action_rows)
        except BaseException:
            await db.rollback()
            if ticket is not None:
                queue.drop(ticket)
            raise

    if execute_inline:
        await _run_batch(batch_id, owner_ws, ticket, lease_token)
        async with connection.get_session_factory()() as db:
            b = await db.get(ExperimentBatch, batch_id)
            acts = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=batch_id))).scalars().all()
            return await _present_batch(db, b, list(acts))

    task = asyncio.create_task(_run_batch(batch_id, owner_ws, ticket, lease_token))
    _batch_workers[batch_id] = task
    return result


def _make_offline_video(path: Path, seconds: int, color_hex: str) -> None:
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c=#{color_hex}:s=720x1280:r=24:d={seconds}",
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(path),
        ],
        timeout=60,
        check=True,
    )


def _extract_tail(video_path: Path, tail_path: Path) -> str:
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-sseof", "-0.1", "-i", str(video_path),
            "-frames:v", "1", "-q:v", "2", str(tail_path),
        ],
        timeout=30,
        check=True,
    )
    return store._hash(tail_path)


async def _register_asset(db, project_id: str, path: Path, kind: str, mime: str) -> WebAsset:
    out_root = get_settings().output_dir.resolve()
    rel = path.resolve().relative_to(out_root).as_posix()
    asset = WebAsset(
        project_id=project_id,
        kind=kind,
        rel_path=rel,
        title=path.name,
        mime_type=mime,
    )
    db.add(asset)
    await db.flush()
    return asset


async def _heartbeat_lease(batch_id: str, lease_token: int) -> None:
    sf = connection.get_session_factory()
    while True:
        await asyncio.sleep(LEASE_HEARTBEAT_SEC)
        try:
            async with sf() as db:
                batch = (
                    await db.execute(
                        select(ExperimentBatch)
                        .where(ExperimentBatch.id == batch_id)
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                ).scalar_one_or_none()
                if not batch or batch.status not in ACTIVE_STATUSES or not _lease_matches(batch, lease_token):
                    return
                cur_lease = (batch.outcome or {}).get("lease") or {}
                batch.outcome = {**(batch.outcome or {}), "lease": _renew_lease(cur_lease)}
                await db.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("batch %s heartbeat failed", batch_id, exc_info=True)


async def _run_batch(batch_id: str, workspace_id: str, ticket, lease_token: int | None = None) -> None:
    _batch_workers[batch_id] = asyncio.current_task()
    principal = context.Principal(workspace_id=workspace_id, user_id="system", username="system", is_admin=True)
    tok = context.set_current(principal)
    hb_task = asyncio.create_task(_heartbeat_lease(batch_id, lease_token)) if lease_token is not None else None
    try:
        async with get_generation_queue().run(ticket):
            await _execute_batch_actions(batch_id, lease_token=lease_token)
    except Exception:
        log.exception("experiment batch %s stopped unexpectedly", batch_id)
    finally:
        if hb_task is not None:
            hb_task.cancel()
            try:
                await hb_task
            except (asyncio.CancelledError, Exception):
                pass
        context.reset_current(tok)
        _batch_workers.pop(batch_id, None)


def _apply_purchased_frame(docs, consumers, payload, media):
    for label in consumers:
        shot = docs[label]["shots"][payload["shot_id"]]
        source = {"frame": media["asset_id"]}
        if shot["source"] and shot["source"] != source:
            raise _BatchInputChanged(f"变体 {label} 已指定其他首帧")
        shot["frames"][media["asset_id"]] = media
        shot["source"] = source


def _checked_video_frame(docs, consumers, payload):
    sid = (payload.get("members") or [payload.get("shot_id")])[0]
    frames = [sg.binding(docs[label], sid).get("frame") for label in consumers]
    if any(f != frames[0] for f in frames):
        raise _BatchInputChanged("共享视频的首帧不一致")
    return frames[0]


def _apply_video_media_to_docs(
    docs: dict[str, dict[str, Any]],
    variants: dict[str, ExperimentVariant],
    confirmed_subjects: dict[str, dict[str, str]],
    consumers: list[str],
    payload: dict[str, Any],
    media: dict[str, Any],
    action_key: str,
    task_id: str,
) -> None:
    """Shared path applying produced or recovered video media to EVERY consuming variant doc."""
    for lbl in consumers:
        cdoc = docs[lbl]
        versions = confirmed_subjects[lbl]
        cdoc["subjects"].update(versions)
        if payload.get("mode") == "whole_scene":
            sc = sg.find_scene(cdoc, payload["scene_id"])
            sc["whole"] = sg.whole_version(
                cdoc, sc, media,
                render_id=task_id, input_hash=action_key,
                source_revision=variants[lbl].branch_revision,
                model="offline-kling3", parameters={"audio": "off"}, latest=versions,
            )
        else:
            shot_id = payload["shot_id"]
            sh = cdoc["shots"][shot_id]
            # Avoid duplicating identical take on repeated hydration/resume.
            existing_label = next(
                (t_lbl for t_lbl, t_val in sh["takes"].items() if (t_val.get("media") or {}).get("asset_id") == media.get("asset_id")),
                None,
            )
            if existing_label is not None:
                sh["selected"] = existing_label
                continue
            label_num = str(max((int(x) for x in sh["takes"] if x.isdigit()), default=0) + 1)
            sh["takes"][label_num] = {
                "media": media,
                "script": graph.script_version({"scene_summary": sh["visual"]}),
                "subjects": {p: versions[p] for p in sh["refs"]},
                "source": sh["source"].copy(),
                "used_source": sg.binding(cdoc, shot_id),
                "render_id": task_id,
            }
            sh["selected"] = label_num


async def _sync_child_order(
    db,
    arow: ExperimentBatchAction,
    *,
    status: str,
    receipt_extra: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    if not arow.order_id:
        return
    ord_row = await db.get(SceneOrder, arow.order_id)
    if ord_row is None:
        return
    ord_row.status = status
    if receipt_extra and receipt_extra.get("branch_revision"):
        ord_row.revision = int(receipt_extra["branch_revision"])
    rec = {**(arow.receipt or {}), **(receipt_extra or {})}
    if error is not None:
        rec["error"] = error
    outcome: dict[str, Any] = {
        **(ord_row.outcome or {}),
        "settled_cny": float(arow.settled_cny) if arow.settled_cny is not None else None,
        "unverified_cny": float(arow.unverified_cny or 0),
        "released_cny": float(arow.released_cny or 0),
        "task_id": arow.task_id,
        "billing_status": (
            rec.get("billing_resolution") if arow.state == "done" and rec.get("billing_resolution") in ("unbilled", "refunded")
            else "settled" if arow.state == "done"
            else (_net_zero_proof(rec) or "unverified") if arow.state == "unknown"
            else "released" if arow.state in ("failed", "released", "cancelled")
            else "reserved"
        ),
    }
    if rec.get("media"):
        if arow.kind == "post":
            outcome["final"] = rec["media"]
        else:
            outcome["media"] = rec["media"]
    if rec.get("dry_voice"):
        outcome["dry_voices"] = [rec["dry_voice"]]
    elif rec.get("dry_voices"):
        outcome["dry_voices"] = rec["dry_voices"]
    if rec.get("timeline"):
        outcome["timeline"] = rec["timeline"]
    if error is not None:
        outcome["error"] = error
    elif status in ("running", "completed", "queued"):
        outcome.pop("error", None)
    if arow.unverified_cny or rec.get("additional_risk_cny"):
        outcome["billing_status"] = "unverified"
    outcome["additional_risk_cny"] = rec.get("additional_risk_cny", 0)
    ord_row.outcome = outcome
    ord_row.actions = [{
        "action_key": arow.action_key,
        "kind": arow.kind,
        "state": arow.state,
        "task_id": arow.task_id,
        "consumers": list(arow.consumers or []),
        "receipt": {k: v for k, v in rec.items() if k != "payload"},
    }]


def _verify_hydrated_media(media: dict[str, Any], assets: dict[str, WebAsset]) -> bool:
    aid = media.get("asset_id")
    sha = media.get("sha256")
    if not aid or not sha or aid not in assets:
        return False
    try:
        fp = resolve_safe_asset_path(assets[aid].rel_path)
        return fp.is_file() and store._hash(fp) == sha
    except (OSError, ValueError):
        return False


class _BatchInputChanged(ValueError):
    """No external dispatch or revision publication occurred for this action."""


def _checked_video_tail(docs, consumers, payload, produced):
    """A shared action must see the same proven upstream media in every branch."""
    sid = (payload.get("members") or [payload["shot_id"]])[0]
    expected = payload.get("source_tail") or {}
    parent_key = expected.get("action_key")
    identity = None
    for label in consumers:
        doc = docs[label]
        upstream = doc["shots"][sid]["source"].get("shot")
        if not (upstream or expected):
            continue
        actual = sg.binding(doc, sid)
        if not upstream or expected.get("shot") != upstream or not actual.get("sha256"):
            raise _BatchInputChanged(f"变体 {label} 缺少已确认的上游接续证据")
        if parent_key:
            media = produced.get(parent_key) or {}
            if media.get("asset_id") != actual.get("asset_id") or media.get("tail") != actual["sha256"]:
                raise _BatchInputChanged(f"变体 {label} 上游视频未交付或尾帧不一致")
        elif actual != expected:
            raise _BatchInputChanged(f"变体 {label} 接续来源已变化")
        identity = {k: actual[k] for k in ("shot", "asset_id", "sha256")}
    return identity


def _check_frozen_inputs(quote, docs, labels, assets, produced) -> None:
    """Check exact confirmed dependencies, never a newly selected cheaper substitute."""
    if not render_enabled():
        raise _BatchInputChanged("渲染开关已关闭，已暂停未执行的动作")
    control = quote["control"]
    checked = set()
    errors = []

    def verify(description, media):
        identity = (media.get("asset_id"), media.get("sha256"))
        if identity not in checked:
            checked.add(identity)
            if not _verify_hydrated_media(media, assets):
                errors.append(f"{description}（{identity[0]}）缺失或内容已变化")

    verify("基准成片 R", {"asset_id": control["final_asset_id"], "sha256": control["final_sha256"]})
    kinds = {"video": "视频", "whole_scene_video": "整场视频", "frame": "首帧", "dry_voice": "干声"}
    for label in sorted(labels):
        spec = quote["variants"][label]
        doc = docs[label]
        for item in spec["reused_items"]:
            if item["kind"] in kinds:
                verify(f"变体 {label} 复用的{kinds[item['kind']]}", item)
        # Whole-scene reuse and frame_or_tail do not carry the frame hash in the
        # summary. Follow the frozen document, including a consumed upstream scene.
        required = {k for _, unit, _ in _cut_visual_units(doc) for k in unit["members"]}
        whole = {k: sc for sc in doc["scenes"] if sc["whole"] for k in sc["members"]}
        replacements = {
            k for a in quote["actions"] if a["kind"] == "video" and label in a["consumers"]
            for k in (a["payload"].get("members") or [a["payload"].get("shot_id")])
        }
        for sid in sorted(required):
            shot = doc["shots"][sid]
            scene = whole.get(sid)
            if scene and sid != scene["members"][0]:
                continue
            source = shot["source"]
            if source.get("frame"):
                verify(f"变体 {label} 首帧", shot["frames"].get(source["frame"]) or {})
            elif source.get("shot"):
                upstream = source["shot"]
                if upstream not in replacements:
                    unit = whole.get(upstream)
                    take = sg._take(doc["shots"][upstream]) or {}
                    verify(f"变体 {label} 接续视频", unit["assets"][0] if unit else take.get("media") or {})
        for key in spec["action_keys"]:
            if key in produced:
                verify(f"变体 {label} 已生成素材", produced[key])
        if spec.get("bgm"):
            try:
                _, current = scene_music.verify_bgm_live(spec["bgm"], spec["total_seconds"])
                if current["fingerprint"] != spec["bgm"]["fingerprint"]:
                    errors.append(f"变体 {label} 背景音乐参数或授权已变化")
            except (OSError, ValueError) as exc:
                errors.append(f"变体 {label} 背景音乐不可用（{exc}）")
    # Read the catalogue after long video hash checks, just before dispatch or
    # publication. Historical quotes without evidence are safe only if no
    # product is consumed by the cut or its visual dependencies.
    expected = {label: quote["variants"][label].get("subject_versions", {}) for label in sorted(labels)}
    ids = {pid for versions in expected.values() for pid in versions}
    current = subjects.latest_versions([{"id": pid} for pid in ids])
    for label, versions in expected.items():
        if versions.keys() != _cut_subject_ids(docs[label]) or any(
            current.get(pid) != version for pid, version in versions.items()
        ):
            errors.append(f"变体 {label} 商品版本已变更或缺少原始版本证据")
    if errors:
        raise _BatchInputChanged("、".join(errors) + "，请恢复原素材或重新报价确认")


async def _execute_batch_actions(batch_id: str, *, lease_token: int | None = None) -> None:
    sf = connection.get_session_factory()
    async with sf() as db:
        batch = (await db.execute(select(ExperimentBatch).where(ExperimentBatch.id == batch_id).with_for_update())).scalar_one_or_none()
        if not batch or batch.status not in ACTIVE_STATUSES:
            return
        if not _lease_matches(batch, lease_token):
            log.warning("batch %s worker fenced out at start (token=%s)", batch_id, lease_token)
            return
        if (batch.outcome or {}).get("cancel_requested"):
            acts = list((await db.execute(select(ExperimentBatchAction).filter_by(batch_id=batch_id))).scalars().all())
            await _reconcile_batch_financials(db, batch, acts, terminal=True)
            batch.status = "cancelled"
            batch.outcome = {**(batch.outcome or {}), "lease": _revoke_lease((batch.outcome or {}).get("lease"))}
            await db.commit()
            return
        cur_lease = (batch.outcome or {}).get("lease")
        new_outcome = {**(batch.outcome or {}), "sequence": (batch.outcome or {}).get("sequence", 0) + 1}
        if cur_lease and lease_token is not None:
            new_outcome["lease"] = _renew_lease(cur_lease)
        batch.status = "running"
        batch.outcome = new_outcome
        await db.commit()

    # Load experiment, variants, assets, and dry-voice cache once (refreshed as actions complete).
    async with sf() as db:
        batch = await db.get(ExperimentBatch, batch_id)
        exp = await db.get(Experiment, batch.experiment_id)
        variants = {
            v.label: v for v in (await db.execute(select(ExperimentVariant).filter_by(experiment_id=exp.id))).scalars().all()
        }
        assets = {a.id: a for a in await store._assets(db, batch.project_id)}
        all_orders = list((await db.execute(select(SceneOrder).filter_by(workspace_id=batch.workspace_id, project_id=batch.project_id))).scalars().all())
        dry_cache = _dry_voice_index(all_orders, assets)
        docs: dict[str, dict[str, Any]] = {}
        for lbl in ("A", "B", "C"):
            vb = await store._branch(db, batch.project_id, variants[lbl].branch_id)
            vr = await store._revision(db, vb, variants[lbl].branch_revision)
            d_copy = deepcopy(vr.snapshot)
            # Replay exact confirmed effective path (e.g. 513-char whole-scene fallback to per-shot).
            cleared_ids = set(((batch.quote_snapshot or {}).get("variants", {}).get(lbl) or {}).get("cleared_whole_scenes") or ())
            if cleared_ids:
                for sc in d_copy.get("scenes") or []:
                    if sc.get("id") in cleared_ids:
                        sc["whole"] = None
            docs[lbl] = d_copy
        confirmed_subjects = {
            lbl: spec.get("subject_versions", {}) for lbl, spec in batch.quote_snapshot["variants"].items()
        }

    # Track produced media per action_key so shared actions feed all consumers cleanly.
    produced_by_key: dict[str, dict[str, Any]] = {}
    produced_dry_voices: dict[str, dict[str, Any]] = {}
    variant_outputs: dict[str, dict[str, Any]] = {}
    variant_errors: dict[str, str] = {}
    had_failure = False
    cancelled = False

    b_folder = _batch_folder(batch)

    async with sf() as db:
        action_rows = list(
            (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=batch_id).order_by(ExperimentBatchAction.seq))).scalars().all()
        )
        action_ids = [a.id for a in action_rows]

    pending_labels = {label for a in action_rows if a.state == "ready" for label in a.consumers}
    checked_plan = False

    async def check_inputs(db, labels, *, dispatch=False):
        if dispatch:
            # The locked batch fences cancellation and takeover. Serialize only
            # suspension with dispatch, without taking the budget row lock.
            if not await lock_workspace_availability(db, batch.workspace_id):
                raise _BatchInputChanged("工作区状态正在变更，已暂停未执行的动作")
        disabled = (await db.execute(select(Workspace.disabled).where(Workspace.id == batch.workspace_id))).scalar_one_or_none()
        if disabled is not False:
            raise _BatchInputChanged("工作区已停用或不存在，已暂停未执行的动作")
        # Refresh membership as well as bytes. An asset can be removed from the
        # project without removing its file. Do not cache a license across actions.
        rows = (await db.execute(select(WebAsset).where(WebAsset.project_id == batch.project_id)
                                 .execution_options(populate_existing=True))).scalars()
        live = {row.id: row for row in rows}
        args = (batch.quote_snapshot, docs, labels, live, produced_by_key)
        if dispatch:
            # No coroutine handoff between the last version/file check and
            # calling the provider. All purchase queries must precede this.
            _check_frozen_inputs(*args)
        else:
            await asyncio.to_thread(_check_frozen_inputs, *args)
        assets.clear()
        assets.update(live)

    fenced_out = False
    for aid in action_ids:
        # Check cancellation, fencing token, & load fresh action state before starting each action!
        async with sf() as db:
            batch = (await db.execute(select(ExperimentBatch).where(ExperimentBatch.id == batch_id).with_for_update())).scalar_one()
            if batch.status not in ACTIVE_STATUSES or not _lease_matches(batch, lease_token):
                log.warning("batch %s worker fenced out before action %s (status=%s, token=%s)", batch_id, aid, batch.status, lease_token)
                fenced_out = True
                break
            cur_lease = (batch.outcome or {}).get("lease")
            if cur_lease and lease_token is not None:
                batch.outcome = {**(batch.outcome or {}), "lease": _renew_lease(cur_lease)}
            arow = (await db.execute(select(ExperimentBatchAction).where(ExperimentBatchAction.id == aid).with_for_update())).scalar_one()
            if arow.state == "done":
                rec = arow.receipt or {}
                payload = dict(rec.get("payload") or {})
                if arow.kind == "video" and rec.get("media"):
                    if not _verify_hydrated_media(rec["media"], assets):
                        had_failure = True
                        for lbl in arow.consumers:
                            variant_errors[lbl] = f"已结算视频素材校验失败：{rec['media'].get('asset_id')}"
                        continue
                    try:
                        _checked_video_tail(docs, arow.consumers, payload, produced_by_key)
                    except _BatchInputChanged as exc:
                        had_failure = True
                        for lbl in arow.consumers:
                            variant_errors[lbl] = str(exc)
                        continue
                    produced_by_key[arow.action_key] = rec["media"]
                    _apply_video_media_to_docs(
                        docs, variants, confirmed_subjects, list(arow.consumers or []),
                        payload, rec["media"], arow.action_key, arow.task_id or f"exp6b-{batch_id}-{arow.seq}",
                    )
                elif arow.kind == "image" and rec.get("media"):
                    if not _verify_hydrated_media(rec["media"], assets):
                        had_failure = True
                        for lbl in arow.consumers:
                            variant_errors[lbl] = f"已结算首帧素材校验失败：{rec['media'].get('asset_id')}"
                        continue
                    produced_by_key[arow.action_key] = rec["media"]
                    _apply_purchased_frame(docs, arow.consumers, payload, rec["media"])
                elif arow.kind == "voice" and rec.get("dry_voice"):
                    dv = rec["dry_voice"]
                    if not _verify_hydrated_media(dv, assets):
                        had_failure = True
                        for lbl in arow.consumers:
                            variant_errors[lbl] = f"已结算干声素材校验失败：{dv.get('asset_id')}"
                        continue
                    k_full = f"{dv['shot_id']}|{dv.get('text_hash','')}|{dv.get('voice','')}"
                    dur_key = f"{k_full}|{round(float(dv.get('duration', 0)), 2):.2f}"
                    produced_by_key[arow.action_key] = dv
                    produced_dry_voices[k_full] = dv
                    dry_cache[dur_key] = dv
                    dry_cache[k_full] = dv
                elif arow.kind == "post" and rec.get("media"):
                    variant_outputs[arow.owner_label] = {
                        "status": "completed",
                        "asset_id": rec["media"]["asset_id"],
                        "sha256": rec["media"]["sha256"],
                        "measured_sec": rec["media"].get("measured"),
                        "branch_id": variants[arow.owner_label].branch_id,
                        "branch_revision": rec.get("branch_revision", variants[arow.owner_label].branch_revision),
                        "dry_voices": rec.get("dry_voices"),
                        "bgm": rec.get("bgm"),
                        "pcm_vs_r": rec.get("pcm_vs_r"),
                    }
                continue
            if arow.state in ("unknown", "submitting", "submitted"):
                # Never blind re-submit an unverified action during resume/recovery.
                for lbl in arow.consumers:
                    variant_errors[lbl] = "存在待核实的已提交动作，已暂停后续合成以防重复扣费"
                continue
            if arow.state != "ready":
                # Released or failed actions require a new reservation before dispatch.
                had_failure = True
                for lbl in arow.consumers:
                    variant_errors[lbl] = "动作未获续办预留"
                continue
            if (batch.outcome or {}).get("cancel_requested"):
                cancelled = True
                break
            if arow.consumers and all(lbl in variant_errors for lbl in arow.consumers):
                # Skip actions belonging exclusively to already-failed/unverified variants.
                continue
            arow.state = "submitting"
            arow.receipt = {**(arow.receipt or {}), "phase": "pre_submit"}
            await _sync_child_order(db, arow, status="running")
            await db.commit()
            a_key, a_kind, a_owner = arow.action_key, arow.kind, arow.owner_label
            a_consumers = list(arow.consumers)
            a_payload = dict((arow.receipt or {}).get("payload") or {})
            a_limit_c = to_cents(arow.limit_cny)
            attempt_no = int((arow.receipt or {}).get("attempt_no") or 1)
            # R5 P1-06 & R7 P1-02: Every attempt gets its own distinct local idempotency key.
            # NEVER reuse a provider-assigned `mock-...` task ID as a local dispatch key!
            raw_tid = arow.task_id
            if raw_tid and not str(raw_tid).startswith("mock-"):
                a_task_id = raw_tid
            else:
                a_task_id = f"exp6b-{batch_id}-{arow.seq}" if attempt_no <= 1 else f"exp6b-{batch_id}-{arow.seq}-a{attempt_no}"

        submitted_committed = False
        pending_provider_tid = None
        try:
            if not checked_plan:
                async with sf() as db:
                    await check_inputs(db, pending_labels)
                checked_plan = True
            vdir = _variant_folder(batch, a_owner)
            receipt_extra: dict[str, Any] = {}
            new_asset: WebAsset | None = None

            if a_kind == "video":
                # P1-06: Perform local encoding/probing/tail extraction BEFORE marking submitted!
                # Failures here have zero external side effects and stay cleanly retryable.
                secs = int(a_payload["seconds"])
                path = vdir / f"vid-{a_key[-8:]}.mp4"
                seed_hex = hashlib.sha256(f"{a_owner}:{a_key}".encode()).hexdigest()[:6]
                await asyncio.to_thread(_make_offline_video, path, secs, seed_hex)
                measured = await asyncio.to_thread(comp.probe, path, secs, silent=True)
                tail_path = vdir / f"tail-{a_key[-8:]}.jpg"
                tail_sha = await asyncio.to_thread(_extract_tail, path, tail_path)
                sha = store._hash(path)

                if _fault_hook:
                    _fault_hook("before_submit", batch_id, a_key, {"kind": a_kind, "owner": a_owner, "task_id": a_task_id})

                # Mark submitted with local idempotency key RIGHT BEFORE external provider.submit().
                async with sf() as db:
                    bcheck = (await db.execute(select(ExperimentBatch).where(ExperimentBatch.id == batch_id).with_for_update())).scalar_one()
                    if bcheck.status not in ACTIVE_STATUSES or not _lease_matches(bcheck, lease_token):
                        fenced_out = True
                        break
                    # R5 P1-04: Re-check cancel_requested AFTER local video encoding before dispatching!
                    if (bcheck.outcome or {}).get("cancel_requested"):
                        arow = (await db.execute(select(ExperimentBatchAction).where(ExperimentBatchAction.id == aid).with_for_update())).scalar_one()
                        arow.state = "released"
                        arow.settled_cny = Decimal("0")
                        arow.unverified_cny = Decimal("0")
                        arow.released_cny = cents_decimal(a_limit_c)
                        arow.receipt = {**(arow.receipt or {}), "phase": "pre_submit", "error": "本地准备阶段收到取消请求，未发出至供应商"}
                        await _sync_child_order(db, arow, status="cancelled", error=arow.receipt["error"])
                        await db.commit()
                        cancelled = True
                        break
                    arow = (await db.execute(select(ExperimentBatchAction).where(ExperimentBatchAction.id == aid).with_for_update())).scalar_one()
                    arow.task_id = a_task_id
                    arow.state = "submitted"
                    arow.receipt = {**(arow.receipt or {}), "phase": "submitted", "local_task_id": a_task_id}
                    await _sync_child_order(db, arow, status="running")
                    await db.commit()
                submitted_committed = True

                if _fault_hook:
                    _fault_hook("after_submit_no_receipt", batch_id, a_key, {"kind": a_kind, "owner": a_owner, "task_id": a_task_id})

                provider = FakeSceneProvider(b_folder / "provider")
                # R7 P1-03 & P1-04: Serialize lease check, cancel check, AND synchronous dispatch INSIDE
                # the same locked transaction — eliminating ANY unlocked window between check and submit()!
                async with sf() as db:
                    bcheck = (
                        await db.execute(
                            select(ExperimentBatch)
                            .where(ExperimentBatch.id == batch_id)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one()
                    if bcheck.status not in ACTIVE_STATUSES or not _lease_matches(bcheck, lease_token):
                        log.warning("batch %s worker fenced out right before video dispatch (token=%s)", batch_id, lease_token)
                        fenced_out = True
                        break
                    if (bcheck.outcome or {}).get("cancel_requested"):
                        arow = (
                            await db.execute(
                                select(ExperimentBatchAction)
                                .where(ExperimentBatchAction.id == aid)
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            )
                        ).scalar_one()
                        arow.state = "released"
                        arow.settled_cny = Decimal("0")
                        arow.unverified_cny = Decimal("0")
                        arow.released_cny = cents_decimal(a_limit_c)
                        arow.receipt = {**(arow.receipt or {}), "phase": "pre_submit", "error": "派发前收到取消请求，未发出至供应商"}
                        await _sync_child_order(db, arow, status="cancelled", error=arow.receipt["error"])
                        await db.commit()
                        cancelled = True
                        break
                    # R6 P1-06: Pass the per-attempt idempotency key `a_task_id` (NOT shared `a_key`)!
                    await _guard_purchase(db, bcheck, aid, a_key)
                    await check_inputs(db, a_consumers, dispatch=True)
                    provider_input = {"action_key": a_key, "seconds": secs}
                    tail = _checked_video_tail(docs, a_consumers, a_payload, produced_by_key)
                    if tail:
                        provider_input["source_tail"] = receipt_extra["used_tail"] = tail
                    frame = _checked_video_frame(docs, a_consumers, a_payload)
                    if frame:
                        provider_input["source_frame"] = receipt_extra["used_frame"] = frame
                    sub_resp = provider.submit(provider_input, a_task_id)
                    # R7 P1-07: Strict numeric 0 check (rejects JSON boolean False == 0!).
                    sub_code = sub_resp.get("code") if isinstance(sub_resp, dict) else None
                    sub_data = sub_resp.get("data") if isinstance(sub_resp, dict) else None
                    provider_task_id = sub_data.get("id") if isinstance(sub_data, dict) else None
                    valid_tid = isinstance(provider_task_id, str) and bool(provider_task_id.strip())
                    if not isinstance(sub_resp, dict) or not _is_api_ok_code(sub_code) or not valid_tid:
                        arow = (
                            await db.execute(
                                select(ExperimentBatchAction)
                                .where(ExperimentBatchAction.id == aid)
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            )
                        ).scalar_one()
                        arow.receipt = {
                            **(arow.receipt or {}),
                            "local_task_id": a_task_id,
                            "submit_response": sub_resp if isinstance(sub_resp, dict) else {"raw": str(sub_resp)},
                        }
                        await _sync_child_order(db, arow, status="unverified")
                        await db.commit()
                        raise UnverifiedError(
                            f"供应商提交未返回有效受理任务号（code={sub_code!r}），已保留待核实，未按成功结算"
                        )
                    provider_task_id = provider_task_id.strip()
                    # Independent receipt channels. Keep the exact returned ID even if the
                    # sidecar fails and a fresh transaction must record the evidence.
                    pending_provider_tid = provider_task_id
                    try:
                        _write_durable_provider_receipt(b_folder, batch_id, a_key, attempt_no, a_task_id, provider_task_id)
                    except OSError:
                        receipt_extra["sidecar_failed"] = True
                        log.warning("Sidecar unavailable for %s, persisting task ID in DB", a_key, exc_info=True)
                    arow = (
                        await db.execute(
                            select(ExperimentBatchAction)
                            .where(ExperimentBatchAction.id == aid)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one()
                    cur_rec = dict(arow.receipt or {})
                    same_attempt = int(cur_rec.get("attempt_no") or 1) == attempt_no
                    if same_attempt and _lease_matches(bcheck, lease_token):
                        arow.task_id = provider_task_id
                        cur_rec["local_task_id"] = a_task_id
                        cur_rec["provider_task_id"] = provider_task_id
                        if frame:
                            cur_rec["used_frame"] = frame
                        if receipt_extra.get("sidecar_failed"):
                            cur_rec["sidecar_failed"] = True
                        arow.receipt = cur_rec
                        await _sync_child_order(db, arow, status="running")
                        await db.commit()
                    else:
                        late_list = list(cur_rec.get("late_receipts") or [])
                        late_list.append({
                            "attempt_no": attempt_no,
                            "local_task_id": a_task_id,
                            "provider_task_id": provider_task_id,
                            "recorded_at": datetime.now(timezone.utc).isoformat(),
                            "fenced_token": lease_token,
                        })
                        cur_rec["late_receipts"] = late_list
                        if same_attempt and not cur_rec.get("provider_task_id"):
                            cur_rec["provider_task_id"] = provider_task_id
                            cur_rec["local_task_id"] = a_task_id
                        arow.receipt = cur_rec
                        await db.commit()
                        fenced_out = True
                        break
                a_task_id = provider_task_id
                receipt_extra["provider_task_id"] = provider_task_id
                # R6 P1-02: Register WebAsset + re-check lease + persist media receipt in ONE atomic tx!
                # Do NOT hold the batch row lock while _register_asset runs (avoids blocking recover during
                # slow hooks); lock & verify right before commit and rollback cleanly if revoked!
                async with sf() as db:
                    new_asset = await _register_asset(db, batch.project_id, path, "scene_video", "video/mp4")
                    bcheck = (
                        await db.execute(
                            select(ExperimentBatch)
                            .where(ExperimentBatch.id == batch_id)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one()
                    if bcheck.status not in ACTIVE_STATUSES or not _lease_matches(bcheck, lease_token):
                        await db.rollback()
                        log.warning("batch %s worker fenced out during video asset register; rolled back asset", batch_id)
                        fenced_out = True
                        break
                    media = {"asset_id": new_asset.id, "sha256": sha, "tail": tail_sha, "measured": measured}
                    arow = (
                        await db.execute(
                            select(ExperimentBatchAction)
                            .where(ExperimentBatchAction.id == aid)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one()
                    arow.receipt = {**(arow.receipt or {}), **receipt_extra, "media": media}
                    await _sync_child_order(db, arow, status="running", receipt_extra={"media": media})
                    await db.commit()
                    assets[new_asset.id] = new_asset
                if receipt_extra.get("sidecar_failed"):
                    # Media and returned ID are durable in DB. Require a separate
                    # check of the original provider task before billing this attempt.
                    raise UnverifiedError("本地回执备份失败，已保留任务号，续办时请核对原任务")
                produced_by_key[a_key] = media
                receipt_extra["media"] = media
                # Apply new video take to every consuming variant's in-memory doc snapshot using shared helper!
                _apply_video_media_to_docs(
                    docs, variants, confirmed_subjects, a_consumers, a_payload, media, a_key, a_task_id,
                )
            else:
                if _fault_hook:
                    _fault_hook("before_submit", batch_id, a_key, {"kind": a_kind, "owner": a_owner, "task_id": a_task_id})

                # R6 P1-04: Unify lease AND cancellation check across ALL non-video actions before dispatch!
                async with sf() as db:
                    bcheck = (
                        await db.execute(
                            select(ExperimentBatch)
                            .where(ExperimentBatch.id == batch_id)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one()
                    if bcheck.status not in ACTIVE_STATUSES or not _lease_matches(bcheck, lease_token):
                        fenced_out = True
                        break
                    if (bcheck.outcome or {}).get("cancel_requested"):
                        arow = (
                            await db.execute(
                                select(ExperimentBatchAction)
                                .where(ExperimentBatchAction.id == aid)
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            )
                        ).scalar_one()
                        arow.state = "released"
                        arow.settled_cny = Decimal("0")
                        arow.unverified_cny = Decimal("0")
                        arow.released_cny = cents_decimal(a_limit_c)
                        arow.receipt = {**(arow.receipt or {}), "phase": "pre_submit", "error": "派发前收到取消请求，未执行"}
                        await _sync_child_order(db, arow, status="cancelled", error=arow.receipt["error"])
                        await db.commit()
                        cancelled = True
                        break
                    arow = (
                        await db.execute(
                            select(ExperimentBatchAction)
                            .where(ExperimentBatchAction.id == aid)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one()
                    if a_kind == "post":
                        await _guard_purchase(db, bcheck, aid, a_key)
                        target = bcheck.quote_snapshot["variants"][a_owner]
                        branch = await store._branch(db, batch.project_id, target["branch_id"])
                        if branch.archived or branch.head != target["branch_revision"]:
                            raise _BatchInputChanged(f"变体 {a_owner} 已偏离报价修订，禁止合成")
                    arow.task_id = a_task_id
                    arow.state = "submitted"
                    arow.receipt = {**(arow.receipt or {}), "phase": "submitted", "local_task_id": a_task_id}
                    await _sync_child_order(db, arow, status="running")
                    await db.commit()
                submitted_committed = True

                if _fault_hook:
                    _fault_hook("after_submit_no_receipt", batch_id, a_key, {"kind": a_kind, "owner": a_owner, "task_id": a_task_id})

            if a_kind == "image":
                path = vdir / f"img-{a_key[-8:]}.png"
                color = hashlib.sha256(a_payload.get("visual", "").encode()).hexdigest()[:6]
                Image.new("RGB", (720, 1280), "#" + color).save(path)
                sha = store._hash(path)
                # R7 P1-05: Atomically verify lease/cancel, register image asset, persist receipt, & sync child order!
                async with sf() as db:
                    bcheck = (
                        await db.execute(
                            select(ExperimentBatch)
                            .where(ExperimentBatch.id == batch_id)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one()
                    if bcheck.status not in ACTIVE_STATUSES or not _lease_matches(bcheck, lease_token):
                        await db.rollback()
                        fenced_out = True
                        break
                    if (bcheck.outcome or {}).get("cancel_requested"):
                        arow = (
                            await db.execute(
                                select(ExperimentBatchAction)
                                .where(ExperimentBatchAction.id == aid)
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            )
                        ).scalar_one()
                        arow.state = "released"
                        arow.settled_cny = Decimal("0")
                        arow.unverified_cny = Decimal("0")
                        arow.released_cny = cents_decimal(a_limit_c)
                        arow.receipt = {**(arow.receipt or {}), "phase": "pre_submit", "error": "派发前收到取消请求，未执行"}
                        await _sync_child_order(db, arow, status="cancelled", error=arow.receipt["error"])
                        await db.commit()
                        cancelled = True
                        break
                    await _guard_purchase(db, bcheck, aid, a_key)
                    await check_inputs(db, a_consumers, dispatch=True)
                    new_asset = await _register_asset(db, batch.project_id, path, "scene_image", "image/png")
                    media = {"asset_id": new_asset.id, "sha256": sha}
                    arow = (
                        await db.execute(
                            select(ExperimentBatchAction)
                            .where(ExperimentBatchAction.id == aid)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one()
                    arow.state = "done"
                    arow.settled_cny = cents_decimal(a_limit_c)
                    arow.unverified_cny = Decimal("0")
                    arow.released_cny = Decimal("0")
                    arow.receipt = {**(arow.receipt or {}), "media": media}
                    await _sync_child_order(db, arow, status="completed", receipt_extra={"media": media})
                    await db.commit()
                    assets[new_asset.id] = new_asset
                produced_by_key[a_key] = media
                _apply_purchased_frame(docs, a_consumers, a_payload, media)
                receipt_extra["media"] = media

            elif a_kind == "review":
                async with sf() as db:
                    await check_inputs(db, a_consumers)
                receipt_extra["review"] = "offline_only"

            elif a_kind == "video":
                pass  # Already executed above with separated local prep & strict acceptance verification.

            elif a_kind == "voice":
                text = str(a_payload["text"]).strip()
                secs = float(a_payload["seconds"])
                sid = str(a_payload["shot_id"])
                voice_id = str(a_payload.get("voice") or "")
                mp3_path = vdir / f"voice-{sid[:8]}-{_text_sha(text)[:8]}.mp3"
                from services.generation.fakes import _synthesize_speech_like_tts
                # R7 P1-03, P1-04 & P1-05: Serialize lease/cancel check, TTS synthesis, WebAsset registration,
                # dry_voice receipt, and child order update INSIDE ONE atomic transaction!
                async with sf() as db:
                    bcheck = (
                        await db.execute(
                            select(ExperimentBatch)
                            .where(ExperimentBatch.id == batch_id)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one()
                    if bcheck.status not in ACTIVE_STATUSES or not _lease_matches(bcheck, lease_token):
                        log.warning("batch %s worker fenced out before voice dispatch (token=%s)", batch_id, lease_token)
                        fenced_out = True
                        break
                    if (bcheck.outcome or {}).get("cancel_requested"):
                        arow = (
                            await db.execute(
                                select(ExperimentBatchAction)
                                .where(ExperimentBatchAction.id == aid)
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            )
                        ).scalar_one()
                        arow.state = "released"
                        arow.settled_cny = Decimal("0")
                        arow.unverified_cny = Decimal("0")
                        arow.released_cny = cents_decimal(a_limit_c)
                        arow.receipt = {**(arow.receipt or {}), "phase": "pre_submit", "error": "派发前收到取消请求，未执行"}
                        await _sync_child_order(db, arow, status="cancelled", error=arow.receipt["error"])
                        await db.commit()
                        cancelled = True
                        break
                    await _guard_purchase(db, bcheck, aid, a_key)
                    await check_inputs(db, a_consumers, dispatch=True)
                    _tts_call_log.append({"batch_id": batch_id, "variant": a_owner, "shot_id": sid, "text": text})
                    _, words = await asyncio.to_thread(_synthesize_speech_like_tts, text, str(mp3_path), target_duration_sec=secs)
                    if words and words[-1].end_ms > secs * 1000:
                        raise comp.AlignmentError(f"镜 {a_payload.get('clip_no', sid)} 模拟旁白超出时长窗口")
                    sha = store._hash(mp3_path)
                    new_asset = await _register_asset(db, batch.project_id, mp3_path, "scene_audio", "audio/mpeg")
                    dv = {
                        "shot_id": sid,
                        "asset_id": new_asset.id,
                        "sha256": sha,
                        "is_dry": True,
                        "text_hash": _text_sha(text),
                        "voice": voice_id,
                        "duration": secs,
                        "voice_version": comp.DRY_VOICE_VERSION,
                    }
                    arow = (
                        await db.execute(
                            select(ExperimentBatchAction)
                            .where(ExperimentBatchAction.id == aid)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one()
                    arow.state = "done"
                    arow.settled_cny = cents_decimal(a_limit_c)
                    arow.unverified_cny = Decimal("0")
                    arow.released_cny = Decimal("0")
                    arow.receipt = {**(arow.receipt or {}), "dry_voice": dv}
                    await _sync_child_order(db, arow, status="completed", receipt_extra={"dry_voice": dv})
                    await db.commit()
                    assets[new_asset.id] = new_asset
                k_full = f"{sid}|{dv['text_hash']}|{voice_id}"
                dur_key = f"{k_full}|{round(float(secs), 2):.2f}"
                produced_by_key[a_key] = dv
                produced_dry_voices[dur_key] = dv
                produced_dry_voices[k_full] = dv
                dry_cache[dur_key] = dv
                dry_cache[k_full] = dv
                receipt_extra["dry_voice"] = dv

            elif a_kind == "captions":
                lines = a_payload.get("lines") or []
                receipt_extra["caption_count"] = len(lines)

            elif a_kind == "bgm":
                async with sf() as db:
                    await check_inputs(db, a_consumers)
                receipt_extra["bgm"] = a_payload["bgm"]

            elif a_kind == "mix":
                receipt_extra["mix_version"] = scene_music.MIX_VERSION

            elif a_kind == "post":
                lbl = a_owner
                async with sf() as db:
                    await check_inputs(db, a_consumers)
                cdoc = docs[lbl]
                transition = a_payload.get("transition") or "cut"
                paths, plan = await asyncio.to_thread(comp.timeline_allowing_bgm, cdoc, assets, transition)
                comp.captions(vdir, plan)

                # Build pure dry speech.wav reusing verified dry voices (0 TTS calls for unchanged shots!)
                def _unexpected_tts(shot_id: str, text: str) -> None:
                    _tts_call_log.append({"batch_id": batch_id, "variant": lbl, "shot_id": shot_id, "text": text, "unexpected_in_post": "1"})
                    raise comp.AlignmentError(f"合成阶段检测到未报价的隐式配音：{shot_id}")

                # P1-07 & R5 P2-01: Strictly enforce exact quote-pinned (asset_id, sha256) dry voices!
                # NEVER silently substitute a newer same-window asset; fail loudly if the frozen asset is lost/corrupt.
                variant_dry_map: dict[str, dict[str, Any]] = {}
                for pk, dv in dry_cache.items():
                    variant_dry_map[pk] = dv
                q_reused = ((batch.quote_snapshot or {}).get("variants", {}).get(lbl) or {}).get("reused_items") or []
                for item in q_reused:
                    if item.get("kind") == "dry_voice" and item.get("shot_id") and item.get("asset_id") and item.get("sha256"):
                        pinned_aid = item["asset_id"]
                        pinned_sha = item["sha256"]
                        if not _verify_hydrated_media({"asset_id": pinned_aid, "sha256": pinned_sha}, assets):
                            raise store.Conflict(
                                f"变体 {lbl} 冻结的干声素材（{pinned_aid}）已缺失或被篡改，拒绝静默替换，请重新报价确认"
                            )
                        matched_dv = next(
                            (
                                dv for dv in dry_cache.values()
                                if isinstance(dv, dict)
                                and dv.get("asset_id") == pinned_aid
                                and dv.get("sha256") == pinned_sha
                            ),
                            None,
                        )
                        if matched_dv is None:
                            raise store.Conflict(
                                f"变体 {lbl} 冻结的干声素材（{pinned_aid}）已不可用，拒绝静默替换，请重新报价确认"
                            )
                        pk = f"{matched_dv['shot_id']}|{matched_dv.get('text_hash','')}|{matched_dv.get('voice','')}"
                        dk = f"{pk}|{round(float(matched_dv.get('duration', 0)), 2):.2f}"
                        # Overwrite ALL lookup slots for this shot/text/voice/duration with the exact frozen record!
                        for old_k in [k for k in list(variant_dry_map.keys()) if k.startswith(f"{pk}|")]:
                            del variant_dry_map[old_k]
                        variant_dry_map[f"{dk}|{pinned_aid}"] = matched_dv
                        variant_dry_map[dk] = matched_dv
                        variant_dry_map[pk] = matched_dv
                        variant_dry_map[matched_dv["shot_id"]] = matched_dv
                for pk, dv in produced_dry_voices.items():
                    variant_dry_map[pk] = dv

                speech_wav, voice_ev = await asyncio.to_thread(
                    comp.build_batch_audio,
                    vdir,
                    plan,
                    reused_dry_voices=variant_dry_map,
                    assets=assets,
                    on_tts_call=_unexpected_tts,
                )

                # Mix BGM into separate mixed.wav ONLY if this variant has authorized BGM
                audio_for_compose = speech_wav
                bgm_ev = None
                pcm_vs_r = None
                q_bgm = batch.quote_snapshot["variants"][lbl].get("bgm")
                if q_bgm:
                    try:
                        b_path, b_norm = scene_music.verify_bgm_live(q_bgm, plan["seconds"])
                    except (OSError, ValueError) as exc:
                        raise _BatchInputChanged(f"变体 {lbl} 背景音乐不可用（{exc}）") from exc
                    mixed_wav = await asyncio.to_thread(
                        scene_music.mix_audio_with_bgm,
                        vdir,
                        speech_wav,
                        b_path,
                        b_norm,
                        plan["seconds"],
                        vdir / "mixed.wav",
                    )
                    audio_for_compose = mixed_wav
                    bgm_ev = {**b_norm, "mixed_sha256": store._hash(mixed_wav)}

                final_path = await asyncio.to_thread(comp.compose_with_audio, vdir, paths, plan, audio_for_compose, f"{lbl}_final.mp4")
                await asyncio.to_thread(scene_music._ffmpeg_full_decode_check, final_path)
                final_sha = store._hash(final_path)
                if bgm_ev is not None:
                    r_final_path = resolve_safe_asset_path(assets[exp.final_asset_id].rel_path)
                    pcm_vs_r = await asyncio.to_thread(scene_music.pcm_diff_metrics, r_final_path, final_path)
                async with sf() as db:
                    # R5 P1-01: Verify execution lease & active status in the SAME transaction that registers
                    # final_asset, stages SceneRevision, and updates ExperimentVariant!
                    bcheck = (await db.execute(select(ExperimentBatch).where(ExperimentBatch.id == batch_id).with_for_update())).scalar_one()
                    if bcheck.status not in ACTIVE_STATUSES or not _lease_matches(bcheck, lease_token):
                        log.warning("batch %s worker fenced out before post commit (token=%s)", batch_id, lease_token)
                        fenced_out = True
                        break
                    vb = (
                        await db.execute(
                            select(SceneBranch)
                            .where(
                                SceneBranch.id == variants[lbl].branch_id,
                                SceneBranch.workspace_id == batch.workspace_id,
                                SceneBranch.project_id == batch.project_id,
                            )
                            .with_for_update()
                        )
                    ).scalar_one_or_none()
                    if not vb:
                        raise LookupError(f"变体 {lbl} 分支不存在")
                    if vb.archived:
                        raise store.Conflict(f"变体 {lbl} 分支已归档，暂停写入以保护历史")
                    target = bcheck.quote_snapshot["variants"][lbl]
                    expected_rev = target["branch_revision"]
                    if vb.id != target["branch_id"] or vb.head != expected_rev:
                        raise store.Conflict(
                            f"变体 {lbl} 分支在执行期间已被修改（当前 r{vb.head}，预期 r{expected_rev}），拒绝覆盖用户编辑"
                        )
                    await check_inputs(db, a_consumers)
                    final_asset = await _register_asset(db, batch.project_id, final_path, "scene_video", "video/mp4")
                    # Persist final BGM config BEFORE computing cut_inputs so scene_graph fingerprint matches 100%!
                    if bgm_ev:
                        cdoc["bgm"] = bgm_ev
                    else:
                        cdoc.pop("bgm", None)
                    cdoc["cut"] = sg.cut_inputs(cdoc)
                    cdoc["final"] = {
                        "asset_id": final_asset.id,
                        "sha256": final_sha,
                        "measured": plan["measured"],
                        "bgm": bgm_ev,
                        "dry_voices": voice_ev,
                        "speech_sha256": store._hash(speech_wav),
                        "timeline": plan,
                    }
                    # Mirror the experiment baseline gate: include consumed upstream
                    # scenes, but never reject an unrelated unfinished draft.
                    report = await asyncio.to_thread(store._inspect, deepcopy(cdoc), [*assets.values(), final_asset])
                    if (final_asset.id in report["unavailable_assets"] or "final" in report["planned"]
                            or not sg.cut_ready(cdoc, report)):
                        raise _BatchInputChanged(
                            f"变体 {lbl} 合成后修订不可用，请核对素材和版本：{report['errors']} {report['planned']}"
                        )
                    req_stub = store.CreateBranch(
                        request_id=f"batch:{batch_id}:{lbl}",
                        parent_id=exp.parent_branch_id,
                        revision=exp.parent_revision,
                        name=vb.name,
                    )
                    staged_rev, _ = await store._stage_revision(db, vb, req_stub, cdoc, "experiment_batch_render")
                    v_row = await db.get(ExperimentVariant, variants[lbl].id)
                    v_row.branch_revision = staged_rev.revision
                    v_row.status = "completed"
                    await db.commit()
                    assets[final_asset.id] = final_asset
                    variants[lbl].branch_revision = staged_rev.revision
                receipt_extra = {
                    "media": {"asset_id": final_asset.id, "sha256": final_sha, "measured": plan["measured"]},
                    "speech_sha256": store._hash(speech_wav),
                    "dry_voices": voice_ev,
                    "bgm": bgm_ev,
                    "pcm_vs_r": pcm_vs_r,
                    "branch_revision": staged_rev.revision,
                    "timeline": plan,
                }
                variant_outputs[lbl] = {
                    "status": "completed",
                    "asset_id": final_asset.id,
                    "sha256": final_sha,
                    "measured_sec": plan["measured"],
                    "branch_id": vb.id,
                    "branch_revision": staged_rev.revision,
                    "dry_voices": voice_ev,
                    "bgm": bgm_ev,
                    "pcm_vs_r": pcm_vs_r,
                }

            # Mark action done & settle exact limit amount (lock order: ExperimentBatch -> ExperimentBatchAction)
            async with sf() as db:
                batch = (await db.execute(select(ExperimentBatch).where(ExperimentBatch.id == batch_id).with_for_update())).scalar_one()
                if not _lease_matches(batch, lease_token):
                    log.warning("batch %s worker fenced out before settling action %s", batch_id, aid)
                    fenced_out = True
                    break
                arow = (await db.execute(select(ExperimentBatchAction).where(ExperimentBatchAction.id == aid).with_for_update())).scalar_one()
                arow.state = "done"
                arow.settled_cny = cents_decimal(a_limit_c)
                arow.unverified_cny = Decimal("0")
                arow.released_cny = Decimal("0")
                arow.receipt = {**(arow.receipt or {}), **receipt_extra}
                await _sync_child_order(db, arow, status="completed", receipt_extra=receipt_extra)
                if a_kind == "post":
                    v_out = dict((batch.outcome or {}).get("variants") or {})
                    v_out[a_owner] = variant_outputs[a_owner]
                    batch.outcome = {**(batch.outcome or {}), "variants": v_out, "sequence": (batch.outcome or {}).get("sequence", 0) + 1}
                await db.commit()

        except (NotSubmittedError, ConfirmedFailureError, _BatchInputChanged) as exc:
            log.warning("batch %s action %s explicitly failed/not submitted: %s", batch_id, a_key, exc)
            had_failure = True
            for lbl in a_consumers:
                variant_errors[lbl] = str(exc)
            async with sf() as db:
                bcheck = (await db.execute(select(ExperimentBatch).where(ExperimentBatch.id == batch_id).with_for_update())).scalar_one()
                if not _lease_matches(bcheck, lease_token):
                    fenced_out = True
                    break
                arow = (await db.execute(select(ExperimentBatchAction).where(ExperimentBatchAction.id == aid).with_for_update())).scalar_one()
                arow.state = "failed"
                arow.settled_cny = Decimal("0")
                arow.unverified_cny = Decimal("0")
                arow.released_cny = cents_decimal(a_limit_c)
                arow.receipt = {**(arow.receipt or {}), "error": str(exc)}
                if isinstance(exc, _BatchInputChanged):
                    # A durable intent may already exist, but this worker can prove
                    # no purchase was sent. Do not convert it into an unknown hold.
                    arow.task_id = None
                    arow.receipt = {**arow.receipt, "phase": "pre_submit"}
                    arow.receipt.pop("local_task_id", None)
                await _sync_child_order(db, arow, status="failed", error=str(exc))
                await db.commit()
            if isinstance(exc, _BatchInputChanged):
                for label in pending_labels - variant_outputs.keys():
                    variant_errors.setdefault(label, str(exc))
                break
        except asyncio.CancelledError as exc:
            async with sf() as db:
                bcheck = (await db.execute(select(ExperimentBatch).where(ExperimentBatch.id == batch_id).with_for_update())).scalar_one()
                if not _lease_matches(bcheck, lease_token):
                    raise
                arow = (await db.execute(select(ExperimentBatchAction).where(ExperimentBatchAction.id == aid).with_for_update())).scalar_one()
                if submitted_committed:
                    arow.state = "unknown"
                    arow.settled_cny = None
                    arow.unverified_cny = cents_decimal(a_limit_c)
                    arow.released_cny = Decimal("0")
                    arow.receipt = {**(arow.receipt or {}), "error": f"任务执行被中断（结果待核实）：{type(exc).__name__}"}
                    await _sync_child_order(db, arow, status="unverified", error=arow.receipt["error"])
                else:
                    # Proven pre-submit cancellation: keep phase=pre_submit so recover() knows provider was NOT called.
                    arow.state = "released"
                    arow.settled_cny = Decimal("0")
                    arow.unverified_cny = Decimal("0")
                    arow.released_cny = cents_decimal(a_limit_c)
                    arow.receipt = {**(arow.receipt or {}), "phase": "pre_submit", "error": f"提交前被中断（未发出）：{type(exc).__name__}"}
                    await _sync_child_order(db, arow, status="cancelled", error=arow.receipt["error"])
                await db.commit()
            raise
        except UnverifiedError as exc:
            for lbl in a_consumers:
                variant_errors[lbl] = str(exc)
            async with sf() as db:
                bcheck = (await db.execute(select(ExperimentBatch).where(ExperimentBatch.id == batch_id).with_for_update())).scalar_one()
                if not _lease_matches(bcheck, lease_token):
                    fenced_out = True
                    break
                arow = (await db.execute(select(ExperimentBatchAction).where(ExperimentBatchAction.id == aid).with_for_update())).scalar_one()
                arow.state = "unknown"
                arow.settled_cny = None
                arow.unverified_cny = cents_decimal(a_limit_c)
                arow.released_cny = Decimal("0")
                arow.receipt = {**(arow.receipt or {}), "error": str(exc)}
                await _sync_child_order(db, arow, status="unverified", error=str(exc))
                await db.commit()
        except Exception as exc:
            log.exception("batch %s action %s failed (submitted=%s)", batch_id, a_key, submitted_committed)
            async with sf() as db:
                bcheck = (await db.execute(select(ExperimentBatch).where(ExperimentBatch.id == batch_id).with_for_update())).scalar_one()
                if not _lease_matches(bcheck, lease_token):
                    fenced_out = True
                    break
                arow = (await db.execute(select(ExperimentBatchAction).where(ExperimentBatchAction.id == aid).with_for_update())).scalar_one()
                # The offline image action has no provider side effect. Registration
                # and receipt are atomic; never retry after a lost commit response.
                if a_kind == "image" and arow.state == "done":
                    continue
                if submitted_committed and a_kind != "image":
                    # R8 P1-04: Restore exact provider_task_id from durable sidecar receipt if DB commit rolled back!
                    cur_rec = dict(arow.receipt or {})
                    if not cur_rec.get("provider_task_id"):
                        recovered_tid = (
                            pending_provider_tid if pending_provider_tid and int(cur_rec.get("attempt_no") or 1) == attempt_no
                            else _load_durable_provider_receipt(b_folder, batch_id, arow)
                        )
                        if recovered_tid:
                            cur_rec["provider_task_id"] = recovered_tid
                            if not cur_rec.get("local_task_id") and arow.task_id and not str(arow.task_id).startswith("mock-"):
                                cur_rec["local_task_id"] = arow.task_id
                            arow.task_id = recovered_tid
                    # ANY exception after task submission (e.g. TimeoutError/OSError/drop) keeps hold as unknown!
                    for lbl in a_consumers:
                        variant_errors[lbl] = str(exc)
                    arow.state = "unknown"
                    arow.settled_cny = None
                    arow.unverified_cny = cents_decimal(a_limit_c)
                    arow.released_cny = Decimal("0")
                    cur_rec["error"] = f"已提交但回执异常（结果待核实）：{exc}"
                    arow.receipt = cur_rec
                    await _sync_child_order(db, arow, status="unverified", error=arow.receipt["error"])
                else:
                    had_failure = True
                    for lbl in a_consumers:
                        variant_errors[lbl] = str(exc)
                    arow.state = "failed"
                    arow.settled_cny = Decimal("0")
                    arow.unverified_cny = Decimal("0")
                    arow.released_cny = cents_decimal(a_limit_c)
                    arow.receipt = {**(arow.receipt or {}), "error": str(exc)}
                    await _sync_child_order(db, arow, status="failed", error=str(exc))
                await db.commit()

    if fenced_out:
        log.warning("batch %s worker exiting cleanly after losing execution lease", batch_id)
        return

    # Final reconciliation keeping exact integer-cent conservation!
    # Global lock order (P1-02, R6 P1-01): Workspace -> WebProject -> ExperimentBatch -> ExperimentBatchAction.
    async with sf() as db:
        meta_row = (
            await db.execute(select(ExperimentBatch.workspace_id, ExperimentBatch.project_id).where(ExperimentBatch.id == batch_id))
        ).one_or_none()
        if meta_row is not None:
            await _lock_workspace(db, meta_row[0])
            await db.execute(select(WebProject).filter_by(id=meta_row[1], workspace_id=meta_row[0]).with_for_update())
        batch = (
            await db.execute(
                select(ExperimentBatch)
                .where(ExperimentBatch.id == batch_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        if not _lease_matches(batch, lease_token):
            log.warning("batch %s worker fenced out at final reconciliation", batch_id)
            return
        acts = list(
            (
                await db.execute(
                    select(ExperimentBatchAction)
                    .filter_by(batch_id=batch_id)
                    .order_by(ExperimentBatchAction.seq)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars().all()
        )
        await _reconcile_batch_financials(db, batch, acts, terminal=True)
        for a in acts:
            if a.state == "released":
                await _sync_child_order(db, a, status="cancelled")
            elif a.state == "failed":
                await _sync_child_order(db, a, status="failed")
            elif a.state == "unknown":
                await _sync_child_order(db, a, status="unverified")
            elif a.state == "done":
                await _sync_child_order(db, a, status="completed")
        v_out = dict((batch.outcome or {}).get("variants") or {})
        for lbl in ("A", "B", "C"):
            lbl_unknown = any(lbl in (a.consumers or []) and a.state == "unknown" for a in acts)
            if lbl in variant_outputs and not lbl_unknown:
                v_out[lbl] = variant_outputs[lbl]
            elif lbl_unknown:
                v_out[lbl] = {"status": "unverified", "error": variant_errors.get(lbl, "存在待核实动作")}
            elif lbl in variant_errors:
                v_out[lbl] = {"status": "failed", "error": variant_errors[lbl]}
            elif cancelled:
                v_out[lbl] = {"status": "cancelled"}
        if _needs_reconciliation(acts):
            batch.status = "unverified"
        elif cancelled:
            batch.status = "cancelled"
        elif had_failure or any(a.state != "done" for a in acts):
            batch.status = "partial_failed" if variant_outputs else "failed"
        else:
            batch.status = "completed"
        batch.outcome = {
            **(batch.outcome or {}),
            "lease": _revoke_lease((batch.outcome or {}).get("lease")),
            "variants": v_out,
            "sequence": (batch.outcome or {}).get("sequence", 0) + 1,
        }
        await db.commit()
    await append_project_event(batch.project_id, "experiment_batch", {"batch_id": batch_id, "status": batch.status})


class UnverifiedError(RuntimeError):
    """Raised when an action was submitted but its receipt/usage outcome is indeterminate."""


class NotSubmittedError(RuntimeError):
    """Raised only when evidence proves an action never reached execution/provider."""


class ConfirmedFailureError(RuntimeError):
    """Raised only when provider/pipeline explicitly confirmed failure with zero charge."""


async def _try_recover_post_from_revision(
    db,
    batch: ExperimentBatch,
    a: ExperimentBatchAction,
    variants_by_lbl: dict[str, ExperimentVariant],
    assets: dict[str, WebAsset],
    v_out: dict[str, Any],
) -> bool:
    """Shared idempotent evidence check for post actions whose SceneRevision committed before crash/timeout (P1-05)."""
    if a.kind != "post" or a.owner_label not in variants_by_lbl:
        return False
    var_row = variants_by_lbl[a.owner_label]
    req_key = f"batch:{batch.id}:{a.owner_label}"
    dur_rev = (
        await db.execute(
            select(SceneRevision).filter_by(
                workspace_id=batch.workspace_id,
                project_id=batch.project_id,
                branch_id=var_row.branch_id,
                request_id=req_key,
            )
        )
    ).scalar_one_or_none()
    if dur_rev is None:
        return False
    snap = dur_rev.snapshot or {}
    final_media = snap.get("final")
    if not final_media or not _verify_hydrated_media(final_media, assets):
        return False
    rec = dict(a.receipt or {})
    al = to_cents(a.limit_cny)
    a.state = "done"
    a.settled_cny = cents_decimal(al)
    a.unverified_cny = Decimal("0")
    a.released_cny = Decimal("0")
    bgm_ev = final_media.get("bgm") or snap.get("bgm") or rec.get("bgm")
    dry_ev = final_media.get("dry_voices") or rec.get("dry_voices")
    timeline_ev = final_media.get("timeline") or rec.get("timeline")
    speech_sha = final_media.get("speech_sha256") or rec.get("speech_sha256")
    media_clean = {
        "asset_id": final_media["asset_id"],
        "sha256": final_media["sha256"],
        "measured": final_media.get("measured"),
    }
    rec["media"] = media_clean
    rec["branch_revision"] = dur_rev.revision
    if bgm_ev is not None:
        rec["bgm"] = bgm_ev
    if dry_ev is not None:
        rec["dry_voices"] = dry_ev
    if timeline_ev is not None:
        rec["timeline"] = timeline_ev
    if speech_sha is not None:
        rec["speech_sha256"] = speech_sha
    rec.pop("error", None)
    a.receipt = rec
    # Never overwrite a newer manual branch revision if the user already moved head forward.
    if (var_row.branch_revision or 0) <= dur_rev.revision:
        var_row.branch_revision = dur_rev.revision
        var_row.status = "completed"
    v_out[a.owner_label] = {
        "status": "completed",
        "asset_id": media_clean["asset_id"],
        "sha256": media_clean["sha256"],
        "measured_sec": media_clean.get("measured"),
        "branch_id": var_row.branch_id,
        "branch_revision": dur_rev.revision,
        "dry_voices": dry_ev,
        "bgm": bgm_ev,
        "pcm_vs_r": rec.get("pcm_vs_r"),
    }
    child_extra: dict[str, Any] = {"media": media_clean, "branch_revision": dur_rev.revision}
    if bgm_ev is not None:
        child_extra["bgm"] = bgm_ev
    if dry_ev is not None:
        child_extra["dry_voices"] = dry_ev
    if timeline_ev is not None:
        child_extra["timeline"] = timeline_ev
    if speech_sha is not None:
        child_extra["speech_sha256"] = speech_sha
    await _sync_child_order(db, a, status="completed", receipt_extra=child_extra)
    return True


def _has_blocking_poll_evidence(rec: dict[str, Any]) -> bool:
    """True when prior reconciliation recorded a non-terminal, error, failed, or contradictory status (R4 P1-04, R5 P1-08, R6 P1-08)."""
    if rec.get("billing_conflict") is True or rec.get("provider_media_invalid") is True:
        return True
    if rec.get("provider_poll_failed") is True or rec.get("provider_poll_error_type") or rec.get("provider_poll_error"):
        return True
    poll_st = rec.get("provider_poll_status")
    if poll_st is not None and str(poll_st).strip().lower() not in ("succeeded", "completed"):
        return True
    return False


def _poll_item(polled: Any, task_id: str) -> tuple[dict, str | None]:
    """Exactly one result must identify the queried task, including for archived attempts."""
    if not isinstance(polled, dict) or not _is_api_ok_code(polled.get("code")):
        return {}, "invalid_envelope"
    items = polled.get("data")
    if not isinstance(items, list):
        return {}, "invalid_data"
    matched = [it for it in items if isinstance(it, dict) and it.get("id") == task_id]
    if len(matched) != 1:
        return {}, "task_id_mismatch"
    return matched[0], None


def _append_proof(receipts: list, proof: dict) -> list:
    key = json.dumps(proof, sort_keys=True)
    if any(json.dumps(old, sort_keys=True) == key for old in receipts):
        return receipts
    return [*receipts, proof]


def _remember_archived_poll(rec: dict, result: dict) -> dict:
    """Merge proof only into the matching historical purchase, never into current totals."""
    item, invalid = _poll_item(result.get("polled"), result["provider_task_id"])
    if invalid:
        return rec
    attempts = list(rec.get("attempts") or [])
    identity = ("attempt_no", "local_task_id", "provider_task_id")
    matches = [i for i, old in enumerate(attempts)
               if all(old.get(k) == result.get(k) and old.get(k) for k in identity)]
    if len(matches) != 1:
        return rec
    index = matches[0]
    old = dict(attempts[index])
    proof = {k: item[k] for k in ("id", "status", "charged", "refunded", "billing_status") if k in item}
    receipts = list(old.get("late_receipts") or [])
    # JSON types are evidence: Python considers 1 == True and 0 == False.
    # Re-apply facts even on a replay to repair pre-upgrade partial writes.
    old["late_receipts"] = _append_proof(receipts, proof)
    charged, refunded, _ = _billing_flags(item)
    if charged:
        old["billing_ever_charged"] = True
    if refunded:
        old.update(billing_proof="refunded", billing_resolution="refunded",
                   billing_reversed=True, billing_conflict=False, billing_confirmed_charged=False)
    elif (charged or contradicts_closure(old, item)) and _net_zero_proof(old) != "refunded":
        # This attempt was closed as not submitted. Do not backdate the new
        # purchase, lose the exposure, or deduct the old amount a second time.
        old.pop("billing_resolution", None)
        old.update(billing_conflict=True, billing_proof="conflict")
        if charged:
            old["billing_confirmed_charged"] = True
    attempts[index] = old
    return {**rec, "attempts": attempts,
            "history_billing_conflict": _historical_dispute({"attempts": attempts})}


def _late_free_delivery(rec: dict, pr: dict) -> dict | None:
    """A prior poll already proved completion and zero net cost.

    Keep the contradictory delivery notice as evidence. A new positive debit
    without reversal must still flow through the full reconciliation path.
    """
    if (not _net_zero_proof(rec) or not rec.get("media")
            or rec.get("provider_poll_status") not in ("succeeded", "completed")):
        return None
    item, invalid = _poll_item(pr.get("polled"), pr["provider_task_id"])
    if invalid or str(item.get("status", "")).strip().lower() in ("succeeded", "completed"):
        return None
    charged, refunded, _ = _billing_flags(item)
    if charged and not refunded and not rec.get("billing_reversed"):
        return None
    proof = {k: item[k] for k in ("id", "status", "charged", "refunded", "billing_status") if k in item}
    prior = rec.get("late_receipts") or []
    updated = dict(rec)
    updated["late_receipts"] = _append_proof(prior, proof)
    if charged:
        updated["billing_ever_charged"] = True
    if refunded:
        updated.update(billing_reversed=True, billing_proof="refunded", billing_resolution="refunded")
    return updated


def _weak_late_poll(rec: dict, pr: dict) -> bool:
    """A lookup failure/non-final status cannot retract a verified terminal result."""
    if rec.get("provider_poll_status") not in ("completed", "succeeded") and not rec.get("billing_resolution"):
        return False
    if "poll_error" in pr:
        return True
    if "polled" not in pr:
        return False
    item, invalid = _poll_item(pr["polled"], pr["provider_task_id"])
    status = str(item.get("status") or "").strip().lower()
    if invalid:
        return True
    if status in ("succeeded", "completed", "failed", "cancelled", "not_submitted"):
        return False
    # A processing response repeating the known price is still not newer
    # evidence. Only a different financial fact warrants reconciliation.
    charged, refunded, free = _billing_flags(item)
    proof = rec.get("billing_proof")
    if rec.get("billing_reversed") is True:
        return True
    return not (refunded or (charged and proof != "charged") or (free and proof != "unbilled"))


def _reconcile_provider_poll_response(
    polled: Any,
    prov_tid: str,
    rec: dict[str, Any],
    assets: dict[str, WebAsset],
) -> tuple[str | None, dict[str, Any]]:
    """Strictly verify poll envelope, exact task ID, terminal state, billing proof, & media integrity (P1-04, P1-05, R6 P1-09, R7 P1-06/P1-07)."""
    new_rec = dict(rec)
    item, invalid = _poll_item(polled, prov_tid)
    if invalid:
        new_rec["provider_poll_status"] = invalid
        return None, new_rec
    st_l = str(item.get("status") or "").strip().lower()
    new_rec["provider_poll_status"] = st_l or "unknown"
    new_rec.pop("provider_poll_error", None)
    new_rec.pop("provider_poll_failed", None)
    new_rec.pop("provider_poll_error_type", None)
    curr_charged, proven_reversed, proven_unbilled = _billing_flags(item)
    prior_reversed = rec.get("billing_reversed") is True or rec.get("billing_proof") == "refunded"
    prior_ever_charged = bool(
        rec.get("billing_ever_charged") or rec.get("billing_confirmed_charged") or rec.get("billing_proof") == "charged"
    )
    prior_charged = prior_ever_charged and not prior_reversed
    prior_conflict = bool(rec.get("billing_conflict"))
    prior_proof = rec.get("billing_proof")
    curr_has_proof = curr_charged or proven_reversed or proven_unbilled
    # R7 P1-06 & R8 P1-03: Unified deterministic billing precedence for THIS attempt only.
    # 1) Full refund/reversal ALWAYS wins over charged=True in the SAME or earlier receipt!
    # 2) Same-receipt contradiction (charged=True & unbilled without refund) sets conflict & freezes.
    # 3) An unresolved prior billing_conflict is NEVER cleared by an omitted-field receipt.
    # 4) Late charged notice after proven reversal preserves refunded net zero (no double charge).
    if proven_reversed or prior_reversed:
        if curr_charged or prior_ever_charged:
            new_rec["billing_ever_charged"] = True
        new_rec["billing_proof"] = "refunded"
        new_rec["billing_reversed"] = True
        new_rec.pop("billing_confirmed_charged", None)
        new_rec.pop("billing_conflict", None)
    elif curr_charged and proven_unbilled:
        new_rec["billing_confirmed_charged"] = True
        new_rec["billing_ever_charged"] = True
        new_rec["billing_proof"] = "conflict"
        new_rec["billing_conflict"] = True
        new_rec["error"] = "供应商回执同时显示未计费与已计费，保留待核实"
    elif curr_charged:
        new_rec["billing_ever_charged"] = True
        new_rec["billing_confirmed_charged"] = True
        if prior_proof == "unbilled" or (prior_conflict and prior_proof == "conflict"):
            new_rec["billing_conflict"] = True
            new_rec["billing_proof"] = "conflict"
            new_rec["error"] = "供应商回执（已计费）与历史未计费证据冲突，保留待核实"
        else:
            new_rec["billing_proof"] = "charged"
            new_rec.pop("billing_conflict", None)
    elif proven_unbilled:
        if prior_charged and not prior_reversed:
            new_rec["billing_conflict"] = True
            new_rec["billing_proof"] = "conflict"
            new_rec["error"] = "供应商回执（未计费）与历史已计费证据冲突，保留待核实"
        else:
            new_rec["billing_proof"] = "unbilled"
            new_rec.pop("billing_conflict", None)
    elif prior_conflict and not curr_has_proof:
        # Omitted billing fields can NEVER dissolve an existing unresolved conflict!
        new_rec["billing_conflict"] = True
        new_rec["billing_proof"] = "conflict"
    effective_proof = new_rec.get("billing_proof") or prior_proof
    if effective_proof == "conflict":
        new_rec.pop("billing_resolution", None)
    if st_l in ("succeeded", "completed"):
        new_rec["provider_reported_delivery"] = True
    delivered = rec.get("provider_reported_delivery") or rec.get("provider_poll_status") in ("succeeded", "completed")
    if delivered and st_l in ("not_submitted", "failed", "cancelled") and not (prior_reversed or proven_reversed):
        new_rec.update(provider_reported_delivery=True, billing_conflict=True, billing_proof="conflict",
                       error="供应商已完成与未交付回执冲突，已暂停重发")
        new_rec.pop("billing_resolution", None)
        return None, new_rec
    if st_l == "not_submitted":
        has_media = bool(new_rec.get("media"))
        # R5 P1-07: `not_submitted` MUST NEVER erase current or historical charged evidence unless explicitly reversed!
        if (prior_charged or curr_charged) and not proven_reversed and not prior_reversed:
            new_rec["billing_confirmed_charged"] = True
            new_rec["billing_ever_charged"] = True
            new_rec["billing_conflict"] = True
            new_rec["error"] = "供应商回执（not_submitted）与已计费证据冲突，已暂停重发并保留待核实"
            return None, new_rec
        # A reversal proves the net charge, not that delivery never happened.
        if has_media:
            new_rec["billing_conflict"] = True
            new_rec["error"] = "供应商回执（not_submitted）与已登记视频产物冲突，已暂停重发并保留待核实"
            return None, new_rec
        if new_rec.get("billing_conflict"):
            return None, new_rec
        new_rec.pop("billing_conflict", None)
        return "not_submitted", new_rec
    if st_l in ("failed", "cancelled"):
        new_rec["provider_confirmed_failed"] = True
        proven_charged = curr_charged or prior_charged
        has_media = bool(new_rec.get("media"))
        if proven_charged and not proven_reversed and not prior_reversed:
            new_rec["billing_confirmed_charged"] = True
            new_rec["billing_ever_charged"] = True
            new_rec["billing_conflict"] = True
            new_rec["error"] = f"供应商回执（{st_l}）显示已计费，已暂停重发并保留待核实"
            return None, new_rec
        if (proven_unbilled or proven_reversed or prior_reversed) and not has_media:
            if new_rec.get("billing_conflict"):
                return None, new_rec
            new_rec.pop("billing_conflict", None)
            if proven_reversed or prior_reversed:
                new_rec.pop("billing_confirmed_charged", None)
                new_rec["billing_reversed"] = True
            return "not_submitted", new_rec
        if (proven_unbilled or proven_reversed) and has_media:
            new_rec["billing_conflict"] = True
            new_rec["error"] = f"供应商回执（{st_l}）与已登记视频产物冲突，请人工核对后再决定是否重发"
            return None, new_rec
        new_rec["billing_conflict"] = True
        new_rec["error"] = (
            f"供应商回执（{st_l}）与已登记视频产物冲突且缺少计费依据，已暂停重发并保留待核实"
            if has_media
            else f"供应商回执（{st_l}）缺少计费依据，已暂停重发并保留待核实"
        )
        return None, new_rec
    if st_l in ("succeeded", "completed"):
        # R6 P1-09, R7 P1-06 & R8 P1-03: Unresolved conflict blocks settlement even if media is valid!
        if new_rec.get("billing_conflict") is True or effective_proof == "conflict":
            new_rec["billing_conflict"] = True
            new_rec["error"] = new_rec.get("error") or "供应商回执计费信息存在冲突，保留待核实"
            return None, new_rec
        if effective_proof in ("unbilled", "refunded"):
            new_rec["billing_resolution"] = effective_proof
        media = new_rec.get("media")
        if media and _verify_hydrated_media(media, assets):
            new_rec.pop("provider_media_invalid", None)
            new_rec.pop("billing_conflict", None)
            new_rec.pop("error", None)
            if effective_proof == "refunded":
                new_rec.pop("billing_confirmed_charged", None)
                new_rec["billing_reversed"] = True
                return "verified_refunded", new_rec
            if effective_proof == "unbilled":
                return "verified_unbilled", new_rec
            return "verified_done", new_rec
        # Provider succeeded but local file is missing/corrupt/unregistered: keep unverified (NEVER lose billing_proof!)
        new_rec["provider_media_invalid"] = bool(media)
        new_rec["error"] = (
            "供应商任务已完成，但本地产物文件缺失或校验失败（暂不可用，保持待核实）"
            if media
            else "供应商任务已完成，但本地产物尚未登记（保持待核实）"
        )
        return None, new_rec
    return None, new_rec


async def _project_disputes(db, batch, actions):
    if not any(needs_projection(batch.outcome or {}, a.receipt or {}) for a in actions):
        return False
    await _reconcile_batch_financials(db, batch, actions, terminal=True)
    batch.status = "unverified"
    batch.outcome = {**batch.outcome, "sequence": batch.outcome.get("sequence", 0) + 1}
    return True


async def project_legacy_risk(db, ws, pending):
    """Catch up skipped upgrades under the workspace lock, without waiting
    for another project's dispatch or committing the caller's reservation.
    """
    locations = await db.execute(select(ExperimentBatch.id, ExperimentBatch.project_id).where(
        ExperimentBatch.workspace_id == ws, ExperimentBatch.id.in_(pending),
    ).order_by(ExperimentBatch.project_id, ExperimentBatch.id))
    for bid, pid in locations:
        await db.execute(select(WebProject.id).filter_by(id=pid, workspace_id=ws).with_for_update(nowait=True))
        batch = (await db.execute(select(ExperimentBatch).filter_by(id=bid, workspace_id=ws)
                                  .with_for_update(nowait=True).execution_options(populate_existing=True))).scalar_one()
        if batch.status in ACTIVE_STATUSES or _is_lease_alive(bid, batch.outcome):
            raise usage.QuotaExceeded("历史计费争议尚未补登，请稍后再试")
        actions = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=bid)
                                    .order_by(ExperimentBatchAction.seq).with_for_update(nowait=True)
                                    .execution_options(populate_existing=True))).scalars().all()
        await _project_disputes(db, batch, actions)
        if batch.outcome.get("unattributed_actions"):
            raise usage.QuotaExceeded("历史计费争议无法确定原账期，请先核对")
    await db.flush()


async def recover() -> dict[str, int]:
    """Startup & idempotent recovery for queued/running (and durably recoverable unverified) batches.

    Always safe to run even when generation/studio switches are turned off.
    - Persisted media/dry_voice receipt matching disk -> idempotently finalize as done (no re-charge).
    - Post action with committed SceneRevision & matching disk SHA-256 -> finalize as done idempotently.
    - submitting/submitted without receipt -> keep unverified hold as unknown (never blind re-submit!).
    - ready actions on interrupted batch -> release unused allowance cleanly.
    """
    sf = connection.get_session_factory()
    summary = {"scanned": 0, "recovered_unverified": 0, "recovered_cancelled": 0, "recovered_partial": 0, "recovered_completed": 0}
    async with sf() as db:
        scan_ids = list(
            (
                await db.execute(
                    select(ExperimentBatch.id).where(ExperimentBatch.status.in_(ACTIVE_STATUSES + ("unverified",)))
                )
            ).scalars().all()
        )
        # Before this version a completed/released batch could contain a
        # charged archived purchase with no corresponding hold. Rebuild that
        # risk once under the same locks, including rows with no summary flag.
        upgrade = await unprojected_batches(db)
        reading = set((await db.execute(select(ExperimentBatch.id).where(
            ExperimentBatch.outcome["billing_readers"][0]["reader"].as_string().is_not(None)
        ))).scalars())
    for bid in dict.fromkeys([*scan_ids, *upgrade, *reading]):
        if bid in _batch_workers and not _batch_workers[bid].done():
            continue
        # R8 P2-01: Acquire ExperimentBatch with NOWAIT inside retry loop so recover() NEVER holds
        # the Workspace row lock while waiting for an in-flight dispatch transaction!
        batch_deadline = time.monotonic() + 0.5
        while True:
            retry_lock = False
            async with usage.reservation_lock, sf() as db:
                # R6 P1-01: Fetch ONLY immutable locator scalars before locking so we never reuse a stale
                # identity-map ExperimentBatch row after waiting on Workspace/Project/Batch locks!
                meta_row = (
                    await db.execute(
                        select(ExperimentBatch.workspace_id, ExperimentBatch.project_id, ExperimentBatch.status)
                        .where(ExperimentBatch.id == bid)
                    )
                ).one_or_none()
                if not meta_row or (bid not in upgrade and bid not in reading and meta_row[2] not in (*ACTIVE_STATUSES, "unverified")):
                    break
                ws_id, proj_id, _ = meta_row
                # Global lock order (P1-02): Workspace -> WebProject -> ExperimentBatch -> ExperimentBatchAction.
                await _lock_workspace(db, ws_id)
                await db.execute(
                    select(WebProject)
                    .filter_by(id=proj_id, workspace_id=ws_id)
                    .with_for_update()
                )
                try:
                    batch = (
                        await db.execute(
                            select(ExperimentBatch)
                            .where(ExperimentBatch.id == bid)
                            .with_for_update(nowait=True)
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one_or_none()
                except Exception as lock_exc:
                    if not _is_lock_not_available(lock_exc):
                        raise
                    await db.rollback()
                    if time.monotonic() >= batch_deadline:
                        log.info("Skipping locked batch %s, retry on next recovery", bid)
                        break
                    retry_lock = True
                if not retry_lock:
                    if not batch or (bid not in upgrade and bid not in reading and batch.status not in (*ACTIVE_STATUSES, "unverified")):
                        break
                    # Recompute eligibility strictly from the FRESH locked row (NEVER from pre-lock state)!
                    was_unverified = batch.status == "unverified"
                    # P1-01: Cross-process lease check! Never steal or release an active batch held by another live process!
                    if not was_unverified and _is_lease_alive(bid, batch.outcome):
                        break
                    b_folder_rec = _batch_folder(batch)
                    acts = list(
                        (
                            await db.execute(
                                select(ExperimentBatchAction)
                                .filter_by(batch_id=bid)
                                .order_by(ExperimentBatchAction.seq)
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            )
                        ).scalars().all()
                    )
                    retired = _retire_refunded_readers(batch, acts)
                    if batch.status not in ACTIVE_STATUSES and (bid in upgrade or not was_unverified):
                        projected = bid in upgrade and await _project_disputes(db, batch, acts)
                        if projected or retired:
                            await db.commit()
                            _clean_retired(b_folder_rec, retired)
                            summary["scanned"] += 1
                            summary["recovered_unverified"] += 1
                        break
                    assets = {a.id: a for a in await store._assets(db, batch.project_id)}
                    variants_by_lbl = {
                        v.label: v
                        for v in (
                            await db.execute(
                                select(ExperimentVariant).filter_by(
                                    workspace_id=batch.workspace_id,
                                    project_id=batch.project_id,
                                    experiment_id=batch.experiment_id,
                                )
                            )
                        ).scalars().all()
                    }
                    v_out = dict((batch.outcome or {}).get("variants") or {})
                    has_done = False
                    recovered_any = False
                    for a in acts:
                        if a.state == "done":
                            has_done = True
                            if not was_unverified:
                                await _sync_child_order(db, a, status="completed")
                            continue
                        rec = dict(a.receipt or {})
                        # R8 P1-04: Restore durable sidecar provider_task_id if a DB receipt commit failed!
                        if a.kind == "video" and not rec.get("provider_task_id"):
                            recovered_tid = _load_durable_provider_receipt(b_folder_rec, bid, a)
                            if recovered_tid:
                                rec["provider_task_id"] = recovered_tid
                                if not rec.get("local_task_id") and a.task_id and not str(a.task_id).startswith("mock-"):
                                    rec["local_task_id"] = a.task_id
                                a.task_id = recovered_tid
                                a.receipt = rec
                                recovered_any = True
                        if not was_unverified and _is_proven_pre_submit(a):
                            # Proven pre-submit interruption (provider never invoked): release safely so resume can retry!
                            a.state = "released"
                            a.settled_cny = Decimal("0")
                            a.unverified_cny = Decimal("0")
                            a.released_cny = a.limit_cny
                            rec["error"] = rec.get("error") or "提交前中断（未发出至供应商，可安全续办）"
                            a.receipt = rec
                            await _sync_child_order(db, a, status="cancelled", error=rec["error"])
                            recovered_any = True
                            continue
                        if a.state in ("submitting", "submitted", "unknown"):
                            # 1) P1-04: Never override a non-terminal, failed, or contradictory poll status with local media!
                            persisted_media = rec.get("media") or rec.get("dry_voice")
                            if a.kind != "video" and persisted_media and not _has_blocking_poll_evidence(rec) and _verify_hydrated_media(persisted_media, assets):
                                al = to_cents(a.limit_cny)
                                a.state = "done"
                                if rec.get("billing_resolution") in ("unbilled", "refunded") or rec.get("billing_proof") in ("unbilled", "refunded"):
                                    a.settled_cny = Decimal("0")
                                    a.unverified_cny = Decimal("0")
                                    a.released_cny = cents_decimal(al)
                                else:
                                    a.settled_cny = cents_decimal(al)
                                    a.unverified_cny = Decimal("0")
                                    a.released_cny = Decimal("0")
                                await _sync_child_order(db, a, status="completed")
                                has_done = True
                                recovered_any = True
                                continue
                            # 2) Shared idempotent post recovery via durable SceneRevision (P1-05 & P1-07)!
                            if await _try_recover_post_from_revision(db, batch, a, variants_by_lbl, assets, v_out):
                                has_done = True
                                recovered_any = True
                                continue
                            if not was_unverified:
                                a.state = "unknown"
                                a.settled_cny = None
                                a.unverified_cny = a.limit_cny
                                a.released_cny = Decimal("0")
                                rec["error"] = rec.get("error") or "进程中断前已提交，结果待核实（已保留预留额度）"
                                a.receipt = rec
                                await _sync_child_order(db, a, status="unverified", error=rec["error"])
                    if was_unverified and not recovered_any:
                        if retired:
                            await db.commit()
                            _clean_retired(b_folder_rec, retired)
                        break
                    summary["scanned"] += 1
                    await _reconcile_batch_financials(db, batch, acts, terminal=True)
                    for a in acts:
                        if a.state == "released":
                            await _sync_child_order(db, a, status="cancelled")
                    if _needs_reconciliation(acts):
                        batch.status = "unverified"
                        summary["recovered_unverified"] += 1
                    elif has_done and all(a.state == "done" for a in acts):
                        batch.status = "completed"
                        summary["recovered_completed"] += 1
                    elif has_done:
                        batch.status = "partial_failed"
                        summary["recovered_partial"] += 1
                    else:
                        batch.status = "cancelled"
                        summary["recovered_cancelled"] += 1
                    for lbl in ("A", "B", "C"):
                        if any(lbl in (a.consumers or []) and a.state == "unknown" for a in acts):
                            v_out[lbl] = {"status": "unverified", "error": "进程中断，存在待核实动作"}
                        elif (v_out.get(lbl) or {}).get("status") in ("queued", "running"):
                            v_out[lbl] = {"status": "cancelled" if batch.status == "cancelled" else "failed"}
                    batch.outcome = {
                        **(batch.outcome or {}),
                        "lease": _revoke_lease((batch.outcome or {}).get("lease")),
                        "variants": v_out,
                        "recovered_at": datetime.now(timezone.utc).isoformat(),
                        "sequence": (batch.outcome or {}).get("sequence", 0) + 1,
                    }
                    await db.commit()
                    _clean_retired(b_folder_rec, retired)
                    break
            if retry_lock:
                await asyncio.sleep(0.05)
    return summary


async def cancel_batch(pid: str, exp_id: str, batch_id: str) -> dict[str, Any]:
    """Cancel only not-yet-started actions; preserve done/settled and keep unknown actions unverified."""
    # R8 P2-01: Use NOWAIT on ExperimentBatch with rollback-and-retry so cancel NEVER holds Workspace lock
    # while an in-flight dispatch transaction runs!
    deadline = time.monotonic() + 30.0
    while True:
        retry_lock = False
        async with usage.reservation_lock, connection.get_session_factory()() as db:
            await _lock_workspace(db, context.current_workspace())
            owner, exp, _ = await _load_experiment_bundle(db, pid, exp_id, lock_project=True)
            try:
                batch = (
                    await db.execute(
                        select(ExperimentBatch)
                        .filter_by(id=batch_id, workspace_id=owner.workspace_id, project_id=owner.id, experiment_id=exp.id)
                        .with_for_update(nowait=True)
                        .execution_options(populate_existing=True)
                    )
                ).scalar_one_or_none()
            except Exception as lock_exc:
                if not _is_lock_not_available(lock_exc):
                    raise
                await db.rollback()
                if time.monotonic() >= deadline:
                    raise store.Conflict("派发尚在进行，取消未生效，请刷新后重试") from None
                retry_lock = True
            if not retry_lock:
                if not batch:
                    raise LookupError("批次不存在")
                acts = list(
                    (
                        await db.execute(
                            select(ExperimentBatchAction)
                            .filter_by(batch_id=batch.id)
                            .order_by(ExperimentBatchAction.seq)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalars().all()
                )
                if batch.status in ACTIVE_STATUSES:
                    batch.outcome = {**(batch.outcome or {}), "cancel_requested": True}
                    worker_alive = _is_lease_alive(batch.id, batch.outcome)
                    if batch.status == "queued" or not worker_alive:
                        for a in acts:
                            if _is_proven_pre_submit(a):
                                # R5 P1-05: Proven pre-submit action is safely released on cancel (never frozen forever!).
                                a.state = "released"
                                a.settled_cny = Decimal("0")
                                a.unverified_cny = Decimal("0")
                                a.released_cny = a.limit_cny
                                await _sync_child_order(db, a, status="cancelled", error="取消时处于提交前准备阶段（未发出），已释放额度")
                            elif a.state in ("submitting", "submitted"):
                                a.state = "unknown"
                                a.settled_cny = None
                                a.unverified_cny = a.limit_cny
                                a.released_cny = Decimal("0")
                                await _sync_child_order(db, a, status="unverified", error="取消时动作已提交，保留待核实")
                        has_unknown = _needs_reconciliation(acts)
                        await _reconcile_batch_financials(db, batch, acts, terminal=True)
                        for a in acts:
                            if a.state == "released":
                                await _sync_child_order(db, a, status="cancelled")
                        batch.status = "unverified" if has_unknown else "cancelled"
                        batch.outcome = {**(batch.outcome or {}), "lease": _revoke_lease((batch.outcome or {}).get("lease"))}
                    await db.commit()
                    # R5 P1-03: Refresh expired server-updated columns (updated_at) so serialization never throws MissingGreenlet!
                    await db.refresh(batch)
                acts = list(
                    (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=batch.id).order_by(ExperimentBatchAction.seq))).scalars().all()
                )
                return await _present_batch(db, batch, acts)
        if retry_lock:
            await asyncio.sleep(0.05)


_POLL_ID = ("action_id", "attempt_no", "provider_task_id", "local_task_id")


def _poll_journal_path(folder, reader, target):
    # The shared batch folder already holds the durable submission receipts.
    key = json.dumps([reader, *(target[k] for k in _POLL_ID)])
    return folder / f"poll-{_text_sha(key)}.json"


def _remove_journal(path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log.warning("Could not clean up poll journal %s", path, exc_info=True)


@contextmanager
def _poll_journal(path, *, create):
    """OS releases ownership on process death, not on a wall-clock deadline."""
    with path.open("x+b" if create else "r+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            if create:
                raise
            yield None
            return
        yield stream


def _poll_proof(pt, polled):
    item, invalid = _poll_item(polled, pt["provider_task_id"])
    if invalid:
        return None
    return {k: item[k] for k in ("id", "status", "charged", "refunded", "billing_status") if k in item}


def _write_poll_journal(stream, proof):
    # Do this before the next await. If the disk is full, still try DB staging.
    # Missing/corrupt journals fail closed if neither storage path succeeds.
    try:
        stream.seek(0)
        stream.write(json.dumps(proof).encode())
        stream.truncate()
        stream.flush()
        os.fsync(stream.fileno())
    except OSError:
        log.exception("Could not persist poll journal %s; retaining DB hold", stream.name)
        try:
            stream.close()
        except OSError:
            log.warning("Failed to close poll journal %s", stream.name, exc_info=True)
        _remove_journal(Path(stream.name))


def _register_readers(readers, targets, reader_id, now, folder, journals):
    """Transfer a crashed reader's evidence, never its authority to write.

    A lease only covers the lookup. After the provider replies the next owner
    must replay the durable result before a fresh lookup can release its hold.
    """
    keep = list(readers)
    for pt in targets:
        identity = {k: pt[k] for k in _POLL_ID}
        new = dict(identity, reader=reader_id, until=now + 180)
        for old in readers:
            if old["until"] > now or any(old.get(k) != v for k, v in identity.items()
                                         if k != "local_task_id" or k in old):
                continue
            if "proof" in new:
                continue  # Another distinct reader still owns a hold.
            proof = old.get("proof")
            if old.get("journal"):
                path = _poll_journal_path(folder, old["reader"], pt)
                if not proof:
                    try:
                        with _poll_journal(path, create=False) as stream:
                            if stream is None:
                                continue  # Still polling or persisting: keep its registration.
                            raw = stream.read()
                        if raw != b"pending":
                            proof = json.loads(raw)
                            if not isinstance(proof, dict) or proof.get("id") != pt["provider_task_id"]:
                                raise ValueError("invalid task")
                    except (OSError, ValueError) as exc:
                        raise store.Conflict("核对凭据无法验证，保留原任务额度") from exc
                pt.setdefault("retired", []).append(path)
            if proof:
                new["proof"] = pt["replay"] = proof
            keep.remove(old)
        if "replay" not in pt:
            path = _poll_journal_path(folder, reader_id, pt)
            pt["journal"] = journals.enter_context(_poll_journal(path, create=True))
            # An empty file can also be a truncated debit, never proof of
            # a crash before the provider responded.
            pt["journal"].write(b"pending")
            pt["journal"].flush()
            os.fsync(pt["journal"].fileno())
            new["journal"] = True
        keep.append(new)
    return keep


async def _stage_poll_proof(sf, batch_id, reader_id, pt, polled):
    """Persist the exact provider facts before waiting on any reservation lock."""
    proof = _poll_proof(pt, polled)
    if not proof:
        return
    async with sf() as db:
        batch = (await db.execute(select(ExperimentBatch).filter_by(id=batch_id).with_for_update())).scalar_one()
        readers = list(batch.outcome.get("billing_readers", ()))
        for i, r in enumerate(readers):
            if r["reader"] == reader_id and all(r[k] == pt[k] for k in _POLL_ID):
                readers[i] = {**r, "proof": proof}
                batch.outcome = {**batch.outcome, "billing_readers": readers}
                await db.commit()
                return
        raise store.Conflict("核对已由其他进程接管，请刷新后再试")


async def _reserve_recheck(db, workspace, owner, batch, actions):
    """An unbilled repair may reveal a debit. Reopen the original period's
    hold atomically with reader registration, or roll back before polling.
    """
    if not any(a.kind == "video" and _net_zero_proof(a.receipt or {}) == "unbilled"
               and _pending_reads(batch, a, a.receipt) for a in actions):
        return
    await usage.require_projected_risk(db, owner.workspace_id)
    balances = await budget.funds(db, owner)
    before = batch.unverified_cny + Decimal(str(batch.outcome.get("additional_risk_cny", 0)))
    spent = await usage._spent(db, owner.workspace_id)
    await _reconcile_batch_financials(db, batch, actions, terminal=False)
    await db.flush()
    if batch.outcome.get("unattributed_actions"):
        raise store.Conflict("无法确认原任务的账期，暂不能重新核对")
    remaining = balances["project_remaining_cny"]
    exposure = batch.unverified_cny + Decimal(str(batch.outcome["additional_risk_cny"]))
    if remaining is not None and exposure - before > Decimal(str(remaining)):
        raise usage.QuotaExceeded("项目预算不足，暂不能预留修复查单额度")
    if workspace and workspace.monthly_budget_cny is not None:
        after = await usage._spent(db, owner.workspace_id)
        if after > spent and after > workspace.monthly_budget_cny:
            raise usage.QuotaExceeded("工作区月额度不足，暂不能预留修复查单额度")


async def resume_batch(pid: str, exp_id: str, batch_id: str, *, execute_inline: bool = True) -> dict[str, Any]:
    """Recover unknown actions (never blind re-submit), re-validate remaining inputs/rates/budget, & resume net delta."""
    with ExitStack() as journals:
        return await _resume_batch(pid, exp_id, batch_id, execute_inline, journals)


async def _resume_batch(pid, exp_id, batch_id, execute_inline, journals):
    if not render_enabled():
        raise LookupError("当前工作区未开放离线批量渲染或创作模式")
    ticket = None
    ws = context.current_workspace()
    sf = connection.get_session_factory()
    # Register the exact readers under a short batch lock. Never keep locks
    # across provider I/O. A second process can finish delivery, but cannot
    # lend this purchase's risk allowance to another project in the meantime.
    reader_id = uuid4().hex
    poll_targets: list[dict[str, Any]] = []
    async with sf() as db:
        workspace = await _lock_workspace(db, ws)
        owner_pre, exp_pre, _ = await _load_experiment_bundle(db, pid, exp_id, lock_project=True)
        ws = owner_pre.workspace_id
        batch_pre = (await db.execute(
            select(ExperimentBatch).filter_by(id=batch_id, workspace_id=ws, project_id=pid, experiment_id=exp_id)
            .with_for_update()
        )).scalar_one_or_none()
        if not batch_pre or batch_pre.workspace_id != owner_pre.workspace_id or batch_pre.project_id != owner_pre.id or batch_pre.experiment_id != exp_pre.id:
            raise LookupError("批次不存在")
        if _is_lease_alive(batch_pre.id, batch_pre.outcome):
            raise store.Conflict("批次仍有活跃执行者正在运行，请稍后再续办")
        if batch_pre.status not in ("completed", "partial_failed", "failed", "unverified", "cancelled"):
            raise store.Conflict(f"当前状态 ({batch_pre.status}) 不支持续办")
        phase0_token = int(((batch_pre.outcome or {}).get("lease") or {}).get("token") or 0)
        phase0_cancel = bool((batch_pre.outcome or {}).get("cancel_requested"))
        b_folder_pre = _batch_folder(batch_pre)
        acts_pre = list(
            (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=batch_pre.id)
                              .order_by(ExperimentBatchAction.seq).with_for_update())).scalars().all()
        )
        retired = _retire_refunded_readers(batch_pre, acts_pre)
        readers = (batch_pre.outcome or {}).get("billing_readers", [])
        if batch_pre.status == "completed" and not readers and not _needs_reconciliation(acts_pre):
            if retired:
                await db.commit()
                _clean_retired(b_folder_pre, retired)
            return await _present_batch(db, batch_pre, acts_pre)
        for a in acts_pre:
            rec = a.receipt or {}
            # An explicit reconciliation may close a historical dispute only
            # with evidence for that exact purchase. Never reuse its ID for a retry.
            for prev in rec.get("attempts") or ():
                if (a.kind == "video" and (_disputed_attempt(prev) or _pending_reads(batch_pre, a, prev))
                        and prev.get("attempt_no")
                        and prev.get("provider_task_id") and prev.get("local_task_id")):
                    poll_targets.append({
                        "historical": True, "action_id": a.id, "action_key": a.action_key,
                        "task_id": prev["provider_task_id"], "local_task_id": prev["local_task_id"],
                        "provider_task_id": prev["provider_task_id"], "attempt_no": prev["attempt_no"],
                        "expected_count": len((rec.get("payload") or {}).get("shot_ids") or ()) or 1,
                    })
            if (a.state in ("unknown", "submitting", "submitted") or _pending_reads(batch_pre, a, rec)) and not _is_proven_pre_submit(a):
                rec = dict(a.receipt or {})
                prov_tid = rec.get("provider_task_id") or (a.task_id if a.task_id and a.task_id.startswith("mock-vid:") else None)
                if a.kind == "video" and not prov_tid:
                    # R8 P1-04: Recover exact provider_task_id from durable sidecar receipt if DB commit rolled back!
                    prov_tid = _load_durable_provider_receipt(b_folder_pre, batch_id, a)
                if a.kind == "video" and prov_tid:
                    payload = rec.get("payload") or {}
                    poll_targets.append({
                        "action_id": a.id,
                        "action_key": a.action_key,
                        "task_id": a.task_id,
                        "local_task_id": rec.get("local_task_id") or a.task_id,
                        "provider_task_id": prov_tid,
                        "attempt_no": int(rec.get("attempt_no") or 1),
                        "expected_count": len(payload.get("shot_ids") or ()) or 1,
                    })

        if retired and not poll_targets:
            await db.commit()
            _clean_retired(b_folder_pre, retired)
        if poll_targets:
            try:
                readers = _register_readers(readers, poll_targets, reader_id, time.time(), b_folder_pre, journals)
                batch_pre.outcome = {**(batch_pre.outcome or {}), "billing_readers": readers}
                await _reserve_recheck(db, workspace, owner_pre, batch_pre, acts_pre)
            except BaseException:
                journals.close()
                for pt in poll_targets:
                    if "journal" in pt:
                        _remove_journal(Path(pt["journal"].name))
                raise
            await db.commit()
            _clean_retired(b_folder_pre, retired)
            for pt in poll_targets:
                for path in pt.get("retired", ()):
                    _remove_journal(path)

    # R7 P2-01: Step B — Execute slow external provider.poll() with ZERO DB locks and ZERO reservation_lock!
    poll_results: dict[str, dict[str, Any]] = {}
    archived_results: dict[str, list[dict[str, Any]]] = {}
    joining_poll = False
    for pt in poll_targets:
        poll_key = (asyncio.get_running_loop(), ws, batch_id, pt["action_id"], pt["attempt_no"],
                    pt["local_task_id"], pt["provider_task_id"])
        if poll_key in _polling and "replay" not in pt:
            joining_poll = True
            continue
        res_entry: dict[str, Any] = {
            "local_task_id": pt["local_task_id"],
            "attempt_no": pt["attempt_no"],
            "provider_task_id": pt["provider_task_id"],
            "task_id": pt["task_id"],
        }
        hook_res = _fault_hook(
            "reconcile_task", batch_id, pt["action_key"],
            {"task_id": pt["task_id"], "provider_task_id": pt["provider_task_id"]},
        ) if _fault_hook else None
        if "replay" in pt:
            res_entry["polled"] = {"code": 0, "data": [pt["replay"]]}
        elif hook_res is not None:
            res_entry["hook_resolution"] = hook_res
        else:
            try:
                provider = FakeSceneProvider(b_folder_pre / "provider")
                _polling.add(poll_key)
                try:
                    # Keep the reply in this task: no cancellable handoff from
                    # a wait_for child task before the receipt reaches disk.
                    async with asyncio.timeout(90):
                        polled = await provider.poll(pt["provider_task_id"], pt["expected_count"])
                finally:
                    _polling.discard(poll_key)
                res_entry["polled"] = polled
            except Exception as exc:
                res_entry["poll_error"] = (type(exc).__name__, str(exc) or type(exc).__name__)
            else:
                # No await between receiving the reply and journaling the facts.
                # A crash before DB staging must not turn charged into unbilled.
                proof = _poll_proof(pt, polled)
                if proof:
                    stream = pt["journal"]
                    _write_poll_journal(stream, proof)
                await _stage_poll_proof(sf, batch_id, reader_id, pt, polled)
                if proof:
                    stream.close()
                    _remove_journal(Path(stream.name))
        if pt.get("historical"):
            archived_results.setdefault(pt["action_id"], []).append(res_entry)
        else:
            poll_results[pt["action_id"]] = res_entry

    journals.close()

    def cleanup_readers():
        for target in poll_targets:
            if "journal" in target:
                _remove_journal(Path(target["journal"].name))

    # R7 P1-02 & P2-02: Step C — Phase-1 writeback tx (lock order: Workspace -> Project -> Batch -> Action).
    # Only applies poll evidence if (attempt_no, provider_task_id) still matches; immediately syncs child orders!
    phase1_token: int | None = None
    async with usage.reservation_lock, sf() as db:
        await _lock_workspace(db, ws)
        owner, exp, by_label = await _load_experiment_bundle(db, pid, exp_id, lock_project=True)
        ws = owner.workspace_id
        batch = (
            await db.execute(
                select(ExperimentBatch)
                .filter_by(id=batch_id, workspace_id=owner.workspace_id, project_id=owner.id, experiment_id=exp.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if not batch:
            raise LookupError("批次不存在")
        live = _is_lease_alive(batch.id, batch.outcome)
        if poll_targets:
            owned = [r for r in batch.outcome.get("billing_readers", ()) if r["reader"] == reader_id]
            if len(owned) != len(poll_targets):
                raise store.Conflict("核对已由其他进程接管，请刷新后再试")
            batch.outcome = {**batch.outcome, "billing_readers": [
                r for r in batch.outcome.get("billing_readers", ()) if r["reader"] != reader_id
            ]}
        if live and not poll_results and not archived_results:
            raise store.Conflict("批次仍有活跃执行者正在运行，请稍后再续办")
        if batch.status == "completed" and not poll_results and not archived_results:
            if poll_targets:
                await db.commit()
                cleanup_readers()
            acts = list((await db.execute(select(ExperimentBatchAction).filter_by(batch_id=batch.id))).scalars().all())
            return await _present_batch(db, batch, acts)
        if not live and batch.status not in ("partial_failed", "failed", "unverified", "cancelled", "completed"):
            raise store.Conflict(f"当前状态 ({batch.status}) 不支持续办")
        acts = list(
            (
                await db.execute(
                    select(ExperimentBatchAction)
                    .filter_by(batch_id=batch.id)
                    .order_by(ExperimentBatchAction.seq)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars().all()
        )
        assets_pre = {a.id: a for a in await store._assets(db, owner.id)}
        v_out_resume = dict((batch.outcome or {}).get("variants") or {})
        for a in acts:
            # A late reader can contribute evidence only for the exact same
            # purchase. It must not drive the new worker or reset its lease.
            pr = poll_results.get(a.id)
            rec = dict(a.receipt or {})
            for historical in archived_results.get(a.id, ()):
                rec = _remember_archived_poll(rec, historical)
            if archived_results.get(a.id) and rec != a.receipt:
                a.receipt = rec
                child = await db.get(SceneOrder, a.order_id) if a.order_id else None
                if child is not None:
                    await _sync_child_order(db, a, status=child.status)
            if pr:
                task = rec.get("provider_task_id")
                if not task:
                    task = a.task_id if (a.task_id or "").startswith("mock-vid:") else _load_durable_provider_receipt(
                        b_folder_pre, batch.id, a
                    )
                if (pr["attempt_no"] != int(rec.get("attempt_no") or 1)
                        or pr["local_task_id"] != (rec.get("local_task_id") or a.task_id)
                        or pr["provider_task_id"] != task):
                    updated = _remember_archived_poll(rec, pr)
                    if updated is not rec:
                        a.receipt = updated
                        if a.order_id:
                            child = await db.get(SceneOrder, a.order_id)
                            if child is not None:
                                await _sync_child_order(db, a, status=child.status)
                    # Even a valid refund of an old attempt cannot drive this one.
                    continue
                if a.state == "done":
                    # This is a delayed reader, not a new submission. Preserve the
                    # proven delivery if the local artifact still verifies.
                    prior_delivery = _late_free_delivery(rec, pr)
                    if prior_delivery is not None and _verify_hydrated_media(rec["media"], assets_pre):
                        a.receipt = prior_delivery
                        await _sync_child_order(db, a, status="completed")
                        continue
                if _weak_late_poll(rec, pr):
                    continue
            if live and (not pr or a.state not in ("done", "unknown")):
                continue
            if a.state in ("unknown", "submitting", "submitted") or (a.state == "done" and pr):
                if a.kind == "video" and not rec.get("provider_task_id"):
                    recovered_tid = _load_durable_provider_receipt(b_folder_pre, batch.id, a)
                    if recovered_tid:
                        rec["provider_task_id"] = recovered_tid
                        if not rec.get("local_task_id") and a.task_id and not str(a.task_id).startswith("mock-"):
                            rec["local_task_id"] = a.task_id
                        a.task_id = recovered_tid
                        a.receipt = rec
                if _is_proven_pre_submit(a):
                    a.state = "released"
                    a.settled_cny = Decimal("0")
                    a.unverified_cny = Decimal("0")
                    a.released_cny = a.limit_cny
                    await _sync_child_order(db, a, status="cancelled", error="提交前中断（未发出），已释放额度")
                    continue
                if await _try_recover_post_from_revision(db, batch, a, by_label, assets_pre, v_out_resume):
                    continue
                resolution = None
                cur_attempt = int(rec.get("attempt_no") or 1)
                cur_prov = rec.get("provider_task_id") or (a.task_id if a.task_id and a.task_id.startswith("mock-vid:") else None)
                if pr is not None and pr["attempt_no"] == cur_attempt and pr["provider_task_id"] == cur_prov:
                    if "hook_resolution" in pr:
                        resolution = pr["hook_resolution"]
                    elif "poll_error" in pr:
                        err_type, err_msg = pr["poll_error"]
                        rec["provider_poll_failed"] = True
                        rec["provider_poll_error_type"] = err_type
                        rec["provider_poll_error"] = err_msg
                        a.receipt = rec
                    elif "polled" in pr and cur_prov:
                        resolution, new_rec = _reconcile_provider_poll_response(pr["polled"], cur_prov, rec, assets_pre)
                        a.receipt = new_rec
                if resolution in ("verified_done", "verified_unbilled", "verified_refunded"):
                    al = to_cents(a.limit_cny)
                    a.state = "done"
                    if resolution in ("verified_unbilled", "verified_refunded"):
                        a.settled_cny = Decimal("0")
                        a.unverified_cny = Decimal("0")
                        a.released_cny = cents_decimal(al)
                    else:
                        a.settled_cny = cents_decimal(al)
                        a.unverified_cny = Decimal("0")
                        a.released_cny = Decimal("0")
                    await _sync_child_order(db, a, status="completed")
                elif resolution == "not_submitted" and not live:
                    # R8 P1-01: Archive EVERY attempt-scoped field and construct a BRAND-NEW allow-listed
                    # receipt for attempt_no + 1 so zero-cost/refund/conflict/media proof from attempt 1
                    # can NEVER bleed into attempt 2!
                    old_rec = dict(a.receipt or {})
                    attempts = list(old_rec.get("attempts") or [])
                    prev_no = int(old_rec.get("attempt_no") or 1)
                    attempts.append({
                        "attempt_no": prev_no,
                        "local_task_id": old_rec.get("local_task_id") or a.task_id,
                        "provider_task_id": old_rec.get("provider_task_id"),
                        "provider_poll_status": old_rec.get("provider_poll_status"),
                        "provider_confirmed_failed": old_rec.get("provider_confirmed_failed"),
                        "billing_proof": old_rec.get("billing_proof"),
                        "billing_resolution": old_rec.get("billing_resolution"),
                        "billing_confirmed_charged": old_rec.get("billing_confirmed_charged"),
                        "billing_ever_charged": old_rec.get("billing_ever_charged"),
                        "billing_reversed": old_rec.get("billing_reversed"),
                        "billing_conflict": old_rec.get("billing_conflict"),
                        "billing_charge_id": old_rec.get("billing_charge_id"),
                        "late_receipts": old_rec.get("late_receipts", []),
                        "provider_media_invalid": old_rec.get("provider_media_invalid"),
                        "media": old_rec.get("media"),
                        "error": old_rec.get("error"),
                        "closed_reason": "not_submitted",
                        "closed_at": datetime.now(timezone.utc).isoformat(),
                    })
                    new_rec: dict[str, Any] = {
                        "attempts": attempts,
                        "attempt_no": prev_no + 1,
                        "phase": "pre_submit",
                    }
                    if _historical_dispute(new_rec):
                        new_rec["history_billing_conflict"] = True
                    for keep_key in ("payload", "action_key", "local_key"):
                        if keep_key in old_rec:
                            new_rec[keep_key] = old_rec[keep_key]
                    a.task_id = None
                    a.receipt = new_rec
                    # R7 P2-02: Mark released & sync child order NOW so quota refusal in Phase 2 never leaves stale unverified child!
                    a.state = "released"
                    a.settled_cny = Decimal("0")
                    a.unverified_cny = Decimal("0")
                    a.released_cny = a.limit_cny
                    await _sync_child_order(db, a, status="cancelled", error="供应商证实未受理，已释放额度（历史任务保留于尝试记录）")
                else:
                    a.state = "unknown"
                    a.settled_cny = None
                    a.unverified_cny = cents_decimal(_net_hold(a))
                    a.released_cny = a.limit_cny - a.unverified_cny
                    await _sync_child_order(db, a, status="unverified", error=(a.receipt or {}).get("error"))
        if poll_results or archived_results:
            # Reconciliation may update evidence without starting a new lease.
            # Publish an ordered snapshot even if only child rows changed.
            batch.outcome = {**(batch.outcome or {}),
                             "sequence": (batch.outcome or {}).get("sequence", 0) + 1}
        if live:
            await _reconcile_batch_financials(db, batch, acts, terminal=False)
            await db.commit()
            cleanup_readers()
            raise store.Conflict("已核对原任务回执，批次由其他执行者续办中")
        await _reconcile_batch_financials(db, batch, acts, terminal=True)
        batch.outcome = {**(batch.outcome or {}), "variants": v_out_resume}
        if _needs_reconciliation(acts):
            batch.status = "unverified"
        elif all(a.state == "done" for a in acts):
            batch.status = "completed"
        elif batch.status == "unverified":
            batch.status = "partial_failed" if any(a.state == "done" for a in acts) else "failed"
        phase1_token = int(((batch.outcome or {}).get("lease") or {}).get("token") or 0)
        phase1_cancel = bool((batch.outcome or {}).get("cancel_requested"))
        await db.commit()
        cleanup_readers()
        if phase1_token != phase0_token or (not phase0_cancel and phase1_cancel):
            raise store.Conflict("批次在核对期间已被其他进程取消或接管，请刷新后再续办")

        # R7 P1-02: Step D — Phase-2 fresh lock & re-evaluation!
        # NEVER reuse stale Phase-1 pending IDs; verify lease token & cancel flag did not change between transactions!
        await _lock_workspace(db, ws)
        owner, exp, by_label = await _load_experiment_bundle(db, pid, exp_id, lock_project=True)
        batch = (
            await db.execute(
                select(ExperimentBatch)
                .filter_by(id=batch_id, workspace_id=owner.workspace_id, project_id=owner.id, experiment_id=exp.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        cur_token = int(((batch.outcome or {}).get("lease") or {}).get("token") or 0)
        cur_cancel = bool((batch.outcome or {}).get("cancel_requested"))
        if _is_lease_alive(batch.id, batch.outcome) or cur_token != phase1_token or (not phase1_cancel and cur_cancel):
            raise store.Conflict("批次在核对后已被其他进程更新或接管，请刷新后再续办")
        acts = list(
            (
                await db.execute(
                    select(ExperimentBatchAction)
                    .filter_by(batch_id=batch.id)
                    .order_by(ExperimentBatchAction.seq)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars().all()
        )
        blocked_variants = {
            lbl
            for a in acts
            if a.state in ("unknown", "submitting", "submitted")
            for lbl in (a.consumers or [])
        }
        pending_actions = [
            a
            for a in acts
            if a.state in ("failed", "released", "cancelled")
            and not (a.consumers and all(lbl in blocked_variants for lbl in a.consumers))
        ]
        # A background reconciliation pass may join a poll in this loop.
        # The worker can only dispatch ready actions reserved below. A late
        # receipt never authorizes spending on released downstream actions.
        if not pending_actions and not (joining_poll and not execute_inline):
            return await _present_batch(db, batch, acts)

        await _check_project_dispatch(
            db, owner, resume_id=batch.id,
            keys=_purchase_keys(batch.quote_snapshot["variants"], {a.action_key for a in pending_actions}),
        )

        duplicates = await _completed_purchases(
            db, owner, exp.id, batch.quote_snapshot["variants"], {a.action_key for a in pending_actions},
            exclude_batch=batch.id,
        )
        if duplicates:
            raise store.Conflict(_duplicate_reason(duplicates))

        # R6 P1-05: Refuse multi-charge legacy batches where any non-released action lacks billing_charge_id!
        all_charges_check = list(
            (
                await db.execute(
                    select(UsageCharge)
                    .filter_by(workspace_id=batch.workspace_id, kind="experiment_batch", ref_id=batch.id)
                    .order_by(UsageCharge.created_at.asc(), UsageCharge.id.asc())
                )
            ).scalars().all()
        )
        pending_ids_pre = {a.id for a in pending_actions}
        if batch.outcome.get("unattributed_actions"):
            raise store.Conflict("历史购买缺少账期归属（billing_charge_id），请先核对原账，禁止新增消费")
        if len(all_charges_check) > 1:
            unattributed_keys = [
                a.action_key
                for a in acts
                if a.id not in pending_ids_pre
                and a.state in ("ready", "submitting", "submitted", "done", "unknown")
                and (a.receipt or {}).get("billing_charge_id") is None
            ]
            if unattributed_keys:
                raise store.Conflict(
                    "历史跨期批次存在缺少账期归属（billing_charge_id）的动作，无法可靠核定各月额度，已阻断新增消费："
                    + ", ".join(unattributed_keys)
                )

        # Pre-resume validation (P1-03 & P1-06): re-verify rule/rate card, ALL reused media/files, first frames, and price increases!
        live_rates = budget.rates()
        _validate_rate_card(live_rates)
        orig_quote = batch.quote_snapshot or {}
        if orig_quote.get("rule_version") != RULE_VERSION or orig_quote.get("rate_version") != RATE_VERSION:
            raise store.Conflict("报价规则或费率版本已变化，请重新报价并确认后再续办")

        assets = {a.id: a for a in await store._assets(db, owner.id)}
        # P1-03: Check EVERY reused video, frame, and dry_voice for ALL pending consumers BEFORE changing state or submitting!
        pending_consumers = {lbl for a in pending_actions for lbl in (a.consumers or [])}
        for a in acts:
            if a.state == "done" and pending_consumers.intersection(a.consumers or []):
                rec = a.receipt or {}
                media = rec.get("dry_voice") if a.kind == "voice" else rec.get("media")
                if media and not _verify_hydrated_media(media, assets):
                    kind_name = "干声" if a.kind == "voice" else "媒体"
                    raise store.Conflict(f"已结算{kind_name}素材校验失败，请恢复原文件后续办")
        for lbl in sorted(pending_consumers):
            reused = ((orig_quote.get("variants") or {}).get(lbl) or {}).get("reused_items") or []
            for item in reused:
                kind = item.get("kind")
                if kind in ("video", "whole_scene_video", "frame", "dry_voice"):
                    aid_ref = item.get("asset_id")
                    sha_ref = item.get("sha256")
                    if aid_ref and sha_ref and not _verify_hydrated_media({"asset_id": aid_ref, "sha256": sha_ref}, assets):
                        raise store.Conflict(
                            f"变体 {lbl} 复用的 {kind} 素材（{aid_ref}）已缺失或被篡改，已暂停续办，请恢复文件或重新报价"
                        )
        # Check live frame/source availability for every remaining action & detect any rate increase.
        live_trans = (orig_quote.get("transition") or "cut")
        # Validate materials via fresh read-only quote (exclude_batch=batch.id so we inspect pure input/rate validity).
        fresh_q = await build_batch_quote(db, owner, exp, by_label, transition_override=live_trans, exclude_batch=batch.id)
        # A pending post:<label> has no product dependency in its action key.
        # Check the frozen dependency set even if its video is already paid.
        for lbl in pending_consumers:
            target = orig_quote["variants"][lbl]
            fresh = fresh_q["variants"][lbl]
            if (target.get("branch_id"), target.get("branch_revision")) != (
                fresh["branch_id"], fresh["branch_revision"]
            ):
                raise store.Conflict(f"变体 {lbl} 已不在原报价修订，禁止沿用旧批次合成，请重新报价")
            original = target.get("subject_versions", {})
            if original != fresh_q["variants"][lbl]["subject_versions"]:
                raise store.Conflict(f"变体 {lbl} 商品版本已变化或缺少原始证据，请恢复原版本或重新报价确认")
        fresh_by_key = {a["action_key"]: a for a in fresh_q["actions"]}
        for a in pending_actions:
            if a.action_key not in fresh_by_key:
                raise store.Conflict(
                    f"续办计划发生变化（原动作 {a.action_key} 已不在最新报价中），请重新确认报价后再执行"
                )
            new_lim = fresh_by_key[a.action_key]["limit_cents"]
            old_lim = to_cents(a.limit_cny)
            if new_lim > old_lim:
                raise store.Conflict(
                    f"动作 {a.action_key} 费用上限已上涨（原 ¥{cents_yuan(old_lim):.2f} → 现 ¥{cents_yuan(new_lim):.2f}），请重新确认报价"
                )
            # Also verify any referenced frame in the remaining video's variant doc is still intact on disk.
            if a.kind == "video":
                payload = (a.receipt or {}).get("payload") or {}
                sid = payload.get("shot_id")
                if sid:
                    v_var = by_label[a.owner_label]
                    vb = await store._branch(db, owner.id, v_var.branch_id)
                    vr = await store._revision(db, vb, v_var.branch_revision)
                    sh = (vr.snapshot.get("shots") or {}).get(sid) or {}
                    fid = (sh.get("source") or {}).get("frame")
                    if fid:
                        fmedia = (sh.get("frames") or {}).get(fid)
                        if not fmedia or not _verify_hydrated_media(fmedia, assets):
                            raise store.Conflict(f"镜 {sh.get('clip_no', sid)} 首帧素材已缺失或损坏，无法续办")

        # Phase 1 has already reconciled every existing purchase in its own
        # period. Released work is newly reserved in full. In particular an
        # older disputed attempt can never subsidize a retry in any month.
        ws_delta_cents = proj_delta_cents = sum(to_cents(a.limit_cny) for a in pending_actions)
        if ws_delta_cents:
            await usage.require_projected_risk(db, ws)

        balances = await budget.funds(db, owner, exclude_batch=None)
        if balances["disabled"]:
            raise usage.QuotaExceeded("当前工作区已停用")
        if balances["workspace_remaining_cny"] is not None and ws_delta_cents > budget.spendable_cents(balances["workspace_remaining_cny"]):
            raise usage.QuotaExceeded(
                f"工作区月额度不足：本次续办需补冻结 ¥{cents_yuan(ws_delta_cents):.2f}，当前仅剩 ¥{balances['workspace_remaining_cny']:.2f}"
            )
        if balances["project_remaining_cny"] is not None and proj_delta_cents > budget.spendable_cents(balances["project_remaining_cny"]):
            raise usage.QuotaExceeded(
                f"项目可用预算不足：本次续办需补冻结 ¥{cents_yuan(proj_delta_cents):.2f}，当前仅剩 ¥{balances['project_remaining_cny']:.2f}"
            )

        queue = get_generation_queue()
        try:
            ticket = queue.claim(pid, owner.workspace_id, "实验批量续办")
        except QueueBusy:
            raise store.Conflict("项目正在执行任务") from None

        try:
            new_lease = _new_lease((batch.outcome or {}).get("lease"))
            lease_token = new_lease["token"]
            for a in pending_actions:
                a_rec = dict(a.receipt or {})
                a_rec.pop("billing_charge_id", None)
                a_rec["pending_current_period"] = True
                a.receipt = a_rec
                a.state = "ready"
                a.released_cny = Decimal("0")
                a.settled_cny = None
                await _sync_child_order(db, a, status="queued")
            batch.outcome = {**(batch.outcome or {}), "cancel_requested": False, "lease": new_lease}
            batch.status = "queued"
            await _reconcile_batch_financials(db, batch, acts, terminal=False)
            await db.commit()
        except BaseException:
            await db.rollback()
            queue.drop(ticket)
            raise

    if execute_inline:
        await _run_batch(batch_id, ws, ticket, lease_token)
    else:
        _batch_workers[batch_id] = asyncio.create_task(_run_batch(batch_id, ws, ticket, lease_token))
    async with connection.get_session_factory()() as db:
        b = await db.get(ExperimentBatch, batch_id)
        acts = list((await db.execute(select(ExperimentBatchAction).filter_by(batch_id=batch_id))).scalars().all())
        return await _present_batch(db, b, acts)
