"""Stage 6a: Publish experiment definition, baseline cut evidence, and 3-variant preview.

Guarantees:
- Preview, list, and detail are strictly read-only (zero DB writes, files, orders, or charges).
- Creation requires explicit preview_hash verification and runs in a single atomic transaction
  using scene_store._stage_revision (never calling _append three times).
- R keeps its original branch/revision/final cut; A/B/C are created as 3 sibling drafts with
  parent_id=R.branch_id, parent_revision=R.revision, chosen=False.
- Never mutates parent branches, workbench chosen selection, 4b selection_events, or 4d audits.
- Missing provenance/fields are explicitly reported as unknown/None (never filled from live drafts).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from config.settings import get_settings
from db import connection
from db.models import Experiment, ExperimentVariant, SceneBranch, SceneOrder, SceneRevision, WebAsset
from layers.L3_visual.providers.kling_scene import encode_shots
from layers.L3_visual.scene_contract import Identifier, Shot, fingerprint
from services.accounts import context
from services.generation import (
    graph,
    scene_budget as budget,
    scene_compare,
    scene_graph as sg,
    scene_store as store,
    subjects,
)
from services.generation.project_scope import is_commercial
from services.generation.web_notifier import resolve_safe_asset_path

RULE_VERSION = "exp-v1"
BGM_DIR = Path(__file__).resolve().parents[2] / "assets" / "bgm"
AUTHORIZED_BGM_LICENSES = frozenset({"generated", "cc0", "cc-by", "licensed", "owned"})

Platform = Literal["douyin", "shipinhao", "xiaohongshu", "kuaishou", "bilibili", "other"]
TrafficType = Literal["organic", "paid"]
PrimaryMetric = Literal["completion_rate", "engagement_rate", "views"]
FactorType = Literal["hook", "opening_shot", "bgm"]
VariantLabel = Literal["A", "B", "C"]

FACTOR_LABELS: dict[str, str] = {
    "control": "原片对照",
    "hook": "钩子旁白",
    "opening_shot": "开头画面",
    "bgm": "背景音乐",
}


class BgmSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    filename: str = Field(min_length=1, max_length=120)
    in_sec: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    out_sec: float | None = Field(default=None, gt=0.0, allow_inf_nan=False)
    volume_ratio: float = Field(default=0.3, gt=0.0, le=1.0, allow_inf_nan=False)
    fade_in_sec: float = Field(default=0.5, ge=0.0, le=10.0, allow_inf_nan=False)
    fade_out_sec: float = Field(default=0.5, ge=0.0, le=10.0, allow_inf_nan=False)


class VariantSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    label: VariantLabel
    factor: FactorType
    title: str | None = Field(default=None, max_length=120)
    shot_id: Identifier | None = None
    narration: str | None = Field(default=None, max_length=5000)
    visual: str | None = Field(default=None, max_length=2500)
    bgm: BgmSpec | None = None

    @model_validator(mode="after")
    def validate_factor_fields(self):
        if self.factor == "hook":
            if not self.shot_id or self.narration is None or not self.narration.strip():
                raise ValueError(f"变体 {self.label}（钩子）必须指定镜头 ID 和非空旁白")
            if self.visual is not None or self.bgm is not None:
                raise ValueError(f"变体 {self.label}（钩子）不能同时修改画面或背景音乐")
        elif self.factor == "opening_shot":
            if not self.shot_id or self.visual is None or not self.visual.strip():
                raise ValueError(f"变体 {self.label}（开头画面）必须指定镜头 ID 和非空画面描述")
            if self.narration is not None or self.bgm is not None:
                raise ValueError(f"变体 {self.label}（开头画面）不能同时修改旁白或背景音乐")
        elif self.factor == "bgm":
            if self.bgm is None:
                raise ValueError(f"变体 {self.label}（背景音乐）必须指定曲目和混音参数")
            if self.shot_id is not None or self.narration is not None or self.visual is not None:
                raise ValueError(f"变体 {self.label}（背景音乐）不能同时修改镜头或旁白")
        return self


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(default="发布实验", min_length=1, max_length=120)
    parent_branch_id: str = Field(min_length=1, max_length=16)
    parent_revision: int = Field(ge=1)
    platform: Platform = "douyin"
    account: str = Field(min_length=1, max_length=80)
    traffic_type: TrafficType = "organic"
    window_hours: int = Field(default=72, ge=24, le=720)
    primary_metric: PrimaryMetric = "completion_rate"
    variants: list[VariantSpec] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def validate_variants(self):
        labels = [v.label for v in self.variants]
        if sorted(labels) != ["A", "B", "C"]:
            raise ValueError("实验必须恰好包含 A、B、C 三个变体")
        if not self.name.strip():
            raise ValueError("实验名称不能为空")
        if not self.account.strip():
            raise ValueError("发布账号不能为空")
        return self


class CreateExperimentRequest(PreviewRequest):
    request_id: str = Field(min_length=1, max_length=80, pattern=r"^\S+$")
    preview_hash: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


def enabled() -> bool:
    allowed = get_settings().experiment_workspaces.split(",")
    return context.current_workspace() in {x.strip() for x in allowed if x.strip()}


def edit_enabled() -> bool:
    return enabled() and store.studio_enabled()


def import_enabled() -> bool:
    allowed = get_settings().experiment_import_workspaces.split(",")
    return enabled() and context.current_workspace() in {x.strip() for x in allowed if x.strip()}


def insight_enabled() -> bool:
    allowed = get_settings().experiment_insight_workspaces.split(",")
    return enabled() and context.current_workspace() in {x.strip() for x in allowed if x.strip()}


def _file_sha256(path: Path) -> str:
    with path.open("rb") as f:
        if not path.stat().st_size:
            raise ValueError("空文件")
        return hashlib.file_digest(f, "sha256").hexdigest()


def load_bgm_catalog() -> list[dict[str, Any]]:
    """Read authorized local BGM tracks from assets/bgm/manifest.json with content SHA-256."""
    manifest_path = BGM_DIR / "manifest.json"
    if not manifest_path.is_file():
        return []
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items = raw.get("items", []) if isinstance(raw, dict) else []
    root = BGM_DIR.resolve()
    catalog: list[dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        fname = str(it.get("filename") or "").strip()
        if not fname or "/" in fname or "\\" in fname or ".." in fname:
            continue
        path = (root / fname).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            continue
        try:
            sha = _file_sha256(path)
        except (OSError, ValueError):
            continue
        lic = str(it.get("license") or "").strip().lower()
        authorized = lic in AUTHORIZED_BGM_LICENSES
        catalog.append(
            {
                "track_id": Path(fname).stem,
                "filename": fname,
                "sha256": sha,
                "duration_sec": float(it.get("duration_sec") or 0.0),
                "bpm": it.get("bpm"),
                "tags": list(it.get("tags") or []),
                "license": lic or "unknown",
                "authorized": authorized,
                "source_url": str(it.get("source_url") or ""),
                "description": str(it.get("description") or ""),
            }
        )
    return catalog


def _resolve_bgm(spec: BgmSpec, total_seconds: float, catalog: list[dict[str, Any]]) -> dict[str, Any]:
    fname = spec.filename.strip()
    if "/" in fname or "\\" in fname or ".." in fname or Path(fname).is_absolute():
        raise ValueError("背景音乐只允许从本地已授权曲库中选择，禁止提交路径")
    entry = next((t for t in catalog if t["filename"] == fname), None)
    if not entry:
        raise ValueError(f"背景音乐不在本地曲库清单中或文件不存在：{fname}")
    if not entry["authorized"]:
        raise ValueError(f"背景音乐未获使用授权：{fname}（许可：{entry['license']}）")
    raw_dur = float(entry["duration_sec"] or 0.0)
    if raw_dur <= 0:
        raise ValueError(f"背景音乐时长无效：{fname}")
    if spec.in_sec >= raw_dur:
        raise ValueError(f"背景音乐入点 ({spec.in_sec}s) 超出曲目时长 ({raw_dur}s)")
    if spec.out_sec is not None and spec.out_sec > raw_dur:
        raise ValueError(f"背景音乐出点 ({spec.out_sec}s) 超出曲目时长 ({raw_dur}s)")

    # Normalize to persisted precision FIRST, then validate invariants on the final values.
    in_sec = round(spec.in_sec, 3)
    raw_out = spec.out_sec if spec.out_sec is not None else min(raw_dur, spec.in_sec + total_seconds)
    out_sec = round(raw_out, 3)
    volume_ratio = round(spec.volume_ratio, 3)
    fade_in_sec = round(spec.fade_in_sec, 3)
    fade_out_sec = round(spec.fade_out_sec, 3)
    seg_len = round(out_sec - in_sec, 3)

    if volume_ratio <= 0 or volume_ratio > 1.0:
        raise ValueError("背景音乐音量舍入后必须大于 0 且不超过 1.0")
    if in_sec < 0 or in_sec >= raw_dur:
        raise ValueError(f"背景音乐入点 ({in_sec}s) 舍入后超出曲目有效范围 ({raw_dur}s)")
    if out_sec <= in_sec or seg_len <= 0:
        raise ValueError("背景音乐片段舍入后长度必须大于 0 秒")
    if out_sec > raw_dur:
        raise ValueError(f"背景音乐出点 ({out_sec}s) 舍入后超出曲目时长 ({raw_dur}s)")
    if round(fade_in_sec + fade_out_sec, 3) > seg_len:
        raise ValueError("淡入与淡出时长之和不能超过使用片段时长")
    return {
        "track_id": entry["track_id"],
        "filename": entry["filename"],
        "sha256": entry["sha256"],
        "license": entry["license"],
        "source_url": entry["source_url"],
        "authorized": True,
        "duration_sec": raw_dur,
        "in_sec": in_sec,
        "out_sec": out_sec,
        "volume_ratio": volume_ratio,
        "fade_in_sec": fade_in_sec,
        "fade_out_sec": fade_out_sec,
        "mix_version": "bgm-intent-v1",
    }


def _options_payload() -> dict[str, Any]:
    return {
        "platforms": [
            {"value": "douyin", "label": "抖音"},
            {"value": "shipinhao", "label": "视频号"},
            {"value": "xiaohongshu", "label": "小红书"},
            {"value": "kuaishou", "label": "快手"},
            {"value": "bilibili", "label": "B站"},
            {"value": "other", "label": "其他"},
        ],
        "traffic_types": [
            {"value": "organic", "label": "自然流量"},
            {"value": "paid", "label": "投流"},
        ],
        "primary_metrics": [
            {"value": "completion_rate", "label": "完播率"},
            {"value": "engagement_rate", "label": "互动率"},
            {"value": "views", "label": "播放量"},
        ],
        "factors": [
            {"value": "hook", "label": "钩子旁白"},
            {"value": "opening_shot", "label": "开头画面"},
            {"value": "bgm", "label": "背景音乐"},
        ],
        "rule_version": RULE_VERSION,
        "import_enabled": import_enabled(),
        "insight_enabled": insight_enabled(),
        "bgm_catalog": load_bgm_catalog(),
    }


async def _project(db, pid: str, *, lock: bool = False, require_edit: bool = False):
    if not (edit_enabled() if require_edit else enabled()):
        raise LookupError("当前工作区未开放发布实验")
    stmt = select(store.WebProject).where(
        store.WebProject.id == pid,
        store.WebProject.workspace_id == context.current_workspace(),
    )
    project = (await db.execute(stmt.with_for_update() if lock else stmt)).scalar_one_or_none()
    if not project or is_commercial(project):
        raise LookupError("项目不存在")
    return project


def _is_simulated_order(order: SceneOrder | None) -> bool:
    return bool(order and (order.quote or {}).get("offline"))


def _frame_identity(shot: dict[str, Any], binding: dict[str, Any]) -> dict[str, Any]:
    src = shot.get("source") or {}
    if not src:
        return {"kind": "none"}
    if "frame" in src:
        fid = src["frame"]
        frame = (binding.get("frame") if isinstance(binding, dict) else None) or (shot.get("frames") or {}).get(fid)
        return {"kind": "frame", "sha256": frame.get("sha256") if isinstance(frame, dict) else None}
    if "shot" in src:
        return {"kind": "chain", "shot_id": src["shot"]}
    return {"kind": "other"}


async def _freeze_baseline(
    db,
    owner,
    branch: SceneBranch,
    rev: SceneRevision,
    report: dict[str, Any],
    assets: list[WebAsset],
    all_orders: list[SceneOrder],
) -> tuple[dict[str, Any], int | None, bool, dict[str, str]]:
    """Build immutable baseline R evidence snapshot from the selected revision and compose orders.

    Distinguishes selected_revision (rev.revision) from compose order's source_revision.
    Missing provenance is marked explicitly as None / unknown; never leaks draft values.
    """
    doc = rev.snapshot
    by_id = {a.id: a for a in assets}
    by_asset, _ = scene_compare._index_orders(all_orders)
    unavailable = set(report["unavailable_assets"])

    if not doc.get("final") or not doc.get("cut"):
        raise store.Conflict("所选修订缺少有效成片，无法作为实验基准 R")
    final_media = doc["final"]
    final_aid = final_media.get("asset_id")
    if not final_aid or final_aid not in by_id or final_aid in unavailable:
        raise store.Conflict("基准成片文件缺失、不属于本项目或内容校验失败")
    # Re-verify physical file on disk
    try:
        fpath = resolve_safe_asset_path(by_id[final_aid].rel_path)
        actual_final_sha = await asyncio.to_thread(_file_sha256, fpath)
    except (OSError, ValueError) as exc:
        raise store.Conflict("基准成片文件不可读取") from exc
    if actual_final_sha != final_media.get("sha256"):
        raise store.Conflict("基准成片内容摘要已变化，无法冻结")

    if not sg.cut_ready(doc, report) or "final" in report["planned"]:
        raise store.Conflict("基准成片存在过期项、待混音项或未就绪镜头，请先刷新合成后再发起实验")
    # Only block on errors affecting included content, its upstream dependencies, or final cut itself.
    owners, deps, _ = sg.validate(doc)
    needed = {owners[k] for s in sg.included(doc) for k in s["members"]}
    stack = list(needed)
    while stack:
        for parent in deps[stack.pop()] - needed:
            needed.add(parent)
            stack.append(parent)
    blocking_codes: set[str] = set()
    for err in report["errors"]:
        code = err.get("code")
        if code == "missing_final":
            blocking_codes.add(str(code))
        elif err.get("shot_id") in owners and owners[err["shot_id"]] in needed:
            blocking_codes.add(str(code))
        elif err.get("scene_id"):
            try:
                sc_obj = sg.find_scene(doc, err["scene_id"])
            except ValueError:
                sc_obj = None
            if sc_obj and any(owners[k] in needed for k in sc_obj["members"]):
                blocking_codes.add(str(code))
    if blocking_codes:
        raise store.Conflict("基准成片存在异常素材：" + "、".join(sorted(blocking_codes)))

    rev_cache: dict[tuple[str, int], dict] = {(branch.id, rev.revision): doc}

    async def load_origin_doc(bid: str, rev_num: int) -> dict | None:
        key = (bid, rev_num)
        if key not in rev_cache:
            ob = branch if bid == branch.id else await db.get(SceneBranch, bid)
            if not ob or ob.workspace_id != owner.workspace_id or ob.project_id != owner.id:
                return None
            orev = await store._revision(db, ob, rev_num)
            rev_cache[key] = orev.snapshot
        return rev_cache[key]

    compose_hit = by_asset.get(final_aid)
    compose_order: SceneOrder | None = None
    compose_origin_doc: dict[str, Any] | None = None
    source_revision: int | None = None
    transition: str | None = None
    compose_provenance: dict[str, Any]
    unknowns: list[dict[str, Any]] = []
    if compose_hit and (compose_hit[0].quote or {}).get("mode") in ("compose", "post"):
        candidate_order = compose_hit[0]
        if candidate_order.workspace_id == owner.workspace_id and candidate_order.project_id == owner.id:
            compose_order = candidate_order
            source_revision = compose_order.revision
            transition = (compose_order.quote or {}).get("transition")
            compose_origin_doc = await load_origin_doc(compose_order.branch_id, compose_order.revision)
            compose_provenance = {
                "source": "compose_order",
                "traced": compose_origin_doc is not None,
                "order_id": compose_order.id,
                "branch_id": compose_order.branch_id,
                "source_revision": source_revision,
                "selected_revision": rev.revision,
                "offline": bool((compose_order.quote or {}).get("offline")),
            }
            if compose_origin_doc is None:
                msg = "compose 订单来源修订缺失，实际旁白与合成配置无法确认"
                compose_provenance["reason"] = msg
                unknowns.append({"scope": "final", "field": "compose_origin_doc", "reason": msg})
        else:
            compose_provenance = {
                "source": "unknown",
                "traced": False,
                "order_id": None,
                "branch_id": branch.id,
                "source_revision": None,
                "selected_revision": rev.revision,
                "reason": "成片关联订单归属不匹配，拒绝引用",
            }
            unknowns.append({"scope": "final", "field": "source_revision", "reason": compose_provenance["reason"]})
            unknowns.append({"scope": "final", "field": "transition", "reason": "无有效 compose 订单回执，转场方式未知"})
    else:
        compose_provenance = {
            "source": "unknown",
            "traced": False,
            "order_id": None,
            "branch_id": branch.id,
            "source_revision": None,
            "selected_revision": rev.revision,
            "reason": "成片无 compose 订单回执，实际来源修订与转场未知",
        }
        unknowns.append({"scope": "final", "field": "source_revision", "reason": compose_provenance["reason"]})
        unknowns.append({"scope": "final", "field": "transition", "reason": "无 compose 订单回执，转场方式未知"})

    latest_subjects = subjects.latest_versions([{"id": pid} for pid in doc.get("subjects") or {}])
    is_simulated = _is_simulated_order(compose_order)

    # Trace shots strictly from generating orders; never leak draft narration/refs on untraced legacy takes.
    frozen_scenes: list[dict[str, Any]] = []
    frozen_shots: list[dict[str, Any]] = []
    total_seconds = 0
    for s in sg.included(doc):
        whole = s.get("whole")
        scene_mode = "whole_scene" if whole else "per_shot"
        scene_entry = {
            "scene_id": s["id"],
            "name": s["name"],
            "mode": scene_mode,
            "members": list(s["members"]),
            "boundaries_verified": False if whole else True,
            "estimated_boundaries": bool(whole),
            "whole_asset_id": whole["assets"][0]["asset_id"] if whole else None,
            "whole_sha256": whole["assets"][0]["sha256"] if whole else None,
        }
        frozen_scenes.append(scene_entry)

        whole_origin_doc = None
        whole_order = None
        if whole:
            waid = whole["assets"][0]["asset_id"]
            whit = by_asset.get(waid)
            if whit:
                whole_order = whit[0]
                is_simulated = is_simulated or _is_simulated_order(whole_order)
                whole_origin_doc = await load_origin_doc(whole_order.branch_id, whole_order.revision)

        for idx, k in enumerate(s["members"]):
            shot = doc["shots"][k]
            total_seconds += int(shot["seconds"])
            take = sg._take(shot)
            binding_val = sg.binding(doc, k) if not (whole and idx > 0) else {"whole_internal": True}
            shot_unknowns: list[str] = []

            if whole:
                w_in = (whole.get("inputs") or {}).get(k, {})
                o_shot = (whole_origin_doc or {}).get("shots", {}).get(k)
                if whole_order and o_shot:
                    visual = w_in.get("visual", o_shot["visual"])
                    narration = o_shot["narration"]
                    refs = list(o_shot.get("refs") or [])
                    subj_map = dict(w_in.get("subjects") or {})
                    src_binding = whole.get("source") if idx == 0 else {"whole_internal": True}
                    prov = {
                        "source": "whole_scene_order",
                        "traced": True,
                        "order_id": whole_order.id,
                        "branch_id": whole_order.branch_id,
                        "source_revision": whole_order.revision,
                    }
                else:
                    visual = w_in.get("visual")
                    if visual is None:
                        shot_unknowns.append("visual")
                    narration = None
                    shot_unknowns.append("narration")
                    refs = sorted((w_in.get("subjects") or {}).keys()) if w_in.get("subjects") is not None else None
                    if refs is None:
                        shot_unknowns.append("refs")
                    subj_map = dict(w_in.get("subjects") or {})
                    src_binding = whole.get("source") if idx == 0 else {"whole_internal": True}
                    prov = {
                        "source": "legacy_untraced_whole",
                        "traced": False,
                        "reason": "整场素材无生成订单回执，原始旁白及未记录字段无法确认",
                    }
                media = whole["assets"][0]
                model = whole.get("model")
                if isinstance(model, str) and (model.startswith("offline") or model.startswith("seed-mock")):
                    is_simulated = True
                take_source = o_shot.get("source") if o_shot else (shot.get("source") if idx == 0 else {})
            else:
                media = take.get("media") if take else None
                aid = media.get("asset_id") if media else None
                take_hit = by_asset.get(aid) if aid else None
                model = take.get("model") if take else None
                if isinstance(model, str) and (model.startswith("offline") or model.startswith("seed-mock")):
                    is_simulated = True
                if take_hit:
                    to = take_hit[0]
                    is_simulated = is_simulated or _is_simulated_order(to)
                    t_origin = await load_origin_doc(to.branch_id, to.revision)
                    t_shot = (t_origin or {}).get("shots", {}).get(k)
                    if t_shot:
                        visual = t_shot["visual"]
                        narration = t_shot["narration"]
                        refs = list(t_shot.get("refs") or [])
                        subj_map = dict(take.get("subjects") or {}) if take else {}
                        src_binding = take.get("used_source") if take else {}
                        take_source = t_shot.get("source") or {}
                        prov = {
                            "source": "take_order",
                            "traced": True,
                            "order_id": to.id,
                            "branch_id": to.branch_id,
                            "source_revision": to.revision,
                        }
                    else:
                        visual = None
                        narration = None
                        refs = None
                        shot_unknowns.extend(["visual", "narration", "refs"])
                        subj_map = dict(take.get("subjects") or {}) if take else {}
                        src_binding = take.get("used_source") if take else {}
                        take_source = take.get("source") or {} if take else {}
                        prov = {
                            "source": "order_revision_missing",
                            "traced": False,
                            "order_id": to.id,
                            "reason": "生成订单来源修订缺失，无法回溯原始输入",
                        }
                else:
                    draft_hash = graph.script_version({"scene_summary": shot["visual"]})
                    matches_script = bool(take and take.get("script") and take.get("script") == draft_hash)
                    visual = shot["visual"] if matches_script else None
                    if visual is None:
                        shot_unknowns.append("visual")
                    # Never leak draft narration onto an untraced legacy take!
                    narration = None
                    shot_unknowns.append("narration")
                    refs = sorted(take["subjects"].keys()) if take and isinstance(take.get("subjects"), dict) else None
                    if refs is None:
                        shot_unknowns.append("refs")
                    subj_map = dict(take.get("subjects") or {}) if take else {}
                    src_binding = take.get("used_source") if take else {}
                    take_source = take.get("source") or {} if take else {}
                    prov = {
                        "source": "legacy_untraced",
                        "traced": False,
                        "reason": "旧素材无生成订单回执，原始旁白及未记录字段无法确认",
                    }

            # Trace actual narration strictly from the compose order's immutable snapshot (never from older video takes or live drafts).
            compose_shot = (compose_origin_doc or {}).get("shots", {}).get(k) if compose_order else None
            if compose_shot is not None:
                narration = compose_shot.get("narration")
                narration_prov = {
                    "source": "compose_order",
                    "traced": True,
                    "order_id": compose_order.id,
                    "branch_id": compose_order.branch_id,
                    "source_revision": compose_order.revision,
                }
                if "narration" in shot_unknowns:
                    shot_unknowns.remove("narration")
            else:
                narration = None
                narration_prov = {
                    "source": "unknown",
                    "traced": False,
                    "reason": "无 compose 订单回执或快照缺该镜头，实际合成旁白未知",
                }
                if "narration" not in shot_unknowns:
                    shot_unknowns.append("narration")

            for uf in shot_unknowns:
                reason = narration_prov.get("reason") if uf == "narration" else prov.get("reason", "缺少证据")
                unknowns.append({"scope": f"shot:{k}", "field": uf, "reason": reason})

            frozen_shots.append(
                {
                    "shot_id": k,
                    "clip_no": shot["clip_no"],
                    "scene_id": s["id"],
                    "scene_name": s["name"],
                    "scene_mode": scene_mode,
                    "seconds": shot["seconds"],
                    "visual": visual,
                    "narration": narration,
                    "narration_provenance": narration_prov,
                    "refs": refs,
                    "subject_versions": subj_map,
                    "selected_take": shot["selected"],
                    "asset_id": media.get("asset_id") if media else None,
                    "asset_sha256": media.get("sha256") if media else None,
                    "tail_sha256": media.get("tail") if media else None,
                    "model": model,
                    "source": take_source,
                    "source_identity": _frame_identity({**shot, "source": take_source}, src_binding),
                    "binding": src_binding,
                    "provenance": prov,
                    "unknown_fields": shot_unknowns,
                }
            )

    baseline = {
        "branch_id": branch.id,
        "branch_name": branch.name,
        "selected_revision": rev.revision,
        "source_revision": source_revision,
        "final": {
            "asset_id": final_aid,
            "sha256": actual_final_sha,
            "transition": transition,
            "voice": (compose_origin_doc or {}).get("voice", doc.get("voice") or "") if compose_origin_doc else None,
            "bgm": deepcopy((compose_origin_doc or {}).get("bgm")) if compose_origin_doc else None,
            "total_seconds": total_seconds,
            "provenance": compose_provenance,
        },
        "subjects": dict(doc.get("subjects") or {}),
        "latest_subject_versions": dict(latest_subjects),
        "scenes": frozen_scenes,
        "shots": frozen_shots,
        "unknowns": unknowns,
        "has_unknowns": bool(unknowns),
        "is_simulated": is_simulated,
        "snapshot_hash": rev.projection["hash"],
    }
    return baseline, source_revision, is_simulated, latest_subjects


def _build_variant_plan(
    doc: dict[str, Any],
    baseline: dict[str, Any],
    latest_subjects: dict[str, str],
    spec: VariantSpec,
    bgm_catalog: list[dict[str, Any]],
    unavailable_assets: set[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply a single variant change to a copy of doc and compute its exact tree diff.

    Returns (public_variant_dict, modified_doc_snapshot).
    """
    draft = deepcopy(doc)
    missing = set(unavailable_assets or ())
    included_scenes = sg.included(draft)
    included_shot_ids = {k for s in included_scenes for k in s["members"]}
    total_seconds = sum(draft["shots"][k]["seconds"] for k in included_shot_ids)

    intentional: list[dict[str, Any]] = []
    input_diffs: list[dict[str, Any]] = []
    cascade_redos: list[dict[str, Any]] = []
    reused_items: list[dict[str, Any]] = []
    pending_outputs: list[dict[str, Any]] = []
    bgm_intent: dict[str, Any] | None = None
    title = (spec.title or "").strip()

    if spec.factor == "hook":
        sid = spec.shot_id
        if sid not in included_shot_ids:
            raise ValueError(f"变体 {spec.label} 指定的镜头 {sid} 不在当前基准成片中")
        shot = draft["shots"][sid]
        new_text = spec.narration.strip()
        max_chars = shot["seconds"] * get_settings().narration_chars_per_sec
        if len(new_text) > max_chars:
            raise ValueError(
                f"变体 {spec.label} 旁白超出镜头 {shot['clip_no']} 时长上限"
                f"（{len(new_text)} 字 > 约 {int(max_chars)} 字/{shot['seconds']}s）"
            )
        shot_meta = next((x for x in baseline["shots"] if x["shot_id"] == sid), None)
        traced_narration = bool(
            shot_meta
            and (shot_meta.get("narration_provenance") or {}).get("traced")
            and shot_meta["narration"] is not None
        )
        old_text = shot_meta["narration"] if traced_narration else shot["narration"]
        if new_text == old_text.strip():
            raise ValueError(f"变体 {spec.label} 的旁白与基准 R 相同，未产生实际改动")
        scene_obj = next(s for s in included_scenes if sid in s["members"])
        shot["narration"] = new_text
        if not title:
            title = f"钩子旁白 · 镜 {shot['clip_no']}"
        intentional.append(
            {
                "kind": "hook_narration",
                "shot_id": sid,
                "clip_no": shot["clip_no"],
                "scene_id": scene_obj["id"],
                "field": "narration",
                "before": shot_meta["narration"] if traced_narration else None,
                "before_provenance": "compose_order" if traced_narration else "unknown",
                "after": new_text,
                "after_hash": fingerprint({"narration": new_text}),
            }
        )
        input_diffs.append(
            {
                "node": f"shot:{sid}",
                "field": "narration",
                "kind": "voice_and_captions",
                "before_hash": fingerprint({"narration": shot_meta["narration"]}) if traced_narration else None,
                "after_hash": fingerprint({"narration": new_text}),
            }
        )
        # Reused video units: whole-scene single file is listed ONCE with members & estimated_boundaries.
        for s in included_scenes:
            if s["whole"]:
                media = s["whole"]["assets"][0]
                reused_items.append(
                    {
                        "kind": "whole_scene_video",
                        "node": f"scene:{s['id']}",
                        "scene_id": s["id"],
                        "scene_name": s["name"],
                        "members": list(s["members"]),
                        "estimated_boundaries": True,
                        "asset_id": media.get("asset_id") if media else None,
                        "sha256": media.get("sha256") if media else None,
                    }
                )
            else:
                for k in s["members"]:
                    sh = draft["shots"][k]
                    take = sg._take(sh)
                    media = (take or {}).get("media")
                    reused_items.append(
                        {
                            "kind": "video",
                            "node": f"shot:{k}",
                            "shot_id": k,
                            "clip_no": sh["clip_no"],
                            "asset_id": media.get("asset_id") if media else None,
                            "sha256": media.get("sha256") if media else None,
                        }
                    )
        for pid, ver in sorted(draft.get("subjects", {}).items()):
            reused_items.append({"kind": "subject", "subject_id": pid, "version": ver})
        if draft.get("bgm"):
            reused_items.append({"kind": "bgm", "filename": draft["bgm"].get("filename"), "sha256": draft["bgm"].get("sha256")})
        pending_outputs.extend(
            [
                {"node": f"voice:{sid}", "kind": "voice", "label": f"镜 {shot['clip_no']} 配音"},
                {"node": f"captions:{sid}", "kind": "captions", "label": f"镜 {shot['clip_no']} 字幕"},
                {"node": "audio:mix", "kind": "mix", "label": "音频混音"},
                {"node": "final", "kind": "compose", "label": "最终合成"},
            ]
        )

    render_paths: dict[str, dict[str, Any]] | None = None
    if spec.factor == "opening_shot":
        sid = spec.shot_id
        if sid not in included_shot_ids:
            raise ValueError(f"变体 {spec.label} 指定的镜头 {sid} 不在当前基准成片中")
        shot = draft["shots"][sid]
        new_visual = spec.visual.strip()
        old_visual = shot["visual"]
        shot_meta = next((x for x in baseline["shots"] if x["shot_id"] == sid), None)
        traced_visual = bool(shot_meta and shot_meta["visual"] is not None)
        if new_visual == old_visual.strip():
            raise ValueError(f"变体 {spec.label} 的画面描述与基准 R 相同，未产生实际改动")
        scene_obj = next(s for s in included_scenes if sid in s["members"])
        shot["visual"] = new_visual
        if not title:
            title = f"开头画面 · 镜 {shot['clip_no']}"
        intentional.append(
            {
                "kind": "opening_visual",
                "shot_id": sid,
                "clip_no": shot["clip_no"],
                "scene_id": scene_obj["id"],
                "field": "visual",
                "before": shot_meta["visual"] if traced_visual else None,
                "before_provenance": shot_meta["provenance"]["source"] if traced_visual and shot_meta else "unknown",
                "after": new_visual,
                "after_hash": fingerprint({"visual": new_visual}),
            }
        )
        input_diffs.append(
            {
                "node": f"shot:{sid}",
                "field": "visual",
                "kind": "script",
                "before_hash": fingerprint({"visual": old_visual}),
                "after_hash": fingerprint({"visual": new_visual}),
            }
        )
        report_v = sg.analyze(draft, latest_subjects, missing)
        report_v_ctx = {**report_v, "latest": latest_subjects, "unavailable_assets": sorted(missing)}
        direct_nodes = set(report_v["direct"].keys())
        planned_map = report_v["planned"]
        effective_draft = draft
        effective_report = report_v
        fallback_active = False
        fallback_redo_shots: set[str] = set()
        handled_fallback_shots: set[str] = set()

        def _check_whole_scene(
            sc: dict[str, Any], eff_doc: dict[str, Any], eff_rep: dict[str, Any]
        ) -> dict[str, Any]:
            eff_ctx = {**eff_rep, "latest": latest_subjects, "unavailable_assets": sorted(missing)}
            mat_err = budget.check_scene_material_availability(eff_doc, sc, eff_ctx)
            if mat_err:
                return {"available": False, "reason": mat_err}
            members = sc["members"]
            if not 2 <= len(members) <= 6:
                return {"available": False, "reason": "整场只支持 2–6 镜"}
            total = sum(eff_doc["shots"][k]["seconds"] for k in members)
            if not 3 <= total <= 15:
                return {"available": False, "reason": "整场时长须为 3–15 秒"}
            if any(
                eff_doc["shots"][k]["source"] and eff_doc["shots"][k]["source"].get("shot") != members[i - 1]
                for i, k in enumerate(members)
                if i
            ):
                return {"available": False, "reason": "中间镜头指定了独立首帧或其他上游"}
            try:
                parts = tuple(
                    Shot(shot_id=k, seconds=eff_doc["shots"][k]["seconds"], visual=eff_doc["shots"][k]["visual"])
                    for k in members
                )
                encode_shots(parts)
            except Exception as exc:
                return {"available": False, "reason": str(exc)}
            return {"available": True, "reason": None}

        def _check_per_shot(
            sc: dict[str, Any], members: list[str], eff_doc: dict[str, Any], eff_rep: dict[str, Any]
        ) -> dict[str, Any]:
            eff_ctx = {**eff_rep, "latest": latest_subjects, "unavailable_assets": sorted(missing)}
            mat_err = budget.check_scene_material_availability(eff_doc, sc, eff_ctx)
            if mat_err:
                return {"available": False, "reason": mat_err}
            for k in members:
                item = eff_doc["shots"][k]
                if not item["visual"].strip():
                    return {"available": False, "reason": f"镜 {item['clip_no']} 画面描述为空"}
                if type(item["seconds"]) is not int or not 3 <= item["seconds"] <= 15:
                    return {"available": False, "reason": f"镜 {item['clip_no']} 逐镜时长须为 3–15 整秒"}
            return {"available": True, "reason": None}

        # Whole-scene cannot be sliced per shot — validate whole_scene & per_shot paths using the same helper as quotes!
        if scene_obj["whole"]:
            whole_node = f"scene:{scene_obj['id']}"
            whole_check = _check_whole_scene(scene_obj, draft, report_v)
            ps_draft = deepcopy(draft)
            ps_scene = sg.find_scene(ps_draft, scene_obj["id"])
            ps_scene["whole"] = None
            ps_report = sg.analyze(ps_draft, latest_subjects, missing)
            per_shot_check = _check_per_shot(ps_scene, ps_scene["members"], ps_draft, ps_report)
            render_paths = {"whole_scene": whole_check, "per_shot": per_shot_check}
            if not whole_check["available"] and not per_shot_check["available"]:
                raise ValueError(
                    f"变体 {spec.label} 无可执行重做路径（整场：{whole_check['reason']}；逐镜：{per_shot_check['reason']}）"
                )
            if whole_check["available"]:
                cascade_redos.append(
                    {
                        "node": whole_node,
                        "scene_id": scene_obj["id"],
                        "affected_shots": list(scene_obj["members"]),
                        "reason": "whole_scene_full_redo",
                        "estimated_boundaries": True,
                        "message": "整场单文件无法单独裁取首镜，须重做整场或改用逐镜分支",
                    }
                )
                pending_outputs.append(
                    {
                        "node": whole_node,
                        "kind": "whole_scene_video",
                        "label": f"{scene_obj['name']} 整场视频重做（含 {len(scene_obj['members'])} 镜）",
                        "estimated_boundaries": True,
                    }
                )
            else:
                # Reuse ps_draft / ps_report matching scene_budget._steps identically!
                fallback_active = True
                effective_draft = ps_draft
                effective_report = ps_report
                direct_nodes = set(effective_report["direct"].keys())
                planned_map = effective_report["planned"]
                cascade_redos.append(
                    {
                        "node": whole_node,
                        "scene_id": scene_obj["id"],
                        "affected_shots": list(scene_obj["members"]),
                        "reason": "whole_scene_unavailable_fallback_per_shot",
                        "estimated_boundaries": True,
                        "message": f"整场路径不可用（{whole_check['reason']}），须改走逐镜方案重做",
                    }
                )
                for k in scene_obj["members"]:
                    k_shot = effective_draft["shots"][k]
                    k_node = f"shot:{k}"
                    take_k = sg._take(k_shot)
                    take_ok = bool(take_k and take_k.get("media") and take_k["media"]["asset_id"] not in missing)
                    redo_k = (k_node in planned_map) or (not take_ok)
                    handled_fallback_shots.add(k_node)
                    if redo_k:
                        fallback_redo_shots.add(k)
                        if k == sid:
                            pending_outputs.append(
                                {
                                    "node": k_node,
                                    "kind": "shot_video",
                                    "label": f"镜 {k_shot['clip_no']} 改走逐镜重拍（整场不可用）",
                                }
                            )
                        else:
                            reason_code = "chain_tail_dependency" if "chain" in planned_map.get(k_node, []) else "missing_per_shot_take"
                            msg = (
                                f"镜 {k_shot['clip_no']} 依赖上游尾帧，回退逐镜后需连带重做"
                                if reason_code == "chain_tail_dependency"
                                else f"镜 {k_shot['clip_no']} 缺少有效逐镜旧片，回退逐镜后需重拍"
                            )
                            cascade_redos.append(
                                {
                                    "node": k_node,
                                    "shot_id": k,
                                    "clip_no": k_shot["clip_no"],
                                    "reason": reason_code,
                                    "estimated_boundaries": False,
                                    "message": msg,
                                }
                            )
                            pending_outputs.append(
                                {
                                    "node": k_node,
                                    "kind": "shot_video",
                                    "label": f"镜 {k_shot['clip_no']} 连带重拍（逐镜回退）",
                                }
                            )
        else:
            per_shot_check = _check_per_shot(scene_obj, [sid], draft, report_v)
            render_paths = {"per_shot": per_shot_check}
            if not per_shot_check["available"]:
                raise ValueError(f"变体 {spec.label} 逐镜路径不可用：{per_shot_check['reason']}")
            pending_outputs.append(
                {
                    "node": f"shot:{sid}",
                    "kind": "shot_video",
                    "label": f"镜 {shot['clip_no']} 视频重拍与检查",
                }
            )

        # Restrict cascade & pending outputs strictly to included scenes and their upstream dependencies!
        eff_owners, eff_deps, _ = sg.validate(effective_draft)
        needed_owners = {eff_owners[k] for sc in sg.included(effective_draft) for k in sc["members"]}
        stack = list(needed_owners)
        while stack:
            for parent in eff_deps[stack.pop()] - needed_owners:
                needed_owners.add(parent)
                stack.append(parent)

        # Propagated downstream dependencies (tail-frame chains into included scenes and their required parents!)
        checked_downstream_scenes: set[str] = set()
        downstream_fallback_scenes: set[str] = set()
        downstream_fallback_redos: dict[str, set[str]] = {}
        for node, reasons in sorted(planned_map.items()):
            if node == "final":
                continue
            if node not in needed_owners:
                continue
            if node in handled_fallback_shots:
                continue
            if node == f"shot:{sid}" and not scene_obj["whole"]:
                continue
            if scene_obj["whole"] and not fallback_active and node == f"scene:{scene_obj['id']}":
                continue
            if node in direct_nodes and "chain" not in reasons:
                continue
            target_id = node.split(":", 1)[1]
            if node.startswith("shot:"):
                tshot = effective_draft["shots"].get(target_id)
                tscene = next((s for s in effective_draft["scenes"] if target_id in s["members"]), None)
                if tscene and tscene["id"] not in checked_downstream_scenes:
                    checked_downstream_scenes.add(tscene["id"])
                    ps_check = _check_per_shot(tscene, tscene["members"], effective_draft, effective_report)
                    if not ps_check["available"]:
                        raise ValueError(
                            f"变体 {spec.label} 连带场景「{tscene['name']}」逐镜路径不可用：{ps_check['reason']}"
                        )
                cascade_redos.append(
                    {
                        "node": node,
                        "shot_id": target_id,
                        "clip_no": tshot["clip_no"] if tshot else None,
                        "reason": "chain_tail_dependency",
                        "estimated_boundaries": False,
                        "message": f"镜 {tshot['clip_no'] if tshot else target_id} 依赖上游尾帧，需连带重做",
                    }
                )
                pending_outputs.append(
                    {
                        "node": node,
                        "kind": "shot_video",
                        "label": f"镜 {tshot['clip_no'] if tshot else target_id} 连带重拍（尾帧依赖）",
                    }
                )
            elif node.startswith("scene:"):
                tscene = next((s for s in effective_draft["scenes"] if s["id"] == target_id), None)
                if tscene and tscene["id"] not in checked_downstream_scenes:
                    checked_downstream_scenes.add(tscene["id"])
                    if tscene["whole"]:
                        dw_check = _check_whole_scene(tscene, effective_draft, effective_report)
                        ps_tdraft = deepcopy(effective_draft)
                        ps_tscene = sg.find_scene(ps_tdraft, tscene["id"])
                        ps_tscene["whole"] = None
                        ps_treport = sg.analyze(ps_tdraft, latest_subjects, missing)
                        dp_check = _check_per_shot(ps_tscene, ps_tscene["members"], ps_tdraft, ps_treport)
                        if not dw_check["available"] and not dp_check["available"]:
                            raise ValueError(
                                f"变体 {spec.label} 连带场景「{tscene['name']}」无可执行重做路径"
                                f"（整场：{dw_check['reason']}；逐镜：{dp_check['reason']}）"
                            )
                        if not dw_check["available"] and dp_check["available"]:
                            downstream_fallback_scenes.add(tscene["id"])
                            redo_set: set[str] = set()
                            cascade_redos.append(
                                {
                                    "node": node,
                                    "scene_id": target_id,
                                    "affected_shots": list(tscene["members"]),
                                    "reason": "whole_scene_unavailable_fallback_per_shot",
                                    "estimated_boundaries": True,
                                    "message": f"{tscene['name']} 整场路径不可用（{dw_check['reason']}），须改走逐镜方案连带重做",
                                }
                            )
                            for k in tscene["members"]:
                                k_shot = ps_tdraft["shots"][k]
                                k_node = f"shot:{k}"
                                take_k = sg._take(k_shot)
                                take_ok = bool(
                                    take_k and take_k.get("media") and take_k["media"]["asset_id"] not in missing
                                )
                                if (k_node in ps_treport["planned"]) or (not take_ok):
                                    redo_set.add(k)
                                    cascade_redos.append(
                                        {
                                            "node": k_node,
                                            "shot_id": k,
                                            "clip_no": k_shot["clip_no"],
                                            "reason": "chain_tail_dependency",
                                            "estimated_boundaries": False,
                                            "message": f"镜 {k_shot['clip_no']} 回退逐镜后需连带重做",
                                        }
                                    )
                                    pending_outputs.append(
                                        {
                                            "node": k_node,
                                            "kind": "shot_video",
                                            "label": f"镜 {k_shot['clip_no']} 连带重拍（逐镜回退）",
                                        }
                                    )
                            downstream_fallback_redos[tscene["id"]] = redo_set
                            continue
                    else:
                        dp_check = _check_per_shot(tscene, tscene["members"], effective_draft, effective_report)
                        if not dp_check["available"]:
                            raise ValueError(
                                f"变体 {spec.label} 连带场景「{tscene['name']}」逐镜路径不可用：{dp_check['reason']}"
                            )
                cascade_redos.append(
                    {
                        "node": node,
                        "scene_id": target_id,
                        "affected_shots": list(tscene["members"]) if tscene else [],
                        "reason": "chain_tail_dependency",
                        "estimated_boundaries": bool(tscene and tscene["whole"]),
                        "message": f"{tscene['name'] if tscene else target_id} 依赖上游尾帧，需连带重做",
                    }
                )
                pending_outputs.append(
                    {
                        "node": node,
                        "kind": "whole_scene_video" if (tscene and tscene["whole"]) else "scene_video",
                        "label": f"{tscene['name'] if tscene else target_id} 连带重做（尾帧依赖）",
                    }
                )

        # Track what IS reused (whole-scene listed ONCE, independent shots, frames, subjects, narration/captions)
        redo_nodes = set(planned_map.keys())
        for s in sg.included(effective_draft):
            snode = f"scene:{s['id']}"
            is_fb_scene = (fallback_active and s["id"] == scene_obj["id"]) or (s["id"] in downstream_fallback_scenes)
            if s["whole"] and not is_fb_scene:
                if snode not in redo_nodes:
                    media = s["whole"]["assets"][0]
                    reused_items.append(
                        {
                            "kind": "whole_scene_video",
                            "node": snode,
                            "scene_id": s["id"],
                            "scene_name": s["name"],
                            "members": list(s["members"]),
                            "estimated_boundaries": True,
                            "asset_id": media.get("asset_id") if media else None,
                            "sha256": media.get("sha256") if media else None,
                        }
                    )
                for k in s["members"]:
                    sh = effective_draft["shots"][k]
                    if sh["source"].get("frame"):
                        fid = sh["source"]["frame"]
                        fmedia = sh["frames"].get(fid)
                        reused_items.append(
                            {
                                "kind": "frame",
                                "shot_id": k,
                                "clip_no": sh["clip_no"],
                                "asset_id": fmedia.get("asset_id") if fmedia else fid,
                                "sha256": fmedia.get("sha256") if fmedia else None,
                            }
                        )
            else:
                for k in s["members"]:
                    sh = effective_draft["shots"][k]
                    unit = f"shot:{k}"
                    take = sg._take(sh)
                    media = (take or {}).get("media")
                    media_ok = bool(media and media.get("asset_id") not in missing)
                    if fallback_active and s["id"] == scene_obj["id"]:
                        is_reused = k not in fallback_redo_shots and media_ok
                    elif s["id"] in downstream_fallback_scenes:
                        is_reused = k not in downstream_fallback_redos.get(s["id"], set()) and media_ok
                    else:
                        is_reused = unit not in redo_nodes and media_ok
                    if is_reused:
                        reused_items.append(
                            {
                                "kind": "video",
                                "node": unit,
                                "shot_id": k,
                                "clip_no": sh["clip_no"],
                                "asset_id": media.get("asset_id"),
                                "sha256": media.get("sha256"),
                            }
                        )
                    if sh["source"].get("frame"):
                        fid = sh["source"]["frame"]
                        fmedia = sh["frames"].get(fid)
                        reused_items.append(
                            {
                                "kind": "frame",
                                "shot_id": k,
                                "clip_no": sh["clip_no"],
                                "asset_id": fmedia.get("asset_id") if fmedia else fid,
                                "sha256": fmedia.get("sha256") if fmedia else None,
                            }
                        )
        for pid, ver in sorted(draft.get("subjects", {}).items()):
            reused_items.append({"kind": "subject", "subject_id": pid, "version": ver})
        reused_items.append({"kind": "voice_and_captions", "label": "原旁白音轨与未变字幕"})
        if draft.get("bgm"):
            reused_items.append({"kind": "bgm", "filename": draft["bgm"].get("filename"), "sha256": draft["bgm"].get("sha256")})
        pending_outputs.append({"node": "final", "kind": "compose", "label": "最终合成"})

    elif spec.factor == "bgm":
        bgm_intent = _resolve_bgm(spec.bgm, float(total_seconds), bgm_catalog)
        old_bgm = draft.get("bgm")
        if old_bgm and fingerprint(old_bgm) == fingerprint(bgm_intent):
            raise ValueError(f"变体 {spec.label} 的背景音乐配置与基准 R 相同，未产生实际改动")
        draft["bgm"] = deepcopy(bgm_intent)
        if not title:
            title = f"背景音乐 · {bgm_intent['track_id']}"
        intentional.append(
            {
                "kind": "bgm_change",
                "field": "bgm",
                "before": old_bgm,
                "after": bgm_intent,
                "after_hash": fingerprint(bgm_intent),
            }
        )
        input_diffs.append(
            {
                "node": "audio:bgm",
                "field": "bgm",
                "kind": "bgm",
                "before_hash": fingerprint(old_bgm) if old_bgm else None,
                "after_hash": fingerprint(bgm_intent),
            }
        )
        for s in included_scenes:
            if s["whole"]:
                media = s["whole"]["assets"][0]
                reused_items.append(
                    {
                        "kind": "whole_scene_video",
                        "node": f"scene:{s['id']}",
                        "scene_id": s["id"],
                        "scene_name": s["name"],
                        "members": list(s["members"]),
                        "estimated_boundaries": True,
                        "asset_id": media.get("asset_id") if media else None,
                        "sha256": media.get("sha256") if media else None,
                    }
                )
            else:
                for k in s["members"]:
                    sh = draft["shots"][k]
                    take = sg._take(sh)
                    media = (take or {}).get("media")
                    reused_items.append(
                        {
                            "kind": "video",
                            "node": f"shot:{k}",
                            "shot_id": k,
                            "clip_no": sh["clip_no"],
                            "asset_id": media.get("asset_id") if media else None,
                            "sha256": media.get("sha256") if media else None,
                        }
                    )
        for pid, ver in sorted(draft.get("subjects", {}).items()):
            reused_items.append({"kind": "subject", "subject_id": pid, "version": ver})
        reused_items.append({"kind": "voice_and_captions", "label": "原旁白干声与字幕"})
        pending_outputs.extend(
            [
                {"node": "audio:bgm", "kind": "bgm", "label": f"背景音乐：{bgm_intent['filename']}"},
                {"node": "audio:mix", "kind": "mix", "label": "音频混音（不重做视频/配音）"},
                {"node": "final", "kind": "compose", "label": "最终合成"},
            ]
        )

    diff_hash = fingerprint(
        {
            "factor": spec.factor,
            "intentional_changes": intentional,
            "input_diffs": input_diffs,
            "cascade_redos": cascade_redos,
            "bgm_intent": bgm_intent,
        }
    )
    variant = {
        "label": spec.label,
        "is_control": False,
        "factor": spec.factor,
        "factor_label": FACTOR_LABELS[spec.factor],
        "title": title,
        "intentional_changes": intentional,
        "input_diffs": input_diffs,
        "cascade_redos": cascade_redos,
        "reused_items": reused_items,
        "pending_outputs": pending_outputs,
        "bgm_intent": bgm_intent,
        "render_paths": render_paths,
        "diff_hash": diff_hash,
        "status": "draft",
        "branch_id": None,
        "branch_revision": 1,
    }
    return variant, draft


async def _compute_preview(db, owner, req: PreviewRequest):
    branch = await store._branch(db, owner.id, req.parent_branch_id)
    if branch.archived:
        raise store.Conflict("基准分支已归档，请先恢复后再发起实验")
    blocking_order = (
        await db.execute(
            select(SceneOrder.id, SceneOrder.status)
            .filter_by(workspace_id=owner.workspace_id, project_id=owner.id, branch_id=branch.id)
            .where(SceneOrder.status.in_(("queued", "running", "pending", "unverified")))
            .limit(1)
        )
    ).first()
    if blocking_order:
        raise store.Conflict(f"基准分支有未结或待核实订单（{blocking_order.status}），暂不能发起实验")
    rev = await store._revision(db, branch, req.parent_revision)
    assets = await store._assets(db, owner.id)
    report = await store._view(db, branch, rev)
    all_orders = (
        await db.execute(
            select(SceneOrder).filter_by(workspace_id=owner.workspace_id, project_id=owner.id)
        )
    ).scalars().all()

    baseline, source_revision, is_simulated, latest_subjects = await _freeze_baseline(
        db, owner, branch, rev, report, assets, all_orders
    )
    bgm_catalog = load_bgm_catalog()

    ordered_specs = sorted(req.variants, key=lambda v: v.label)
    variants: list[dict[str, Any]] = []
    drafts: dict[str, dict[str, Any]] = {}
    seen_diffs: dict[str, str] = {}
    for spec in ordered_specs:
        v, draft_doc = _build_variant_plan(
            rev.snapshot, baseline, latest_subjects, spec, bgm_catalog, set(report["unavailable_assets"])
        )
        if v["diff_hash"] in seen_diffs:
            raise ValueError(f"变体 {spec.label} 与变体 {seen_diffs[v['diff_hash']]} 方案完全相同，请调整差异因素")
        seen_diffs[v["diff_hash"]] = spec.label
        variants.append(v)
        drafts[spec.label] = draft_doc

    control_variant = {
        "label": "R",
        "is_control": True,
        "factor": "control",
        "factor_label": FACTOR_LABELS["control"],
        "title": f"原片对照 · {branch.name} r{rev.revision}",
        "intentional_changes": [],
        "input_diffs": [],
        "cascade_redos": [],
        "reused_items": [
            {
                "kind": "final",
                "asset_id": baseline["final"]["asset_id"],
                "sha256": baseline["final"]["sha256"],
                "label": "保留原片，不重复生成",
            }
        ],
        "pending_outputs": [],
        "bgm_intent": baseline["final"].get("bgm"),
        "diff_hash": fingerprint({"control": baseline["final"]["sha256"]}),
        "status": "ready",
        "branch_id": branch.id,
        "branch_revision": rev.revision,
    }

    digest_payload = {
        "workspace_id": owner.workspace_id,
        "project_id": owner.id,
        "parent_branch_id": branch.id,
        "parent_branch_name": branch.name,
        "control_title": control_variant["title"],
        "parent_revision": rev.revision,
        "parent_head": branch.head,
        "source_revision": source_revision,
        "final_asset_id": baseline["final"]["asset_id"],
        "final_sha256": baseline["final"]["sha256"],
        "latest_subjects": latest_subjects,
        "unavailable_assets": report["unavailable_assets"],
        "platform": req.platform,
        "account": req.account.strip(),
        "traffic_type": req.traffic_type,
        "window_hours": req.window_hours,
        "primary_metric": req.primary_metric,
        "rule_version": RULE_VERSION,
        "name": req.name.strip(),
        "variants_digest": [
            {"label": v["label"], "factor": v["factor"], "title": v["title"], "diff_hash": v["diff_hash"]}
            for v in variants
        ],
        "is_simulated": is_simulated,
    }
    preview_hash = fingerprint(digest_payload)

    preview_body = {
        "name": req.name.strip(),
        "parent_branch_id": branch.id,
        "parent_branch_name": branch.name,
        "control_title": control_variant["title"],
        "parent_revision": rev.revision,
        "source_revision": source_revision,
        "platform": req.platform,
        "account": req.account.strip(),
        "traffic_type": req.traffic_type,
        "window_hours": req.window_hours,
        "primary_metric": req.primary_metric,
        "rule_version": RULE_VERSION,
        "is_simulated": is_simulated,
        "baseline": baseline,
        "control": control_variant,
        "variants": variants,
        "preview_hash": preview_hash,
        "charged_cny": 0,
        "dry_run": True,
        "notes": [
            "6a 预览与创建只生成三条独立草案分支，不渲染、不扣费、不替换工作台成片。",
            "背景音乐在 6a 仅保存曲目与混音意向，实际混音与合成归 6b。",
        ],
    }
    return preview_body, branch, rev, drafts


def _serialize_experiment(exp: Experiment, variants: list[ExperimentVariant]) -> dict[str, Any]:
    ordered = sorted(variants, key=lambda v: {"R": 0, "A": 1, "B": 2, "C": 3}.get(v.label, 9))
    render_paths_map = (exp.summary or {}).get("variant_render_paths") or {}
    return {
        "id": exp.id,
        "request_id": exp.request_id,
        "project_id": exp.project_id,
        "name": exp.name,
        "status": exp.status,
        "is_simulated": exp.is_simulated,
        "parent_branch_id": exp.parent_branch_id,
        "parent_revision": exp.parent_revision,
        "source_revision": exp.source_revision,
        "final_asset_id": exp.final_asset_id,
        "final_sha256": exp.final_sha256,
        "platform": exp.platform,
        "account": exp.account,
        "traffic_type": exp.traffic_type,
        "window_hours": exp.window_hours,
        "primary_metric": exp.primary_metric,
        "rule_version": exp.rule_version,
        "preview_hash": exp.preview_hash,
        "baseline": exp.baseline_snapshot,
        "summary": exp.summary,
        "actor": exp.actor,
        "created_at": exp.created_at.isoformat() if exp.created_at else None,
        "charged_cny": 0,
        "variants": [
            {
                "id": v.id,
                "label": v.label,
                "is_control": v.is_control,
                "branch_id": v.branch_id,
                "branch_revision": v.branch_revision,
                "factor": v.factor,
                "factor_label": FACTOR_LABELS.get(v.factor, v.factor),
                "title": v.title,
                "intentional_changes": v.intentional_changes,
                "input_diffs": v.input_diffs,
                "cascade_redos": v.cascade_redos,
                "reused_items": v.reused_items,
                "pending_outputs": v.pending_outputs,
                "bgm_intent": v.bgm_intent,
                "render_paths": render_paths_map.get(v.label),
                "diff_hash": v.diff_hash,
                "status": v.status,
            }
            for v in ordered
        ],
    }


async def options(pid: str) -> dict[str, Any]:
    async with connection.get_session_factory()() as db:
        await _project(db, pid)
        return _options_payload()


async def preview(pid: str, req: PreviewRequest) -> dict[str, Any]:
    async with connection.get_session_factory()() as db:
        owner = await _project(db, pid, require_edit=True)
        body, _, _, _ = await _compute_preview(db, owner, req)
        return body


async def create(pid: str, req: CreateExperimentRequest) -> dict[str, Any]:
    request_hash = fingerprint(req.model_dump())
    async with connection.get_session_factory()() as db:
        try:
            owner = await _project(db, pid, lock=True, require_edit=True)
            existing = (
                await db.execute(
                    select(Experiment).filter_by(
                        workspace_id=owner.workspace_id,
                        project_id=owner.id,
                        request_id=req.request_id,
                    )
                )
            ).scalar_one_or_none()
            if existing:
                if existing.request_hash != request_hash:
                    raise store.Conflict("请求 ID 已用于其他实验参数")
                vars_ = (
                    await db.execute(
                        select(ExperimentVariant).filter_by(experiment_id=existing.id)
                    )
                ).scalars().all()
                return _serialize_experiment(existing, list(vars_))

            preview_req = PreviewRequest(**req.model_dump(exclude={"request_id", "preview_hash"}))
            body, parent_branch, parent_rev, drafts = await _compute_preview(db, owner, preview_req)
            if body["preview_hash"] != req.preview_hash:
                raise store.Conflict("预览摘要已过期或输入已变化，请重新预览后再确认")

            actor = context.current().user_id or "system"
            exp = Experiment(
                workspace_id=owner.workspace_id,
                project_id=owner.id,
                request_id=req.request_id,
                request_hash=request_hash,
                preview_hash=body["preview_hash"],
                name=body["name"],
                status="draft",
                is_simulated=body["is_simulated"],
                parent_branch_id=parent_branch.id,
                parent_revision=parent_rev.revision,
                source_revision=body["source_revision"],
                final_asset_id=body["baseline"]["final"]["asset_id"],
                final_sha256=body["baseline"]["final"]["sha256"],
                platform=body["platform"],
                account=body["account"],
                traffic_type=body["traffic_type"],
                window_hours=body["window_hours"],
                primary_metric=body["primary_metric"],
                rule_version=RULE_VERSION,
                baseline_snapshot=body["baseline"],
                summary={
                    "parent_branch_name": parent_branch.name,
                    "has_unknowns": body["baseline"]["has_unknowns"],
                    "unknown_count": len(body["baseline"]["unknowns"]),
                    "variant_render_paths": {
                        v["label"]: v.get("render_paths")
                        for v in body["variants"]
                        if v.get("render_paths") is not None
                    },
                    "import_enabled": False,
                    "render_enabled_in_6a": False,
                },
                actor=actor,
            )
            db.add(exp)
            await db.flush()

            variant_rows: list[ExperimentVariant] = []
            # Control arm R keeps the existing branch and revision unchanged.
            ctrl = body["control"]
            ctrl_row = ExperimentVariant(
                experiment_id=exp.id,
                workspace_id=owner.workspace_id,
                project_id=owner.id,
                label="R",
                is_control=True,
                branch_id=parent_branch.id,
                branch_revision=parent_rev.revision,
                factor="control",
                title=ctrl["title"],
                intentional_changes=[],
                input_diffs=[],
                cascade_redos=[],
                reused_items=ctrl["reused_items"],
                pending_outputs=[],
                bgm_intent=ctrl["bgm_intent"],
                diff_hash=ctrl["diff_hash"],
                status="ready",
            )
            db.add(ctrl_row)
            variant_rows.append(ctrl_row)

            # Three sibling draft branches staged in the SAME transaction via _stage_revision!
            for v in body["variants"]:
                label = v["label"]
                b_key = f"exp:{exp.id}:{label}"
                draft_branch = SceneBranch(
                    workspace_id=owner.workspace_id,
                    project_id=owner.id,
                    creation_key=b_key,
                    parent_id=parent_branch.id,
                    parent_revision=parent_rev.revision,
                    name=f"{label} · {v['title']}"[:80],
                    head=0,
                    chosen=False,
                    archived=False,
                )
                db.add(draft_branch)
                await db.flush()

                branch_req = store.CreateBranch(
                    request_id=f"{b_key}:r1",
                    parent_id=parent_branch.id,
                    revision=parent_rev.revision,
                    name=draft_branch.name,
                )
                staged_rev, _ = await store._stage_revision(
                    db, draft_branch, branch_req, drafts[label], "experiment_draft"
                )
                v_row = ExperimentVariant(
                    experiment_id=exp.id,
                    workspace_id=owner.workspace_id,
                    project_id=owner.id,
                    label=label,
                    is_control=False,
                    branch_id=draft_branch.id,
                    branch_revision=staged_rev.revision,
                    factor=v["factor"],
                    title=v["title"],
                    intentional_changes=v["intentional_changes"],
                    input_diffs=v["input_diffs"],
                    cascade_redos=v["cascade_redos"],
                    reused_items=v["reused_items"],
                    pending_outputs=v["pending_outputs"],
                    bgm_intent=v["bgm_intent"],
                    diff_hash=v["diff_hash"],
                    status="draft",
                )
                db.add(v_row)
                variant_rows.append(v_row)

            await db.commit()
            return _serialize_experiment(exp, variant_rows)
        except IntegrityError:
            await db.rollback()
            # Concurrent race fallback: check if the same request_id committed first.
            existing = (
                await db.execute(
                    select(Experiment).filter_by(
                        workspace_id=context.current_workspace(),
                        project_id=pid,
                        request_id=req.request_id,
                    )
                )
            ).scalar_one_or_none()
            if existing:
                if existing.request_hash != request_hash:
                    raise store.Conflict("请求 ID 已用于其他实验参数") from None
                vars_ = (
                    await db.execute(
                        select(ExperimentVariant).filter_by(experiment_id=existing.id)
                    )
                ).scalars().all()
                return _serialize_experiment(existing, list(vars_))
            raise store.Conflict("创建实验并发冲突，请重试") from None
        except Exception:
            await db.rollback()
            raise


async def list_experiments(pid: str) -> dict[str, Any]:
    async with connection.get_session_factory()() as db:
        owner = await _project(db, pid)
        exps = (
            await db.execute(
                select(Experiment)
                .filter_by(workspace_id=owner.workspace_id, project_id=owner.id)
                .order_by(Experiment.created_at.desc(), Experiment.id.desc())
                .limit(50)
            )
        ).scalars().all()
        if not exps:
            return {"experiments": []}
        exp_ids = [e.id for e in exps]
        vars_ = (
            await db.execute(
                select(ExperimentVariant).where(
                    ExperimentVariant.workspace_id == owner.workspace_id,
                    ExperimentVariant.project_id == owner.id,
                    ExperimentVariant.experiment_id.in_(exp_ids),
                )
            )
        ).scalars().all()
        by_exp: dict[str, list[ExperimentVariant]] = {}
        for v in vars_:
            by_exp.setdefault(v.experiment_id, []).append(v)
        return {"experiments": [_serialize_experiment(e, by_exp.get(e.id, [])) for e in exps]}


async def get_experiment(pid: str, exp_id: str) -> dict[str, Any]:
    async with connection.get_session_factory()() as db:
        owner = await _project(db, pid)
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
        vars_ = (
            await db.execute(
                select(ExperimentVariant).filter_by(
                    workspace_id=owner.workspace_id,
                    project_id=owner.id,
                    experiment_id=exp.id,
                )
            )
        ).scalars().all()
        return _serialize_experiment(exp, list(vars_))
