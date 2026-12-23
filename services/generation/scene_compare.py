"""Read-only scene/final-cut A/B comparisons and append-only human decisions.

Strictly isolated from 4b blind selection_events denominators and 4d auto-approval.
Reading never writes to the database, triggers generation, or charges quota.
Every side traces actual video provenance separately from live draft edits and quotes.
"""

from __future__ import annotations

import asyncio
import json
import math
import subprocess
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from db import connection
from db.models import SceneBranch, SceneComparison, SceneOrder
from layers.L3_visual.scene_contract import fingerprint
from services.accounts import context
from services.generation import (
    scene_budget as budget,
    scene_graph as sg,
    scene_store as store,
    scene_studio as studio,
    subjects,
)
from services.generation.web_notifier import resolve_safe_asset_path

CHECKLIST_ITEMS: tuple[dict[str, str], ...] = (
    {"key": "product_accuracy", "label": "商品准确性", "desc": "款式、颜色、细节与选定商品版本一致"},
    {"key": "subject_consistency", "label": "主体一致性", "desc": "同一主体在各镜头间无变形、换物或错配"},
    {"key": "action_order", "label": "动作顺序", "desc": "镜头内与跨镜头动作按脚本顺序发生"},
    {"key": "shot_coverage", "label": "镜头覆盖", "desc": "计划的每个镜头均完整出现，无漏镜或错镜"},
    {"key": "continuity", "label": "连贯性", "desc": "场景衔接、光线、方向和尾帧过渡自然"},
    {"key": "av_sync", "label": "音画同步", "desc": "旁白、字幕与画面节奏对齐，无截断或漂移"},
    {"key": "publishability", "label": "可发布性", "desc": "画质清晰、无伪影、符合发布要求"},
)
CHECKLIST_KEYS = frozenset(item["key"] for item in CHECKLIST_ITEMS)

ChecklistState = Literal["pass", "issue", "na"]
Choice = Literal["left", "right", "neither"]
Scope = Literal["scene", "final"]


class Decision(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    request_id: str = Field(min_length=1, max_length=80, pattern=r"^\S+$")
    presentation_id: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    comparison_hash: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    scope: Scope
    scene_id: str | None = Field(default=None, max_length=64)
    left_branch_id: str = Field(min_length=1, max_length=16)
    left_revision: int = Field(ge=1)
    right_branch_id: str = Field(min_length=1, max_length=16)
    right_revision: int = Field(ge=1)
    choice: Choice
    checklist: dict[str, ChecklistState]
    note: str = Field(default="", max_length=2000)
    expected_left_head: int | None = Field(default=None, ge=1)
    expected_right_head: int | None = Field(default=None, ge=1)
    left_asset_ids: list[str] | None = None
    right_asset_ids: list[str] | None = None

    @model_validator(mode="after")
    def check_fields(self):
        if (self.scope == "scene") != bool(self.scene_id):
            raise ValueError("场景对比必须指定场景 ID，成片对比不得指定场景 ID")
        if set(self.checklist.keys()) != CHECKLIST_KEYS:
            raise ValueError("人工核对项不完整或包含未知项")
        if (self.choice == "neither" or "issue" in self.checklist.values()) and not self.note.strip():
            raise ValueError("选择均不采用或标记异常项时，请填写异常说明")
        return self


def _money(value: float | Decimal | None) -> float | None:
    if value is None:
        return None
    return float(Decimal(str(value)).quantize(Decimal("0.01")))


def _probe_duration(path: Path) -> float | None:
    """Measure actual video duration without rejecting mismatched clips."""
    try:
        raw = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=duration:format=duration",
                "-of",
                "json",
                str(path),
            ],
            timeout=15,
        )
        info = json.loads(raw)
        val = None
        if info.get("streams") and info["streams"][0].get("duration") not in (None, "N/A"):
            val = float(info["streams"][0]["duration"])
        elif info.get("format", {}).get("duration") not in (None, "N/A"):
            val = float(info["format"]["duration"])
        if val is not None and math.isfinite(val) and val > 0:
            return round(val, 3)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def _asset_measured(media: dict | None, order_map: dict[str, tuple[SceneOrder, dict]], assets: dict) -> float | None:
    if not media:
        return None
    if media.get("measured") is not None:
        return round(float(media["measured"]), 3)
    aid = media.get("asset_id")
    if aid and aid in order_map:
        _, action = order_map[aid]
        measured = (action.get("media") or {}).get("measured")
        if measured is not None:
            return round(float(measured), 3)
    if aid and aid in assets:
        try:
            path = resolve_safe_asset_path(assets[aid].rel_path)
            return _probe_duration(path)
        except (OSError, ValueError):
            return None
    return None


def _index_orders(rows: list[SceneOrder]) -> tuple[dict[str, tuple[SceneOrder, dict]], dict[str, SceneOrder]]:
    by_asset: dict[str, tuple[SceneOrder, dict]] = {}
    by_id: dict[str, SceneOrder] = {}
    for row in rows:
        by_id[row.id] = row
        for action in row.actions or []:
            media = action.get("media") or ((action.get("receipt") or {}).get("media")) or {}
            aid = media.get("asset_id")
            if aid and aid not in by_asset:
                by_asset[aid] = (row, action)
        outcome = row.outcome or {}
        for key in ("final", "media"):
            media = outcome.get(key) or {}
            aid = media.get("asset_id")
            if aid and aid not in by_asset:
                by_asset[aid] = (row, {"kind": (row.quote or {}).get("mode", key), "media": media})
    return by_asset, by_id


def _cost_summary(
    matched_orders: list[SceneOrder],
    branch_orders: list[SceneOrder],
    unreceipted_assets: list[dict],
    reused_origin_orders: list[SceneOrder],
) -> dict:
    """Summarize cost strictly distinguishing simulated, estimated, measured, and unverified.

    Never collapses unverified cost or unreceipted reused assets into 0 / verified.
    """
    unverified_items: list[dict] = []
    settled_total = Decimal("0")
    released_total = Decimal("0")
    unverified_order_total = Decimal("0")
    additional_risk = Decimal("0")
    max_total = Decimal("0")
    has_any_order = bool(matched_orders)
    any_offline = False
    any_real_measured = False
    matched_unverified_order = False

    seen_ids: set[str] = set()
    for row in matched_orders:
        if row.id in seen_ids:
            continue
        seen_ids.add(row.id)
        q = row.quote or {}
        if q.get("offline"):
            any_offline = True
        max_total += Decimal(str(q.get("confirmed_cny", q.get("total_cny", 0))))
        outcome = row.outcome or {}
        settled_total += Decimal(str(outcome.get("settled_cny", 0) or 0))
        released_total += Decimal(str(outcome.get("released_cny", 0) or 0))
        unverified_order_total += Decimal(str(outcome.get("unverified_cny", 0) or 0))
        risk = Decimal(str(outcome.get("additional_risk_cny") or 0))
        additional_risk += risk
        if risk:
            matched_unverified_order = True
            unverified_items.append({"order_id": row.id, "asset_id": None, "kind": q.get("mode"),
                                     "state": "unverified", "limit_cny": _money(risk),
                                     "reason": "历史尝试存在额外计费风险，待核实"})
        if not q.get("offline") and outcome.get("billing_status") == "settled":
            any_real_measured = True
        if row.status == "unverified" or outcome.get("billing_status") == "unverified":
            matched_unverified_order = True
            for act in row.actions or []:
                if act.get("state") in ("unknown", "submitting", "submitted") or act.get("overrun"):
                    unverified_items.append(
                        {
                            "order_id": row.id,
                            "asset_id": None,
                            "kind": act.get("kind"),
                            "state": act.get("state"),
                            "limit_cny": _money(act.get("limit_cny")),
                            "reason": "回执超报价" if act.get("overrun") else "供应商用量待核实",
                        }
                    )
            if not any(u["order_id"] == row.id for u in unverified_items):
                unverified_items.append(
                    {
                        "order_id": row.id,
                        "asset_id": None,
                        "kind": q.get("mode"),
                        "state": row.status,
                        "limit_cny": _money(q.get("total_cny")),
                        "reason": outcome.get("error") or "订单费用待核实",
                    }
                )

    has_unknown_legacy = bool(unreceipted_assets)
    for item in unreceipted_assets:
        unverified_items.append(
            {
                "order_id": None,
                "asset_id": item.get("asset_id"),
                "kind": "legacy",
                "state": "unknown",
                "limit_cny": None,
                "reason": item.get("reason") or "复用或历史素材无订单回执，历史费用未知",
            }
        )

    # Branch-wide totals kept separate from this side's asset provenance
    branch_settled = Decimal("0")
    branch_unverified = Decimal("0")
    branch_risk = Decimal("0")
    branch_reserved = Decimal("0")
    branch_any_unverified = False
    for row in branch_orders:
        q = row.quote or {}
        outcome = row.outcome or {}
        branch_risk += Decimal(str(outcome.get("additional_risk_cny") or 0))
        if row.status in budget.ACTIVE:
            branch_reserved += Decimal(str(q.get("total_cny", 0)))
        else:
            branch_settled += Decimal(str(outcome.get("settled_cny", 0) or 0))
            branch_unverified += Decimal(str(outcome.get("unverified_cny", 0) or 0))
        if row.status == "unverified" or outcome.get("billing_status") == "unverified":
            branch_any_unverified = True
            for act in row.actions or []:
                if act.get("state") in ("unknown", "submitting", "submitted") or act.get("overrun"):
                    entry = {
                        "order_id": row.id,
                        "asset_id": None,
                        "kind": act.get("kind"),
                        "state": act.get("state"),
                        "limit_cny": _money(act.get("limit_cny")),
                        "reason": "分支历史订单：回执超报价" if act.get("overrun") else "分支历史订单：用量待核实",
                    }
                    if entry not in unverified_items:
                        unverified_items.append(entry)

    reused_origin_cny = Decimal("0")
    reused_seen: set[str] = set()
    for row in reused_origin_orders:
        if row.id in seen_ids or row.id in reused_seen:
            continue
        reused_seen.add(row.id)
        reused_origin_cny += Decimal(str((row.outcome or {}).get("settled_cny", 0) or 0))

    total_cost_verified = not has_unknown_legacy and not matched_unverified_order and unverified_order_total == 0
    known_paid = _money(settled_total) if has_any_order else None

    if not total_cost_verified:
        cost_basis = "unverified"
        billing_status = "unverified"
        paid_cny = None
        measured_coverage = None
        simulated_coverage = None
        settled_display = known_paid
        unverified_display = None if has_unknown_legacy else _money(unverified_order_total)
    elif has_any_order:
        if any_offline:
            cost_basis = "simulated"
            billing_status = "simulated"
            measured_coverage = 0.0
            simulated_coverage = 1.0
        else:
            cost_basis = "measured"
            billing_status = "settled"
            measured_coverage = 1.0
            simulated_coverage = 0.0
        paid_cny = known_paid
        settled_display = known_paid
        unverified_display = 0.0
    else:
        cost_basis = "estimated"
        billing_status = "none"
        paid_cny = None
        measured_coverage = None
        simulated_coverage = None
        settled_display = None
        unverified_display = 0.0

    return {
        "cost_basis": cost_basis,
        "billing_status": billing_status,
        "total_cost_verified": total_cost_verified,
        "has_unknown_legacy_cost": has_unknown_legacy,
        "paid_cny": paid_cny,
        "known_paid_cny": known_paid,
        "maximum_cny": _money(max_total) if has_any_order else None,
        "settled_cny": settled_display,
        "released_cny": _money(released_total) if has_any_order else None,
        "unverified_cny": unverified_display,
        "additional_risk_cny": _money(additional_risk),
        "branch_additional_risk_cny": _money(branch_risk),
        "measured_coverage": measured_coverage,
        "simulated_coverage": simulated_coverage,
        "unverified_items": unverified_items,
        "branch_settled_cny": _money(branch_settled),
        "branch_unverified_cny": _money(branch_unverified) if branch_unverified > 0 or branch_any_unverified else 0.0,
        "branch_reserved_cny": _money(branch_reserved),
        "reused_origin_cost_cny": _money(reused_origin_cny) if reused_origin_orders else 0.0,
        "order_ids": [r.id for r in matched_orders],
    }


def _source_kind(source: dict | None) -> str:
    if not source:
        return "none"
    if "frame" in source:
        return "frame"
    if "shot" in source:
        return "chain"
    return "other"


def _source_identity(src_dict: dict | None, binding_dict: dict | None, doc_shot: dict | None = None) -> dict:
    """Content-based identity for creator-specified external first-frame or chain inputs.

    - Same picked image bytes under a different asset ID compare EQUAL.
    - Different picked image bytes compare DIFFERENT even when both are kind='frame'.
    - Chain source identifies the upstream shot ID, NOT internal render-generated tail hashes.
    """
    if not src_dict:
        return {"kind": "none"}
    if "frame" in src_dict:
        fid = src_dict["frame"]
        sha = None
        if binding_dict and isinstance(binding_dict.get("frame"), dict):
            sha = binding_dict["frame"].get("sha256")
        if not sha and doc_shot:
            sha = ((doc_shot.get("frames") or {}).get(fid) or {}).get("sha256")
        return {"kind": "frame", "sha256": sha}
    if "shot" in src_dict:
        return {"kind": "chain", "shot_id": src_dict["shot"]}
    return {"kind": "other"}


def _extract_input_snapshot(
    doc: dict,
    scope: Scope,
    scene_id: str | None,
    *,
    use_recorded_render_inputs: bool = False,
    traced_shots: dict[str, dict] | None = None,
) -> dict:
    """Build an immutable snapshot strictly from the supplied revision document.

    When use_recorded_render_inputs=True, prefer traced per-take order snapshots
    (via traced_shots) and whole_scene["inputs"] rather than mutable draft fields.
    Legacy untraced takes report unknown fields explicitly as None (never draft leakage).
    """
    if scope == "scene":
        try:
            s = sg.find_scene(doc, scene_id)
        except ValueError:
            return {
                "missing_scene": True,
                "shot_order": [],
                "shots": [],
                "subjects": dict(doc.get("subjects") or {}),
                "voice": doc.get("voice") or "",
                "audio": "off",
                "resolution": "720p",
                "input_hash": None,
                "raw_input_hash": None,
            }
        target_scenes = [s]
    else:
        target_scenes = sg.included(doc)

    shots = []
    shot_order = []
    recorded_subjects = dict(doc.get("subjects") or {})
    for s in target_scenes:
        whole = s.get("whole")
        for idx, k in enumerate(s["members"]):
            item = doc["shots"][k]
            shot_order.append(k)
            visual: str | None = item["visual"]
            narration: str | None = item["narration"]
            seconds = item["seconds"]
            refs: list[str] | None = list(item.get("refs") or [])
            src_dict = item.get("source") or {}
            subject_map = {p: recorded_subjects.get(p) for p in refs}
            shot_prov = None
            binding_val = sg.binding(doc, k) if not (whole and idx > 0) else {"whole_internal": True}

            if use_recorded_render_inputs and traced_shots and k in traced_shots:
                tr = traced_shots[k]
                if "visual" in tr:
                    visual = tr["visual"]
                if "narration" in tr:
                    narration = tr["narration"]
                if "seconds" in tr:
                    seconds = tr["seconds"]
                if "refs" in tr:
                    refs = list(tr["refs"]) if tr["refs"] is not None else None
                if "source" in tr and tr["source"] is not None:
                    src_dict = tr["source"]
                if tr.get("subject_versions") is not None:
                    subject_map = dict(tr["subject_versions"])
                    recorded_subjects.update(subject_map)
                if "binding" in tr and tr["binding"] is not None:
                    binding_val = tr["binding"]
                shot_prov = tr.get("provenance")
            elif use_recorded_render_inputs and whole and k in (whole.get("inputs") or {}):
                win_in = whole["inputs"][k]
                visual = win_in.get("visual", visual)
                if win_in.get("subjects"):
                    subject_map = dict(win_in["subjects"])
                    recorded_subjects.update(win_in["subjects"])
            elif use_recorded_render_inputs:
                take = sg._take(item)
                if take and take.get("subjects"):
                    subject_map = dict(take["subjects"])
                    recorded_subjects.update(take["subjects"])
                if take and take.get("source") is not None:
                    src_dict = take["source"]
                if take and take.get("used_source") is not None:
                    binding_val = take["used_source"]

            src_ident = _source_identity(src_dict, binding_val, item)
            shots.append(
                {
                    "scene_id": s["id"],
                    "scene_name": s["name"],
                    "shot_id": k,
                    "clip_no": item["clip_no"],
                    "visual": visual,
                    "narration": narration,
                    "seconds": seconds,
                    "refs": refs,
                    "source_kind": _source_kind(src_dict),
                    "source_identity": src_ident,
                    "source": src_dict,
                    "selected": item["selected"],
                    "subject_versions": subject_map,
                    "binding": binding_val,
                    **({"provenance": shot_prov} if shot_prov else {}),
                }
            )

    raw_payload = {
        "scope": scope,
        "scene_id": scene_id,
        "shot_order": shot_order,
        "shots": [
            {
                "shot_id": sh["shot_id"],
                "clip_no": sh["clip_no"],
                "visual": sh["visual"],
                "narration": sh["narration"],
                "seconds": sh["seconds"],
                "refs": sh["refs"],
                "source_kind": sh["source_kind"],
                "source_identity": sh["source_identity"],
            }
            for sh in shots
        ],
        "subjects": recorded_subjects,
        "voice": doc.get("voice") or "",
        "bgm": doc.get("bgm"),
        "audio": "off",
        "resolution": "720p",
    }
    raw_hash = fingerprint(raw_payload)
    return {
        "scope": scope,
        "scene_id": scene_id,
        "shot_order": shot_order,
        "shots": shots,
        "subjects": recorded_subjects,
        "voice": doc.get("voice") or "",
        "bgm": doc.get("bgm"),
        "audio": "off",
        "resolution": "720p",
        "raw_input_hash": raw_hash,
        "input_hash": raw_hash,
    }


def _fallback_per_shot_quote(owner_id, bid, scene_id, rev, report, balances, shared):
    if not scene_id or not budget.enabled():
        return None
    try:
        r = {**report, "shared": shared}
        q = budget.plan(
            owner_id, bid, scene_id, rev, budget.Options(revision=rev.revision, scope="refresh"), "per_shot", r, balances
        )
        return {
            "mode": "per_shot",
            "total_cny": q["total_cny"],
            "affordable": q["affordable"],
            "cost_basis": "simulated",
            "steps": q["steps"],
            "breakdown_cny": q["breakdown_cny"],
        }
    except ValueError as exc:
        return {"unavailable": str(exc)}


def _collect_asset_order(
    aid: str | None,
    sha: str | None,
    label: str,
    branch_id: str,
    by_asset: dict[str, tuple[SceneOrder, dict]],
    matched_orders: list[SceneOrder],
    reused_origin_orders: list[SceneOrder],
    reused_items: list[dict],
    unreceipted_assets: list[dict],
    component_asset_hashes: list[str],
    *,
    kind: str,
    extra: dict | None = None,
):
    if not aid:
        return
    if sha and sha not in component_asset_hashes:
        component_asset_hashes.append(sha)
    hit = by_asset.get(aid)
    if hit:
        o = hit[0]
        if o.branch_id == branch_id:
            if o not in matched_orders:
                matched_orders.append(o)
        else:
            if o not in reused_origin_orders:
                reused_origin_orders.append(o)
            reused_items.append({"kind": kind, "label": f"复用{label}（来自其他分支）", "asset_id": aid, "origin_branch_id": o.branch_id, **(extra or {})})
    else:
        unreceipted_assets.append({"asset_id": aid, "label": label, "reason": f"{label}无订单回执，历史费用未知"})
        reused_items.append({"kind": "legacy_" + kind, "label": f"复用{label}（既有素材，无回执）", "asset_id": aid, **(extra or {})})


async def _build_side(
    db,
    owner,
    branch,
    revision: int,
    scope: Scope,
    scene_id: str | None,
    all_orders: list[SceneOrder],
    by_asset: dict[str, tuple[SceneOrder, dict]],
    assets: dict,
    balances: dict | None,
    shared: dict,
    last_choice,
) -> dict:
    rev = await store._revision(db, branch, revision)
    report = await store._view(db, branch, rev)
    doc = rev.snapshot
    latest = subjects.latest_versions([{"id": p} for p in doc["subjects"]])
    branch_orders = [o for o in all_orders if o.branch_id == branch.id]
    unavailable_set = set(report["unavailable_assets"])

    planned_reasons: dict = {}
    errors: list = []
    models: list[str] = []
    reused_items: list[dict] = []
    unreceipted_assets: list[dict] = []
    segments: list[dict] = []
    matched_orders: list[SceneOrder] = []
    reused_origin_orders: list[SceneOrder] = []
    asset_ids: list[str] = []
    asset_hashes: list[str] = []
    component_asset_hashes: list[str] = []
    render_id: str | None = None
    mode: str = "unavailable"
    planned_seconds: float = 0.0
    measured_seconds: float | None = None
    boundaries_verified = False
    available = False
    unavailable_reason = ""
    transition: str | None = None
    is_in_final = False
    incremental_quote_cny: float | None = None
    incremental_quote_basis: str = "estimated"
    incremental_quote_note: str = ""
    fallback_quote: dict | None = None
    provenance: dict = {"source": "none", "traced": False, "legacy_untraced": False, "branch_id": branch.id, "revision": revision}
    rev_cache: dict[tuple[str, int], dict] = {(branch.id, revision): doc}

    async def load_origin_doc(bid: str, rev_num: int) -> dict | None:
        key = (bid, rev_num)
        if key not in rev_cache:
            ob = branch if bid == branch.id else await db.get(SceneBranch, bid)
            if not ob:
                return None
            orev = await store._revision(db, ob, rev_num)
            rev_cache[key] = orev.snapshot
        return rev_cache[key]

    traced_shots: dict[str, dict] = {}
    input_snapshot = _extract_input_snapshot(doc, scope, scene_id, use_recorded_render_inputs=True)
    draft_snapshot = _extract_input_snapshot(doc, scope, scene_id, use_recorded_render_inputs=False)

    if scope == "scene":
        try:
            s = sg.find_scene(doc, scene_id)
        except ValueError:
            s = None
        if not s:
            unavailable_reason = "该分支修订中不存在此场景（可能已拆分、合并或未创建）"
        else:
            planned_seconds = float(sum(doc["shots"][k]["seconds"] for k in s["members"]))
            res = report["results"][scene_id]
            render_id = res["id"]
            scene_node = "scene:" + s["id"]
            node_keys = [scene_node, *("shot:" + k for k in s["members"])]
            errors = [
                e for e in report["errors"] if e.get("scene_id") == scene_id or e.get("shot_id") in s["members"]
            ]
            planned_reasons = {k: report["planned"][k] for k in node_keys if k in report["planned"]}

            if s["whole"]:
                mode = "whole_scene"
                media = s["whole"]["assets"][0]
                models = [s["whole"].get("model") or "offline-kling3"]
                aid = media.get("asset_id")
                sha = media.get("sha256")
                if aid and aid not in unavailable_set:
                    asset_ids.append(aid)
                    asset_hashes.append(sha)
                dur = await asyncio.to_thread(_asset_measured, media, by_asset, assets)
                measured_seconds = dur
                boundaries_verified = False
                provenance = {
                    "source": "whole_scene",
                    "traced": True,
                    "legacy_untraced": False,
                    "branch_id": branch.id,
                    "revision": s["whole"].get("source_revision", revision),
                }
                _collect_asset_order(
                    aid,
                    sha,
                    "整场素材",
                    branch.id,
                    by_asset,
                    matched_orders,
                    reused_origin_orders,
                    reused_items,
                    unreceipted_assets,
                    component_asset_hashes,
                    kind="whole_scene",
                )
                order_hit = by_asset.get(aid) if aid else None
                whole_origin_doc = None
                if order_hit:
                    provenance["order_id"] = order_hit[0].id
                    provenance["branch_id"] = order_hit[0].branch_id
                    provenance["revision"] = order_hit[0].revision
                    whole_origin_doc = await load_origin_doc(order_hit[0].branch_id, order_hit[0].revision)
                    for step in (order_hit[0].quote or {}).get("steps") or []:
                        if step.get("source") in ("shared", "picked"):
                            reused_items.append(
                                {
                                    "kind": "frame",
                                    "label": "复用首帧" if step["source"] == "shared" else "手选首帧",
                                    "shot_id": step["shots"][0]["id"] if step.get("shots") else None,
                                }
                            )
                for idx, win in enumerate(s["whole"]["timeline"]):
                    wk = win["shot_id"]
                    w_in = (s["whole"].get("inputs") or {}).get(wk, {})
                    o_shot = (whole_origin_doc or {}).get("shots", {}).get(wk)
                    d_shot = doc["shots"][wk]
                    traced_shots[wk] = {
                        "visual": w_in.get("visual", o_shot["visual"] if o_shot else d_shot["visual"]),
                        "narration": o_shot["narration"] if o_shot else d_shot["narration"],
                        "seconds": o_shot["seconds"] if o_shot else d_shot["seconds"],
                        "refs": list(o_shot.get("refs") or []) if o_shot else list(d_shot.get("refs") or []),
                        "source": o_shot.get("source") if o_shot else d_shot.get("source"),
                        "subject_versions": dict(w_in["subjects"]) if w_in.get("subjects") else None,
                        "binding": s["whole"].get("source") if idx == 0 else {"whole_internal": True},
                        "provenance": dict(provenance),
                    }
                    ratio_start = win["start"] / planned_seconds if planned_seconds else 0.0
                    ratio_end = win["end"] / planned_seconds if planned_seconds else 0.0
                    segments.append(
                        {
                            "shot_id": wk,
                            "clip_no": doc["shots"][wk]["clip_no"],
                            "visual": traced_shots[wk]["visual"],
                            "planned_start": win["start"],
                            "planned_end": win["end"],
                            "estimated_start": round(dur * ratio_start, 3) if dur else win["start"],
                            "estimated_end": round(dur * ratio_end, 3) if dur else win["end"],
                            "asset_id": aid if aid and aid not in unavailable_set else None,
                            "url": f"/api/v1/web/assets/{aid}" if aid and aid not in unavailable_set else None,
                            "estimated": True,
                            "boundaries_verified": False,
                        }
                    )
                input_snapshot = _extract_input_snapshot(
                    doc, scope, scene_id, use_recorded_render_inputs=True, traced_shots=traced_shots
                )
                available = bool(aid and aid not in unavailable_set)
                if not available:
                    unavailable_reason = "整场视频缺失或内容校验失败"
            else:
                mode = "per_shot"
                boundaries_verified = True
                cursor = 0.0
                all_ok = True
                provenance = {"source": "per_shot", "traced": True, "legacy_untraced": False, "branch_id": branch.id, "revision": revision}
                for row in res["timeline"]:
                    k = row["shot_id"]
                    shot = doc["shots"][k]
                    take = sg._take(shot)
                    media = take.get("media") if take else None
                    aid = media.get("asset_id") if media else None
                    sha = media.get("sha256") if media else None
                    if take and take.get("model") and take["model"] not in models:
                        models.append(take["model"])
                    if take and take.get("frozen_from"):
                        reused_items.append(
                            {
                                "kind": "frozen_take",
                                "label": f"镜 {shot['clip_no']} 冻结自修订 {take['frozen_from']['revision']}",
                                "shot_id": k,
                                "asset_id": aid,
                            }
                        )
                    # Record actual used picked frame from take["used_source"], NEVER mutable draft doc["shots"][k]["source"]!
                    used_frame = ((take or {}).get("used_source") or {}).get("frame") if take else None
                    if used_frame and used_frame.get("asset_id"):
                        reused_items.append(
                            {
                                "kind": "frame",
                                "label": f"镜 {shot['clip_no']} 手选首帧",
                                "shot_id": k,
                                "asset_id": used_frame["asset_id"],
                            }
                        )
                    # Trace each per-shot take strictly back to its generating order's immutable revision!
                    take_hit = by_asset.get(aid) if aid else None
                    if take_hit:
                        to = take_hit[0]
                        t_origin = await load_origin_doc(to.branch_id, to.revision)
                        t_shot = (t_origin or {}).get("shots", {}).get(k)
                        if t_shot:
                            traced_shots[k] = {
                                "visual": t_shot["visual"],
                                "narration": t_shot["narration"],
                                "seconds": t_shot["seconds"],
                                "refs": list(t_shot.get("refs") or []),
                                "source": t_shot.get("source") or {},
                                "subject_versions": dict(take["subjects"]) if take and take.get("subjects") else None,
                                "binding": take.get("used_source") if take else None,
                                "provenance": {
                                    "source": "take_order",
                                    "traced": True,
                                    "order_id": to.id,
                                    "branch_id": to.branch_id,
                                    "revision": to.revision,
                                },
                            }
                    elif take:
                        from services.generation import graph as _g
                        draft_hash = _g.script_version({"scene_summary": shot["visual"]})
                        matches_script = bool(take.get("script") and take.get("script") == draft_hash)
                        # R3 Issue 3: script_version ONLY hashes scene_summary (visual).
                        # Never leak draft narration or draft refs onto an untraced legacy take!
                        traced_refs = sorted(take["subjects"].keys()) if isinstance(take.get("subjects"), dict) else None
                        traced_shots[k] = {
                            "visual": shot["visual"] if matches_script else None,
                            "narration": None,
                            "seconds": shot["seconds"],
                            "refs": traced_refs,
                            "source": take.get("source") or {},
                            "subject_versions": dict(take["subjects"]) if take.get("subjects") else {},
                            "binding": take.get("used_source") or {},
                            "provenance": {
                                "source": "legacy_untraced",
                                "traced": False,
                                "reason": "旧素材无生成订单回执，原始旁白及未记录字段无法确认",
                            },
                        }
                    if aid and aid not in unavailable_set:
                        asset_ids.append(aid)
                        asset_hashes.append(sha)
                        dur = await asyncio.to_thread(_asset_measured, media, by_asset, assets)
                        _collect_asset_order(
                            aid,
                            sha,
                            f"镜 {shot['clip_no']} 素材",
                            branch.id,
                            by_asset,
                            matched_orders,
                            reused_origin_orders,
                            reused_items,
                            unreceipted_assets,
                            component_asset_hashes,
                            kind="shot",
                            extra={"shot_id": k},
                        )
                    else:
                        dur = None
                        all_ok = False
                    seg_len = dur if dur is not None else float(shot["seconds"])
                    segments.append(
                        {
                            "shot_id": k,
                            "clip_no": shot["clip_no"],
                            "visual": traced_shots[k]["visual"] if k in traced_shots else shot["visual"],
                            "version": shot["selected"],
                            "planned_start": row["start"],
                            "planned_end": row["end"],
                            "estimated_start": round(cursor, 3),
                            "estimated_end": round(cursor + seg_len, 3),
                            "measured_seconds": dur,
                            "asset_id": aid if aid and aid not in unavailable_set else None,
                            "url": f"/api/v1/web/assets/{aid}" if aid and aid not in unavailable_set else None,
                            "estimated": False,
                            "boundaries_verified": bool(aid and aid not in unavailable_set),
                        }
                    )
                    cursor += seg_len
                input_snapshot = _extract_input_snapshot(
                    doc, scope, scene_id, use_recorded_render_inputs=True, traced_shots=traced_shots
                )
                if all_ok and segments and all(seg.get("measured_seconds") is not None for seg in segments):
                    measured_seconds = round(sum(seg["measured_seconds"] for seg in segments), 3)
                available = all_ok and bool(segments)
                if not available:
                    unavailable_reason = "部分或全部镜头视频缺失或不可用"

            is_in_final = bool(
                s.get("included", True)
                and doc.get("final")
                and doc["final"]["asset_id"] not in unavailable_set
                and sg.cut_ready(doc, report)
                and "final" not in report["planned"]
            )
            if not planned_reasons and not errors:
                incremental_quote_cny = 0.0
                incremental_quote_basis = "estimated"
                incremental_quote_note = "当前修订无过期项，复用无需新增费用"
            elif budget.enabled() and not branch.archived:
                try:
                    q_mode = "whole_scene" if s["whole"] else "per_shot"
                    q = budget.plan(
                        owner.id,
                        branch.id,
                        scene_id,
                        rev,
                        budget.Options(revision=rev.revision, scope="refresh"),
                        q_mode,
                        {**report, "shared": shared, "latest": latest},
                        balances,
                    )
                    incremental_quote_cny = q["total_cny"]
                    incremental_quote_basis = "simulated"
                    incremental_quote_note = "离线模拟刷新报价，不代表真实供应商价格"
                except ValueError as exc:
                    incremental_quote_cny = None
                    incremental_quote_basis = "unverified"
                    incremental_quote_note = str(exc)
            else:
                incremental_quote_cny = None
                incremental_quote_basis = "unverified"
                incremental_quote_note = "模拟报价入口未开启或分支已归档，无法核实增量费用"

            if not available or (mode == "whole_scene" and (planned_reasons or errors)):
                fallback_quote = _fallback_per_shot_quote(
                    owner.id, branch.id, scene_id, rev, {**report, "latest": latest}, balances, shared
                )
    else:
        # Final cut comparison: trace actual compose order & its immutable origin snapshot!
        errors = list(report["errors"])
        planned_reasons = dict(report["planned"])
        final_media = doc.get("final")
        aid = final_media.get("asset_id") if final_media else None
        render_id = aid
        origin_doc = doc
        traced_compose = False

        if aid and aid not in unavailable_set:
            asset_ids.append(aid)
            asset_hashes.append(final_media["sha256"])
            available = True
            measured_seconds = await asyncio.to_thread(_asset_measured, final_media, by_asset, assets)
            compose_hit = by_asset.get(aid)
            if compose_hit:
                co, cact = compose_hit
                transition = (co.quote or {}).get("transition")
                traced_compose = True
                if co.branch_id == branch.id:
                    matched_orders.append(co)
                else:
                    reused_origin_orders.append(co)
                    reused_items.append(
                        {"kind": "final", "label": "复用其他分支合成成片", "asset_id": aid, "origin_branch_id": co.branch_id}
                    )
                # Load the EXACT immutable snapshot that produced this final cut!
                origin_branch = branch if co.branch_id == branch.id else await db.get(SceneBranch, co.branch_id)
                if origin_branch:
                    origin_rev = await store._revision(db, origin_branch, co.revision)
                    origin_doc = origin_rev.snapshot
                provenance = {
                    "source": "compose_order",
                    "order_id": co.id,
                    "branch_id": co.branch_id,
                    "revision": co.revision,
                    "traced": True,
                    "legacy_untraced": False,
                }
                input_snapshot = _extract_input_snapshot(origin_doc, "final", None, use_recorded_render_inputs=True)
                timeline = cact.get("timeline") or {}
                for w in timeline.get("windows") or []:
                    sh = origin_doc["shots"].get(w["shot_id"])
                    segments.append(
                        {
                            "shot_id": w["shot_id"],
                            "clip_no": sh["clip_no"] if sh else None,
                            "visual": sh["visual"] if sh else "",
                            "estimated_start": w["start"],
                            "estimated_end": w["end"],
                            "asset_id": aid,
                            "url": f"/api/v1/web/assets/{aid}",
                            "estimated": bool(w.get("estimated")),
                            "boundaries_verified": not bool(w.get("estimated")),
                        }
                    )
                boundaries_verified = bool(segments) and not any(seg["estimated"] for seg in segments)
            else:
                unreceipted_assets.append(
                    {"asset_id": aid, "label": "成片", "reason": "成片无合成订单回执，无法追溯历史合成成本"}
                )
                provenance = {
                    "source": "legacy_untraced",
                    "traced": False,
                    "legacy_untraced": True,
                    "branch_id": branch.id,
                    "revision": revision,
                    "reason": "无合成订单回执，无法追溯实际入片版本与成本",
                }
        else:
            available = False
            unavailable_reason = "该分支修订尚未合成有效成片，或成片文件缺失/校验失败"

        # Trace mode, models, component asset hashes, and underlying orders strictly from origin_doc!
        inc = sg.included(origin_doc)
        planned_seconds = float(sum(origin_doc["shots"][k]["seconds"] for s in inc for k in s["members"]))
        whole_flags = [bool(s["whole"]) for s in inc]
        if whole_flags and all(whole_flags):
            mode = "whole_scene"
        elif any(whole_flags):
            mode = "mixed"
        elif inc:
            mode = "per_shot"
        for s in inc:
            res_origin = sg.render_version(origin_doc, s)
            if s["whole"]:
                m = s["whole"].get("model") or "offline-kling3"
                if m not in models:
                    models.append(m)
            else:
                for k in s["members"]:
                    take = sg._take(origin_doc["shots"][k])
                    if take and take.get("model") and take["model"] not in models:
                        models.append(take["model"])
                    if take and take.get("frozen_from"):
                        reused_items.append(
                            {
                                "kind": "frozen_take",
                                "label": f"镜 {origin_doc['shots'][k]['clip_no']} 冻结自修订 {take['frozen_from']['revision']}",
                                "shot_id": k,
                                "asset_id": (take.get("media") or {}).get("asset_id"),
                            }
                        )
            if available and (traced_compose or not by_asset.get(aid)):
                for m_asset in res_origin["assets"]:
                    if not m_asset:
                        continue
                    _collect_asset_order(
                        m_asset.get("asset_id"),
                        m_asset.get("sha256"),
                        f"{s['name']} 素材",
                        branch.id,
                        by_asset,
                        matched_orders,
                        reused_origin_orders,
                        reused_items,
                        unreceipted_assets,
                        component_asset_hashes,
                        kind="scene_asset",
                        extra={"scene_id": s["id"]},
                    )

        # For final scope, an excluded draft scene only affects readiness if an included clip depends on it
        final_stale = not sg.cut_ready(doc, report) or "final" in report["planned"]
        is_in_final = bool(available and not final_stale)
        if is_in_final:
            incremental_quote_cny = 0.0
            incremental_quote_basis = "estimated"
            incremental_quote_note = "成片与当前输入一致，无需重合成"
        elif budget.enabled() and not branch.archived:
            try:
                q = budget.plan(
                    owner.id,
                    branch.id,
                    None,
                    rev,
                    budget.Options(revision=rev.revision, scope="refresh"),
                    "compose",
                    {**report, "latest": latest},
                    balances,
                )
                incremental_quote_cny = q["total_cny"]
                incremental_quote_basis = "simulated"
                incremental_quote_note = "离线模拟合成报价，需独立确认"
            except ValueError as exc:
                incremental_quote_cny = None
                incremental_quote_basis = "unverified"
                incremental_quote_note = str(exc)
        else:
            incremental_quote_cny = None
            incremental_quote_basis = "unverified"
            incremental_quote_note = "模拟报价入口未开启或分支已归档，无法核实增量费用"

    costs = _cost_summary(matched_orders, branch_orders, unreceipted_assets, reused_origin_orders)
    costs.update(
        incremental_quote_cny=incremental_quote_cny,
        incremental_quote_basis=incremental_quote_basis,
        incremental_quote_note=incremental_quote_note,
    )

    # Check if live draft differs from the video's provenance snapshot
    if scope == "final":
        scope_ready = bool(available and sg.cut_ready(doc, report) and "final" not in report["planned"])
    else:
        scope_ready = bool(available and not planned_reasons and not errors)

    is_workbench_adopted = bool(
        last_choice and last_choice.branch_id == branch.id and last_choice.revision == revision
    )

    return {
        "branch_id": branch.id,
        "branch_name": branch.name,
        "branch_head": branch.head,
        "meta_version": branch.meta_version,
        "archived": branch.archived,
        "revision": revision,
        "scope": scope,
        "scene_id": scene_id,
        "mode": mode,
        "models": models,
        "render_id": render_id,
        "asset_ids": asset_ids,
        "asset_hashes": asset_hashes,
        "component_asset_hashes": component_asset_hashes,
        "playable_url": f"/api/v1/web/assets/{asset_ids[0]}" if scope == "final" and available and asset_ids else None,
        "segments": segments,
        "planned_seconds": planned_seconds,
        "measured_seconds": measured_seconds,
        "duration_delta_sec": (
            round(measured_seconds - planned_seconds, 3) if measured_seconds is not None and planned_seconds else None
        ),
        "boundaries_verified": boundaries_verified,
        "estimated_boundaries": any(seg.get("estimated") for seg in segments),
        "transition": transition,
        "reused_items": reused_items,
        "provenance": provenance,
        "input_snapshot": input_snapshot,
        "draft_snapshot": draft_snapshot,
        "costs": costs,
        "available": available,
        "playable": available,
        "ready": scope_ready,
        "selectable_for_current": bool(available and scope_ready),
        "stale_for_current": bool(available and not scope_ready),
        "planned": planned_reasons,
        "errors": errors,
        "unavailable_reason": unavailable_reason,
        "fallback_quote": fallback_quote,
        "adoption": {
            "is_branch_chosen": branch.chosen,
            "is_workbench_adopted": is_workbench_adopted,
            "is_in_final": is_in_final,
        },
    }


def _compare_input_snapshots(li: dict, ri: dict) -> list[dict]:
    """Unified field-level comparison shared by raw_input_diffs and draft_input_diffs."""
    diffs: list[dict] = []
    if li.get("shot_order") != ri.get("shot_order"):
        diffs.append({"field": "shot_order", "left": li.get("shot_order"), "right": ri.get("shot_order")})
    if li.get("subjects") != ri.get("subjects"):
        diffs.append({"field": "subjects", "left": li.get("subjects"), "right": ri.get("subjects")})
    for meta_field in ("voice", "bgm", "audio", "resolution"):
        if li.get(meta_field) != ri.get(meta_field):
            diffs.append({"field": meta_field, "left": li.get(meta_field), "right": ri.get(meta_field)})

    left_shots = {s["shot_id"]: s for s in li.get("shots") or []}
    right_shots = {s["shot_id"]: s for s in ri.get("shots") or []}
    for key in sorted(set(left_shots) | set(right_shots)):
        ls, rs = left_shots.get(key), right_shots.get(key)
        if not ls or not rs:
            diffs.append({"shot_id": key, "field": "membership", "left": bool(ls), "right": bool(rs)})
            continue
        for field in ("visual", "narration", "seconds", "refs", "source_kind", "source_identity"):
            if ls[field] != rs[field]:
                diffs.append(
                    {"shot_id": key, "clip_no": ls["clip_no"], "field": field, "left": ls[field], "right": rs[field]}
                )
    return diffs


def _diff(left: dict, right: dict) -> dict:
    cross_mode = left["mode"] != right["mode"]
    duration_diff = (
        round(right["measured_seconds"] - left["measured_seconds"], 3)
        if left["measured_seconds"] is not None and right["measured_seconds"] is not None
        else None
    )
    left_paid = left["costs"]["paid_cny"]
    right_paid = right["costs"]["paid_cny"]
    cost_diff = (
        _money(Decimal(str(right_paid)) - Decimal(str(left_paid)))
        if left_paid is not None and right_paid is not None
        else None
    )
    left_known = left["costs"]["known_paid_cny"]
    right_known = right["costs"]["known_paid_cny"]
    known_cost_diff = (
        _money(Decimal(str(right_known)) - Decimal(str(left_known)))
        if left_known is not None and right_known is not None
        else None
    )

    li = left["input_snapshot"]
    ri = right["input_snapshot"]
    raw_input_diffs = _compare_input_snapshots(li, ri)
    draft_input_diffs = _compare_input_snapshots(left["draft_snapshot"], right["draft_snapshot"])
    left_shots = {s["shot_id"]: s for s in li.get("shots") or []}
    right_shots = {s["shot_id"]: s for s in ri.get("shots") or []}

    internal_version_diffs: list[dict] = []
    if left["mode"] != right["mode"]:
        internal_version_diffs.append({"field": "mode", "left": left["mode"], "right": right["mode"]})
    if left["models"] != right["models"]:
        internal_version_diffs.append({"field": "models", "left": left["models"], "right": right["models"]})
    if left["render_id"] != right["render_id"]:
        internal_version_diffs.append({"field": "render_id", "left": left["render_id"], "right": right["render_id"]})
    for key in sorted(set(left_shots) & set(right_shots)):
        ls, rs = left_shots[key], right_shots[key]
        if ls.get("selected") != rs.get("selected"):
            internal_version_diffs.append({"shot_id": key, "field": "selected", "left": ls.get("selected"), "right": rs.get("selected")})
        if ls.get("binding") != rs.get("binding"):
            internal_version_diffs.append({"shot_id": key, "field": "binding", "left": ls.get("binding"), "right": rs.get("binding")})

    raw_input_equal = len(raw_input_diffs) == 0
    common_hashes = sorted(set(left.get("component_asset_hashes") or []) & set(right.get("component_asset_hashes") or []))
    return {
        "cross_mode": cross_mode,
        "mode_pair": [left["mode"], right["mode"]],
        "raw_input_equal": raw_input_equal,
        "input_hash_equal": raw_input_equal,
        "raw_input_diffs": raw_input_diffs,
        "input_diffs": raw_input_diffs,
        "draft_input_diffs": draft_input_diffs,
        "internal_version_diffs": internal_version_diffs,
        "duration_diff_sec": duration_diff,
        "cost_diff_cny": cost_diff,
        "known_cost_diff_cny": known_cost_diff,
        "common_asset_hashes": common_hashes,
        "excluded_from_4b": True,
        "auto_approval_eligible": False,
    }


def _side_core(side: dict) -> dict:
    return {
        "branch_id": side["branch_id"],
        "revision": side["revision"],
        "mode": side["mode"],
        "render_id": side["render_id"],
        "asset_ids": side["asset_ids"],
        "asset_hashes": side["asset_hashes"],
        "component_asset_hashes": side.get("component_asset_hashes") or [],
        "input_hash": side["input_snapshot"].get("raw_input_hash"),
        "provenance": side.get("provenance"),
        "planned_seconds": side["planned_seconds"],
        "measured_seconds": side["measured_seconds"],
        "costs": side["costs"],
        "available": side["available"],
        "selectable_for_current": side["selectable_for_current"],
        "stale_for_current": side["stale_for_current"],
    }


def _public_decision(row: SceneComparison) -> dict:
    historical_review = bool(
        (row.left_snapshot or {}).get("stale_for_current")
        or (row.right_snapshot or {}).get("stale_for_current")
    )
    return {
        "id": row.id,
        "scope": row.scope,
        "scene_id": row.scene_id,
        "left_branch_id": row.left_branch_id,
        "left_revision": row.left_revision,
        "right_branch_id": row.right_branch_id,
        "right_revision": row.right_revision,
        "presentation_id": row.presentation_id,
        "comparison_hash": row.comparison_hash,
        "choice": row.choice,
        "chosen_branch_id": row.chosen_branch_id,
        "chosen_revision": row.chosen_revision,
        "display_order": row.display_order,
        "checklist": row.checklist,
        "note": row.note,
        "diff": row.diff,
        "left_snapshot": row.left_snapshot,
        "right_snapshot": row.right_snapshot,
        "historical_review": historical_review,
        "actor": row.actor,
        "created_at": row.created_at,
        "excluded_from_4b": True,
        "triggers_auto_approval": False,
    }


async def _compute(
    db,
    owner,
    *,
    scope: Scope,
    scene_id: str | None,
    left_branch_id: str,
    left_revision: int | None,
    right_branch_id: str,
    right_revision: int | None,
) -> dict:
    if (scope == "scene") != bool(scene_id):
        raise ValueError("场景对比必须指定场景 ID，成片对比不得指定场景 ID")
    lb = await store._branch(db, owner.id, left_branch_id)
    rb = await store._branch(db, owner.id, right_branch_id)
    lrev = left_revision or lb.head
    rrev = right_revision or rb.head
    if lb.id == rb.id and lrev == rrev:
        raise ValueError("请选择不同的分支或修订进行对比")
    assets = {a.id: a for a in await store._assets(db, owner.id)}
    all_orders = (
        await db.execute(
            select(SceneOrder)
            .filter_by(workspace_id=owner.workspace_id, project_id=owner.id)
            .order_by(SceneOrder.created_at.desc())
        )
    ).scalars().all()
    by_asset, _ = _index_orders(all_orders)
    balances = await budget.funds(db, owner) if budget.enabled() else None
    shared = await budget.shared_frames(db, owner.id) if budget.enabled() and scope == "scene" else {}
    last_choice = await studio.last_choice(db, owner)

    left = await _build_side(
        db, owner, lb, lrev, scope, scene_id, all_orders, by_asset, assets, balances, shared, last_choice
    )
    right = await _build_side(
        db, owner, rb, rrev, scope, scene_id, all_orders, by_asset, assets, balances, shared, last_choice
    )
    if scope == "scene" and left["mode"] == "unavailable" and right["mode"] == "unavailable":
        if left["input_snapshot"].get("missing_scene") and right["input_snapshot"].get("missing_scene"):
            raise ValueError("两侧修订均不存在指定场景")

    diff = _diff(left, right)
    display_order = [
        {"side": "left", "branch_id": left["branch_id"], "revision": left["revision"]},
        {"side": "right", "branch_id": right["branch_id"], "revision": right["revision"]},
    ]
    comparison_hash = fingerprint(
        {
            "workspace_id": owner.workspace_id,
            "project_id": owner.id,
            "scope": scope,
            "scene_id": scene_id,
            "left": _side_core(left),
            "right": _side_core(right),
            "diff": diff,
        }
    )
    presentation_id = fingerprint({"comparison_hash": comparison_hash, "display_order": display_order})
    return {
        "scope": scope,
        "scene_id": scene_id,
        "presentation_id": presentation_id,
        "comparison_hash": comparison_hash,
        "display_order": display_order,
        "left": left,
        "right": right,
        "diff": diff,
        "checklist_items": list(CHECKLIST_ITEMS),
        "review_policy": {
            "cross_mode_excluded_from_4b": True,
            "triggers_auto_approval": False,
            "native_whole_scene_enabled": False,
            "native_whole_scene_status": "未实测（当前仅离线模拟）",
        },
    }


async def read_comparison(
    pid: str,
    *,
    scope: Scope = "final",
    left_branch_id: str | None = None,
    left_revision: int | None = None,
    right_branch_id: str | None = None,
    right_revision: int | None = None,
    scene_id: str | None = None,
) -> dict:
    """Strictly read-only endpoint handler. Never modifies state or triggers billing."""
    async with connection.get_session_factory()() as db:
        owner = await studio.project(db, pid, lock=False)
        rows = await studio.branches(db, owner)
        chosen = await studio.last_choice(db, owner)
        history_rows = (
            await db.execute(
                select(SceneComparison)
                .filter_by(workspace_id=owner.workspace_id, project_id=owner.id)
                .order_by(SceneComparison.id.desc())
                .limit(50)
            )
        ).scalars().all()
        comparison = None
        if left_branch_id or right_branch_id:
            if not (left_branch_id and right_branch_id):
                raise ValueError("请同时指定左右两侧分支")
            comparison = await _compute(
                db,
                owner,
                scope=scope,
                scene_id=scene_id,
                left_branch_id=left_branch_id,
                left_revision=left_revision,
                right_branch_id=right_branch_id,
                right_revision=right_revision,
            )
        return {
            "branches": [
                {
                    **studio.info(b),
                    "chosen_revision": chosen.revision if chosen and chosen.branch_id == b.id else None,
                }
                for b in rows
            ],
            "current_adoption": (
                {
                    "branch_id": chosen.branch_id,
                    "revision": chosen.revision,
                    "name": chosen.details.get("name"),
                    "whole": chosen.details.get("whole", False),
                    "final_asset_id": (chosen.details.get("final") or {}).get("asset_id"),
                }
                if chosen
                else None
            ),
            "checklist_items": list(CHECKLIST_ITEMS),
            "comparison": comparison,
            "decisions": [_public_decision(r) for r in history_rows],
            "review_policy": {
                "cross_mode_excluded_from_4b": True,
                "triggers_auto_approval": False,
                "native_whole_scene_enabled": False,
                "native_whole_scene_status": "未实测（当前仅离线模拟）",
            },
        }


async def record_decision(pid: str, req: Decision) -> dict:
    """Append-only human decision record. Never charges quota or writes 4b/4d tables."""
    async with connection.get_session_factory()() as db:
        owner = await studio.project(db, pid, lock=True)
        digest = fingerprint(req.model_dump())
        prior = (
            await db.execute(
                select(SceneComparison).filter_by(
                    workspace_id=owner.workspace_id, project_id=pid, request_id=req.request_id
                )
            )
        ).scalar_one_or_none()
        if prior:
            if prior.request_hash != digest:
                raise store.Conflict("请求编号已用于其他对比决策")
            return {**_public_decision(prior), "charged_cny": 0, "replayed": True}

        comp = await _compute(
            db,
            owner,
            scope=req.scope,
            scene_id=req.scene_id,
            left_branch_id=req.left_branch_id,
            left_revision=req.left_revision,
            right_branch_id=req.right_branch_id,
            right_revision=req.right_revision,
        )
        left, right = comp["left"], comp["right"]
        if req.expected_left_head is not None and left["branch_head"] != req.expected_left_head:
            raise store.Conflict("左侧分支已更新，请刷新对比后重新决策")
        if req.expected_right_head is not None and right["branch_head"] != req.expected_right_head:
            raise store.Conflict("右侧分支已更新，请刷新对比后重新决策")
        if req.left_asset_ids is not None and req.left_asset_ids != left["asset_ids"]:
            raise store.Conflict("左侧素材版本与当前核实结果不一致")
        if req.right_asset_ids is not None and req.right_asset_ids != right["asset_ids"]:
            raise store.Conflict("右侧素材版本与当前核实结果不一致")
        if req.comparison_hash != comp["comparison_hash"] or req.presentation_id != comp["presentation_id"]:
            raise store.Conflict("对比快照或展示顺序已变化，请刷新后重新核对")
        if req.choice == "left" and not left["selectable_for_current"]:
            reason = (
                "左侧视频已过期，未包含当前修订输入变更，不能冒充当前结果采用；可选「均不采用」记录异常"
                if left["stale_for_current"]
                else "左侧方案当前不可用，无法选定；可选择均不采用或查看逐镜报价"
            )
            raise store.Conflict(reason)
        if req.choice == "right" and not right["selectable_for_current"]:
            reason = (
                "右侧视频已过期，未包含当前修订输入变更，不能冒充当前结果采用；可选「均不采用」记录异常"
                if right["stale_for_current"]
                else "右侧方案当前不可用，无法选定；可选择均不采用或查看逐镜报价"
            )
            raise store.Conflict(reason)

        chosen_bid = left["branch_id"] if req.choice == "left" else right["branch_id"] if req.choice == "right" else None
        chosen_rev = left["revision"] if req.choice == "left" else right["revision"] if req.choice == "right" else None
        row = SceneComparison(
            workspace_id=owner.workspace_id,
            project_id=pid,
            scope=req.scope,
            scene_id=req.scene_id,
            left_branch_id=left["branch_id"],
            left_revision=left["revision"],
            right_branch_id=right["branch_id"],
            right_revision=right["revision"],
            presentation_id=comp["presentation_id"],
            comparison_hash=comp["comparison_hash"],
            request_id=req.request_id,
            request_hash=digest,
            choice=req.choice,
            chosen_branch_id=chosen_bid,
            chosen_revision=chosen_rev,
            display_order=comp["display_order"],
            checklist=dict(req.checklist),
            note=req.note.strip(),
            diff=comp["diff"],
            left_snapshot=_side_core(left),
            right_snapshot=_side_core(right),
            actor=context.current().user_id or "system",
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return {**_public_decision(row), "charged_cny": 0, "replayed": False}
