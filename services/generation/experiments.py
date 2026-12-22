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
from layers.L3_visual.scene_contract import Identifier, fingerprint
from services.accounts import context
from services.generation import (
    graph,
    scene_compare,
    scene_graph as sg,
    scene_store as store,
    subjects,
)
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
    dur = float(entry["duration_sec"] or 0.0)
    if dur <= 0:
        raise ValueError(f"背景音乐时长无效：{fname}")
    if spec.in_sec >= dur:
        raise ValueError(f"背景音乐入点 ({spec.in_sec}s) 超出曲目时长 ({dur}s)")
    out_sec = spec.out_sec if spec.out_sec is not None else min(dur, spec.in_sec + total_seconds)
    if out_sec <= spec.in_sec:
        raise ValueError("背景音乐出点必须大于入点")
    if out_sec > dur:
        raise ValueError(f"背景音乐出点 ({out_sec}s) 超出曲目时长 ({dur}s)")
    if spec.fade_in_sec + spec.fade_out_sec > (out_sec - spec.in_sec):
        raise ValueError("淡入与淡出时长之和不能超过使用片段时长")
    return {
        "track_id": entry["track_id"],
        "filename": entry["filename"],
        "sha256": entry["sha256"],
        "license": entry["license"],
        "source_url": entry["source_url"],
        "authorized": True,
        "duration_sec": dur,
        "in_sec": round(spec.in_sec, 3),
        "out_sec": round(out_sec, 3),
        "volume_ratio": round(spec.volume_ratio, 3),
        "fade_in_sec": round(spec.fade_in_sec, 3),
        "fade_out_sec": round(spec.fade_out_sec, 3),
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
    if not project:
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
        raise store.Conflict("基准成片存在过期项或未就绪镜头，请先刷新合成后再发起实验")
    blocking_codes = {e.get("code") for e in report["errors"]}
    if blocking_codes:
        raise store.Conflict("基准成片存在异常素材：" + "、".join(sorted(str(c) for c in blocking_codes)))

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
    source_revision: int | None = None
    transition: str | None = None
    compose_provenance: dict[str, Any]
    unknowns: list[dict[str, Any]] = []
    if compose_hit and (compose_hit[0].quote or {}).get("mode") == "compose":
        compose_order = compose_hit[0]
        source_revision = compose_order.revision
        transition = (compose_order.quote or {}).get("transition")
        compose_provenance = {
            "source": "compose_order",
            "traced": True,
            "order_id": compose_order.id,
            "branch_id": compose_order.branch_id,
            "source_revision": source_revision,
            "selected_revision": rev.revision,
            "offline": bool((compose_order.quote or {}).get("offline")),
        }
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

            for uf in shot_unknowns:
                unknowns.append({"scope": f"shot:{k}", "field": uf, "reason": prov.get("reason", "缺少证据")})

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
            "voice": doc.get("voice") or "",
            "bgm": deepcopy(doc.get("bgm")),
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
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply a single variant change to a copy of doc and compute its exact tree diff.

    Returns (public_variant_dict, modified_doc_snapshot).
    """
    draft = deepcopy(doc)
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
        old_text = shot["narration"]
        shot_meta = next((x for x in baseline["shots"] if x["shot_id"] == sid), None)
        traced_narration = bool(shot_meta and shot_meta["provenance"].get("traced") and shot_meta["narration"] is not None)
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
                "before_provenance": "traced_order" if traced_narration else "unknown",
                "after": new_text,
                "after_hash": fingerprint({"narration": new_text}),
            }
        )
        input_diffs.append(
            {
                "node": f"shot:{sid}",
                "field": "narration",
                "kind": "voice_and_captions",
                "before_hash": fingerprint({"narration": old_text}),
                "after_hash": fingerprint({"narration": new_text}),
            }
        )
        # All video shots, frames, subjects, and BGM are reused
        for s in included_scenes:
            for k in s["members"]:
                sh = draft["shots"][k]
                take = sg._take(sh)
                media = s["whole"]["assets"][0] if s["whole"] else (take or {}).get("media")
                reused_items.append(
                    {
                        "kind": "video",
                        "node": f"scene:{s['id']}" if s["whole"] else f"shot:{k}",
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

    elif spec.factor == "opening_shot":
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
        report_v = sg.analyze(draft, latest_subjects, set())
        direct_nodes = set(report_v["direct"].keys())
        planned_map = report_v["planned"]

        # Whole-scene cannot be sliced per shot — must list full scene redo explicitly!
        if scene_obj["whole"]:
            whole_node = f"scene:{scene_obj['id']}"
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
            pending_outputs.append(
                {
                    "node": f"shot:{sid}",
                    "kind": "shot_video",
                    "label": f"镜 {shot['clip_no']} 视频重拍与检查",
                }
            )

        # Propagated downstream dependencies (tail-frame chains into next shot or next scene!)
        for node, reasons in sorted(planned_map.items()):
            if node == "final":
                continue
            if node == f"shot:{sid}" and not scene_obj["whole"]:
                continue
            if scene_obj["whole"] and node == f"scene:{scene_obj['id']}":
                continue
            if node in direct_nodes and "chain" not in reasons:
                continue
            target_id = node.split(":", 1)[1]
            if node.startswith("shot:"):
                tshot = draft["shots"].get(target_id)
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
                tscene = next((s for s in included_scenes if s["id"] == target_id), None)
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

        # Track what IS reused (independent shots, frames, subjects, narration/captions)
        redo_nodes = set(planned_map.keys())
        for s in included_scenes:
            snode = f"scene:{s['id']}"
            for k in s["members"]:
                sh = draft["shots"][k]
                unit = snode if s["whole"] else f"shot:{k}"
                if unit not in redo_nodes:
                    take = sg._take(sh)
                    media = s["whole"]["assets"][0] if s["whole"] else (take or {}).get("media")
                    reused_items.append(
                        {
                            "kind": "video",
                            "node": unit,
                            "shot_id": k,
                            "clip_no": sh["clip_no"],
                            "asset_id": media.get("asset_id") if media else None,
                            "sha256": media.get("sha256") if media else None,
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
            for k in s["members"]:
                sh = draft["shots"][k]
                take = sg._take(sh)
                media = s["whole"]["assets"][0] if s["whole"] else (take or {}).get("media")
                reused_items.append(
                    {
                        "kind": "video",
                        "node": f"scene:{s['id']}" if s["whole"] else f"shot:{k}",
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
    if await store.busy(db, branch):
        raise store.Conflict("基准分支有排队、执行或待核实订单，暂不能发起实验")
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
        v, draft_doc = _build_variant_plan(rev.snapshot, baseline, latest_subjects, spec, bgm_catalog)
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
        "variant_diff_hashes": [v["diff_hash"] for v in variants],
        "is_simulated": is_simulated,
    }
    preview_hash = fingerprint(digest_payload)

    preview_body = {
        "name": req.name.strip(),
        "parent_branch_id": branch.id,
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
    return {
        "id": exp.id,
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
