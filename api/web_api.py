"""Round W Web Workbench REST + SSE API (/api/v1/web)."""
from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import uuid
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal
from urllib.parse import quote

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.responses import StreamingResponse
from openai import APIStatusError
from starlette.background import BackgroundTask

from services.generation import experiment_delivery, one_click_writer
from services.feedback import experiment_import, experiment_report
from pydantic import BaseModel, Field
from sqlalchemy import desc, select

from api.amounts import exact_json_amount
import db.connection as db_connection
from db.models import (
    Clip,
    ConversationState,
    GenerationSession,
    Storyboard,
    UsageCharge,
    VideoRecord,
    WebAsset,
    WebProject,
    WebProjectEvent,
    Workspace,
)
from layers.L2_creative.character_manager import list_characters
from layers.L2_creative.creative_skills import list_creative_skills
from layers.L2_creative.schemas import get_narration_char_limit, get_shot_narration_char_limit
from layers.L2_creative.style_engine import get_template, list_template_names, load_all_templates
from layers.L4_audio.cost_estimator import estimate_clips_total_cost
import services.generation.cost as gen_cost
from config.settings import get_settings as _get_settings
from layers.L3_visual.providers import registry as video_registry
from services.accounts import store as account_store
from services.accounts import usage
from services.accounts.context import SYSTEM, Principal, current_workspace
from services.accounts.context import set_current as set_current_principal
from services.characters import assets as char_assets
from services.characters import store as char_store
from services.generation.fakes import is_fake_pipeline_enabled
from services.generation.gate import BUSY_MESSAGE, QueueBusy, Ticket, get_generation_queue
from services.generation.orchestrator import GenerationOrchestrator
from services.generation.project_scope import COMMERCIAL_PREFIX, is_commercial
import services.generation.shot_params as shot_params_mod
from services.generation import approval_policy, auto_approval, experiment_batch, experiments, scene_compare, scene_graph, scene_store, scene_budget, scene_render, scene_studio
from services.generation.materials import is_material
from services.generation import finals, frame_batches, frame_edit, frame_review, graph, graph_store, roles, segments, selections, subjects, take_budget, take_review
from sqlalchemy.exc import IntegrityError
from services.generation.persistence import GenerationPersistence
from services.generation.state import ConversationStateStore, get_state_store
from services.generation.web_notifier import (
    WebNotifier,
    append_project_event,
    get_event_broadcaster,
    register_project_asset,
    resolve_safe_asset_path,
    update_project_fields,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/web", tags=["web-workbench"])

SSE_HEARTBEAT_SEC = 15.0
_AUTH_WARNED = False
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

_SCRIPT_MODES = [
    {"value": "vertical", "label": "垂类快写（按所选风格自动写稿）"},
    {"value": "creative", "label": "通用创意（5 条多角度方案）"},
    {"value": "reference", "label": "模仿爆款（参考爆款结构改编）"},
    {"value": "baogai", "label": "深度爆改（基于原内容二创）"},
    {"value": "rewrite", "label": "换角度改写"},
]


def _get_state_store() -> ConversationStateStore:
    return get_state_store()


def _build_orchestrator(project_id: str) -> GenerationOrchestrator:
    notifier = WebNotifier(project_id, broadcaster=get_event_broadcaster())
    return GenerationOrchestrator(
        notifier=notifier,
        state_store=_get_state_store(),
        persistence=GenerationPersistence(),
    )


# ── Authentication ────────────────────────────────────────────────────────────


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    cleaned = host.strip().lower()
    if cleaned in ("localhost", "testclient"):
        return True
    try:
        ip = ipaddress.ip_address(cleaned)
        if getattr(ip, "ipv4_mapped", None) is not None:
            return ip.ipv4_mapped.is_loopback
        return ip.is_loopback
    except ValueError:
        return False


def _is_loopback_request(request: Request) -> bool:
    client_host = request.client.host if request.client else ""
    if not _is_loopback_host(client_host):
        return False
    # If forwarded through a local reverse proxy, ensure the originating client is also loopback
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        first_hop = xff.split(",")[0].strip()
        if not _is_loopback_host(first_hop):
            return False
    return True


async def _check_web_token(
    request: Request,
    *,
    authorization: str | None = None,
    query_token: str | None = None,
    allow_query_token: bool = False,
) -> Principal:
    """Who is calling: a signed-in account (session token), or the system (shared token / local).

    The result becomes the request's principal (``services.accounts.context``), which scopes
    every read and write to that principal's workspace.
    """
    global _AUTH_WARNED
    provided = ""
    if authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    elif allow_query_token and query_token:
        provided = query_token.strip()

    if provided.startswith(account_store.SESSION_PREFIX):
        try:
            principal = await account_store.resolve_session(provided)
        except Exception as exc:  # noqa: BLE001
            log.error("[web_api] session lookup failed: %s", exc)
            raise HTTPException(status_code=503, detail="暂时无法验证登录状态，请稍后再试")
        if principal is None:
            raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
        return principal

    expected = os.environ.get("WEB_ACCESS_TOKEN", "").strip()
    if not expected:
        if not _is_loopback_request(request):
            raise HTTPException(
                status_code=401,
                detail="未设置 WEB_ACCESS_TOKEN 时仅放行本机回环地址（127.0.0.1 / ::1）的请求，请在服务端配置 WEB_ACCESS_TOKEN 并使用访问令牌登录",
            )
        if not _AUTH_WARNED:
            log.warning(
                "[web_api] WEB_ACCESS_TOKEN 未设置，当前仅放行本机回环地址（127.0.0.1/::1）；非本机访问将被 401 拒绝，生产环境请设置 WEB_ACCESS_TOKEN"
            )
            _AUTH_WARNED = True
        return SYSTEM

    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="未授权：缺少或无效的访问令牌")
    return SYSTEM


async def require_web_auth(
    request: Request,
    authorization: str | None = Header(default=None),
) -> Principal:
    principal = await _check_web_token(request, authorization=authorization, allow_query_token=False)
    set_current_principal(principal)
    return principal


async def require_web_auth_with_query(
    request: Request,
    authorization: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> Principal:
    principal = await _check_web_token(
        request,
        authorization=authorization,
        query_token=token,
        allow_query_token=True,
    )
    set_current_principal(principal)
    return principal


async def require_admin(principal: Principal = Depends(require_web_auth)) -> Principal:
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="只有管理员可以操作")
    return principal


def _next_shot_short(conversation_id: str, review: dict | None) -> float:
    """What Continue has to add to the project's reservation before the next shot can be filmed."""
    index = int((review or {}).get("current_index", 0)) + 1
    clips = (review or {}).get("enriched_clips") or []
    if index >= len(clips) or clips[index].get("versions") or (
            GenerationOrchestrator.open_video(conversation_id, index, review)):
        return 0.0
    estimate = gen_cost.estimate_plan_cost([clips[index]], review.get("video_provider"))
    return take_budget.hold_short(review, estimate.clips[0].total)


async def _reserve_or_402(kind: str, ref_id: str, amount: float, title: str = "") -> None:
    try:
        await usage.reserve(kind, ref_id, amount, title=title)
    except usage.QuotaExceeded as exc:
        raise HTTPException(status_code=402, detail=str(exc))


# ── Request schemas ───────────────────────────────────────────────────────────


class ProjectProductsRequest(BaseModel):
    product_ids: list[str] = Field(..., max_length=3)


class CreateProjectRequest(BaseModel):
    product_ids: list[str] = Field(default_factory=list, max_length=3)
    theme: str = Field(..., min_length=1, max_length=2000)
    mode: Literal["vertical", "creative", "reference", "baogai", "rewrite"] = "vertical"
    style_name: str | None = None
    character: str | None = None
    skill: str | None = None
    video_provider: str | None = None


_ONE_CLICK_MEDIA = r"^[A-Za-z0-9_-]{1,64}$"


class OneClickShot(BaseModel):
    media: str = Field(pattern=_ONE_CLICK_MEDIA)
    seconds: float = Field(gt=0, le=600)
    text: str = Field(max_length=2000)
    visual: str = Field(max_length=2000)
    zoom: float = Field(ge=1, le=1.5)
    hideText: bool


class OneClickDraft(BaseModel):
    title: str = Field(pattern=r"\S", max_length=120)
    ratio: Literal["9:16", "16:9", "1:1"]
    locked: bool
    cover: int = Field(ge=0)
    shots: list[OneClickShot] = Field(min_length=1, max_length=100)


class CreateOneClickRequest(BaseModel):
    mode: Literal["idea", "copy", "reference"]
    topic: str = Field(pattern=r"\S", max_length=2000)
    reference: str = Field(max_length=2000)
    locale: Literal["zh", "en", "ru"]
    draft: OneClickDraft


class OneClickVersionRequest(BaseModel):
    base: int
    draft: OneClickDraft


class WritingConfirmation(BaseModel, extra="forbid"):
    request_id: uuid.UUID
    confirmed_cny: Decimal


class WriteStory(WritingConfirmation):
    topic: str = Field(pattern=r"\S", max_length=2000)
    locale: Literal["zh", "en", "ru"]
    ratio: Literal["9:16", "16:9", "1:1"]
    seconds: Literal[0, 30, 45, 60]


class RewriteStory(WritingConfirmation):
    project_id: str
    base: int
    source: int = Field(ge=1)


class UpdateShotRequest(BaseModel):
    narration: str | None = None
    visual_prompt: str | None = None
    duration_sec: int | None = None
    # shot size / angle / camera move (see services/generation/shot_params.py); {} clears
    shot_params: dict[str, str] | None = None
    subject_refs: list[str] | None = None


class EditScriptRequest(BaseModel):
    narration: str | None = Field(None, max_length=500)
    visual_prompt: str | None = Field(None, max_length=2000)


class TakeConfirmation(BaseModel):
    blind: bool = False
    extra_max_cny: float = Field(0, ge=0, allow_inf_nan=False)
    request_id: str | None = Field(None, min_length=1, max_length=80)
    quote_id: str | None = Field(None, min_length=1, max_length=64)
    max_cost_cny: float | None = Field(None, ge=0, allow_inf_nan=False)
    retries_per_take: int = Field(0, ge=0, le=1)
    rechain: bool = False
    draft: bool | None = None  # a cheap sample or a normal take; None = what the shot is set to


class TakeQuoteRequest(TakeConfirmation):
    action: Literal["regenerate", "reshoot"]
    candidates: int = Field(1, ge=1, le=4)
    note: str = Field("", max_length=500)
    hints: list[str] = Field(default_factory=list)


class ReviewClipRequest(TakeConfirmation):
    presentation_id: str | None = Field(None, min_length=1, max_length=64)
    expected_version: int | None = Field(None, ge=1)
    action: Literal["continue", "regenerate", "cancel"]
    note: str = ""
    hints: list[str] = Field(default_factory=list)
    # regenerate only: shoot several takes in one go and pick one side by side (each one costs)
    candidates: int = Field(1, ge=1, le=4)


class ScoreRequest(BaseModel):
    score: int = Field(..., ge=1, le=10)


# ── Serialization helpers ─────────────────────────────────────────────────────


def _project_summary_dict(
    proj: WebProject,
    *,
    cover_asset_id: str = "",
) -> dict[str, Any]:
    return {
        "id": proj.id,
        "title": proj.title or proj.theme,
        "theme": proj.theme,
        "mode": proj.mode,
        "status": proj.status,
        "conversation_id": proj.conversation_id,
        "storyboard_id": proj.storyboard_id,
        "last_video_id": proj.last_video_id,
        "cover_asset_id": cover_asset_id,
        "cover_url": f"/api/v1/web/assets/{cover_asset_id}" if cover_asset_id else "",
        # A professional render replaces the local media key with a private asset path.
        **({"oneclick_cover": proj.cover_path} if proj.mode == "oneclick"
           and re.fullmatch(_ONE_CLICK_MEDIA, proj.cover_path or "") else {}),
        "error": proj.error or "",
        # {"state": "waiting"|"running", "ahead": n, ...} while in the generation queue, else None
        "queue": get_generation_queue().status(proj.id),
        "created_at": proj.created_at.isoformat() if proj.created_at else "",
        "updated_at": proj.updated_at.isoformat() if proj.updated_at else "",
    }


def _format_plans(evaluation: dict[str, Any] | None, provider: str | None = None) -> list[dict[str, Any]]:
    if not isinstance(evaluation, dict):
        return []
    raw_plans = evaluation.get("plans") or []
    out: list[dict[str, Any]] = []
    for idx, plan in enumerate(raw_plans, start=1):
        if not isinstance(plan, dict):
            continue
        clips = plan.get("clips") or []
        narration_parts = [
            str(c.get("narration_segment") or "").strip()
            for c in clips
            if isinstance(c, dict) and str(c.get("narration_segment") or "").strip()
        ]
        plan_clips = [c for c in clips if isinstance(c, dict)]
        if provider:
            # W2：按项目选的视频模型估算（方案卡片上的费用和分镜页一致）
            est_cost = gen_cost.estimate_plan_cost(plan_clips, provider).total
        else:
            est_cost = estimate_clips_total_cost(plan_clips, quality=str(plan.get("quality") or "standard"))
        out.append(
            {
                "choice": idx,
                "angle": str(plan.get("angle") or plan.get("operator") or f"方案 {idx}"),
                "total_duration_sec": float(
                    plan.get("total_duration_sec")
                    or sum(float(c.get("duration_sec") or 5) for c in clips if isinstance(c, dict))
                ),
                "clip_count": len(clips),
                "quality": str(plan.get("quality") or "standard"),
                "quality_reason": str(plan.get("quality_reason") or ""),
                "narration_summary": " ".join(narration_parts)[:160],
                "estimated_cost_cny": est_cost,
                "clips": [
                    {
                        "clip_no": int(c.get("clip_no") or (c_idx + 1)),
                        "duration_sec": int(c.get("duration_sec") or 5),
                        "scene_summary": str(c.get("scene_summary") or ""),
                        "narration_segment": str(c.get("narration_segment") or ""),
                    }
                    for c_idx, c in enumerate(clips)
                    if isinstance(c, dict)
                ],
            }
        )
    return out


def _public_quality_report(value: Any) -> Any:
    """Candidate metrics can contain local paths, including in older saved reports."""
    if isinstance(value, dict):
        return {key: _public_quality_report(v) for key, v in value.items()
                if key not in {"path", "paths", "output_dir"} and not key.endswith(("_path", "_paths"))}
    if isinstance(value, list):
        return [_public_quality_report(v) for v in value]
    return value


async def _build_project_detail(proj: WebProject) -> dict[str, Any]:
    store = _get_state_store()
    state = await store.get(proj.conversation_id)
    payload = state.payload or {}

    async with db_connection.get_session_factory()() as db_sess:
        assets = (
            await db_sess.execute(
                select(WebAsset)
                .where(WebAsset.project_id == proj.id, WebAsset.kind.notin_(("scene_image", "scene_video")))
                .order_by(WebAsset.created_at.desc())
            )
        ).scalars().all()
        events = (
            await db_sess.execute(
                select(WebProjectEvent)
                .where(WebProjectEvent.project_id == proj.id)
                .order_by(WebProjectEvent.id.asc())
                .limit(300)
            )
        ).scalars().all()
        clips_db: list[Clip] = []
        sb_row: Storyboard | None = None
        if proj.storyboard_id:
            sb_row = await db_sess.get(Storyboard, proj.storyboard_id)
            clips_db = list(
                (
                    await db_sess.execute(
                        select(Clip)
                        .where(Clip.storyboard_id == proj.storyboard_id)
                        .order_by(Clip.seq.asc())
                    )
                ).scalars().all()
            )
        video_rec: VideoRecord | None = None
        if proj.last_video_id:
            video_rec = await db_sess.get(VideoRecord, proj.last_video_id)
            if video_rec and video_rec.workspace_id not in (None, proj.workspace_id):
                video_rec = None
        gs_row: GenerationSession | None = None
        gs_id = payload.get("generation_session_id")
        if gs_id:
            gs_row = await db_sess.get(GenerationSession, gs_id)

    # Index assets by rel_path and title for quick lookup (never expose raw server paths)
    asset_by_rel: dict[str, WebAsset] = {}
    asset_by_title: dict[str, WebAsset] = {}
    for a in assets:
        asset_by_rel.setdefault(a.rel_path, a)
        asset_by_title.setdefault(a.title, a)

    # Ensure cover & final video assets are registered if present
    cover_asset_id = ""
    if proj.cover_path and proj.cover_path in asset_by_rel:
        cover_asset_id = asset_by_rel[proj.cover_path].id
    elif payload.get("last_cover_path"):
        cov = await register_project_asset(proj.id, payload["last_cover_path"], title="cover.jpg", kind="image")
        if cov:
            cover_asset_id = cov.id
            asset_by_rel[cov.rel_path] = cov

    final_video_asset_id = ""
    if payload.get("last_video_path"):
        vid = await register_project_asset(proj.id, payload["last_video_path"], title="final.mp4", kind="video")
        if vid:
            final_video_asset_id = vid.id
            asset_by_rel[vid.rel_path] = vid
    else:
        for a in assets:
            if a.kind == "video" and a.title.startswith("方案"):
                final_video_asset_id = a.id
                break

    review = (
        payload.get("pending_visual_clip_review")
        or payload.get("prepared_storyboard")
        or payload.get("completed_review")
    )
    products = (review or payload).get("subjects") or []
    latest = subjects.latest_versions(products)
    person = await roles.latest(review)
    is_active_review = bool(payload.get("pending_visual_clip_review"))
    # after the final video: clips and their takes are kept so single shots can still change
    is_completed_snapshot = not is_active_review and not payload.get("prepared_storyboard") and bool(
        payload.get("completed_review")
    )
    stale_inputs = graph.stale(graph.build(review or {}, latest, person["version"] if person else None))

    def stale_by(kind: str) -> set[str]:
        return {key for key, reasons in stale_inputs.items() if any(r.kind == kind for r in reasons)}

    script_stale = stale_by("script") if is_completed_snapshot else set()
    character_stale = stale_by("character")
    current_index = review.get("current_index") if (review and is_active_review) else None

    clip_db_by_seq = {c.seq: c for c in clips_db}
    project_provider = _project_provider(proj, payload, review)
    chars_per_sec = float(_get_settings().narration_chars_per_sec)
    shots: list[dict[str, Any]] = []
    reviewing = _get_settings().frame_review_enabled
    batches = await frame_batches.latest(proj.id) if reviewing and review else {}
    take_batches = await take_budget.latest(proj.id) if take_budget.enabled() and review else {}
    policies = await approval_policy.projections(proj.id) if review else {}
    editor_ready = frame_edit.editor_ready()
    pilot = {ws.strip() for ws in _get_settings().frame_pair_pilot_workspaces.split(",")}
    if review and isinstance(review.get("enriched_clips"), list):
        output_dir = str(review.get("output_dir") or "")
        for idx, clip in enumerate(review["enriched_clips"]):
            clip_no = int(clip.get("clip_no") or (idx + 1))
            dur = int(clip.get("duration_sec") or 5)
            narr = str(clip.get("narration_segment") or "")
            status = str(clip.get("status") or "pending")
            editable = status == "pending" and (
                not is_active_review or current_index is None or idx > int(current_index)
            )
            preview_title = f"clip_{clip_no:02d}_preview.mp4"
            preview_asset = asset_by_title.get(preview_title)
            if preview_asset is None and output_dir:
                cand_path = os.path.join(output_dir, f"clip_{clip_no:02d}.mp4")
                if os.path.isfile(cand_path):
                    preview_asset = await register_project_asset(
                        proj.id, cand_path, title=preview_title, kind="video"
                    )
            # first frame the clip was generated from (canvas shows it as the image node);
            # a chained clip starts from the previous clip's last frame instead
            first_frame_source = str(clip.get("first_frame_source") or "")
            # opening images made for picking before the video is shot (phase 1)
            frame_options_out: list[dict[str, Any]] = []
            option_asset_by_n: dict[int, WebAsset] = {}
            base = frame_review.fingerprint(proj.id, idx, review, clip)
            changed = frame_review.outdated(review, clip, latest)
            blind = bool(clip.get("frame_blind"))
            for opt in clip.get("frame_options") or []:
                opath = str(opt.get("path") or "")
                if not opath or not os.path.isfile(opath):
                    continue
                otitle = os.path.basename(opath)
                oasset = asset_by_title.get(otitle)
                if oasset is None:
                    oasset = await register_project_asset(proj.id, opath, title=otitle, kind="image")
                    if oasset is not None:
                        asset_by_title[otitle] = oasset
                if oasset is None:
                    continue
                on = int(opt.get("n") or 0)
                option_asset_by_n[on] = oasset
                frame_options_out.append(
                    {
                        "n": on,
                        "url": f"/api/v1/web/assets/{oasset.id}",
                        "score": None if blind else opt.get("score"),
                        "batch_id": opt.get("batch_id"),
                        "candidate_id": opt.get("candidate_id"),
                        "stale": frame_review.stale(opt, base, changed),
                        "evaluation": opt.get("evaluation") if reviewing and not blind else None,
                        "artifact": not blind and bool(opt.get("artifact")),
                        "note": str(opt.get("note") or ""),
                        "cost_cny": float(opt.get("cost_cny") or 0),
                        "estimated_cny": opt.get("estimated_cny"),
                        "actual_cny": opt.get("actual_cny"),
                        "origin": opt.get("origin"),
                    }
                )
            frame_pick = int(clip.get("frame_pick") or 0)
            active_take = next((v for v in clip.get("versions", []) if v["n"] == clip.get("current_version")), {})
            frame_title = active_take.get("frame_title") or f"clip_{clip_no:02d}_first_frame.png"
            frame_asset = None if first_frame_source == "chain" else asset_by_title.get(frame_title)
            used_pick = frame_edit.used_pick(active_take)
            if first_frame_source == "picked" or (frame_pick and status in ("pending", "dirty")):
                # a finished take shows the image it was made from, not one picked since for a retake
                frame_asset = option_asset_by_n.get(used_pick or frame_pick)
            if frame_asset is None and output_dir and first_frame_source not in ("chain", "picked"):
                frame_path = os.path.join(output_dir, frame_title)
                if os.path.isfile(frame_path):
                    frame_asset = await register_project_asset(
                        proj.id, frame_path, title=frame_title, kind="image"
                    )
                    if frame_asset is not None:
                        asset_by_title[frame_title] = frame_asset
            clip_cost = gen_cost.estimate_clip_cost(
                project_provider,
                dur,
                narration_chars=len(narr),
                fresh_first_frame=not frame_pick, single_video=bool(clip.get("single_video")),
                quality=str(clip.get("quality") or "standard"),
            ).total
            db_row = clip_db_by_seq.get(clip_no)
            versions_out: list[dict[str, Any]] = []
            for v in clip.get("versions") or []:
                vpath = str(v.get("path") or "")
                if not vpath or not os.path.isfile(vpath):
                    continue
                vtitle = os.path.basename(vpath)
                vasset = asset_by_title.get(vtitle)
                if vasset is None:
                    vasset = await register_project_asset(proj.id, vpath, title=vtitle, kind="video")
                    if vasset is not None:
                        asset_by_title[vtitle] = vasset
                if vasset is None:
                    continue
                versions_out.append(
                    {
                        "n": int(v.get("n") or len(versions_out) + 1),
                        "note": str(v.get("note") or ""),
                        "hints": list(v.get("hints") or []),
                        "cost_cny": float(v.get("cost_cny") or 0),
                        "created_at": str(v.get("created_at") or ""),
                        "batch": str(v.get("batch") or ""),
                        "slot": v.get("slot"),
                        "comparison_id": v.get("comparison_id"),
                        "blind": bool(v.get("blind")),
                        "evaluation": None if v.get("blind") else v.get("evaluation"),
                        "retries": v.get("retries", 0),
                        "first_frame_source": str(v.get("first_frame_source") or ""),
                        "chained_from": v.get("chained_from"),
                        "inputs": {k: v["inputs"][k] for k in (
                            "provider", "model", "duration_sec", "quality", "shot_params", "prompt_hash",
                            "first_frame", "frame_candidate_id", "frame_batch_id", "frame_recommended",
                            "frame_match", "ref_count",
                        ) if k in (v.get("inputs") or {})},
                        "tier": str((v.get("inputs") or {}).get("tier") or ""),
                        "draft_of": v.get("draft_of"),
                        "part": v.get("part"),
                        "draft_expires_at": (v.get("inputs") or {}).get("draft_expires_at"),
                        "url": f"/api/v1/web/assets/{vasset.id}",
                    }
                )
            shots.append(
                {
                    "versions": versions_out,
                    "take_budget_enabled": take_budget.enabled(),
                    "take_batch": take_batches.get(idx),
                    "approval": approval_policy.for_shot(policies, idx),
                    "take_ranking": {} if versions_out and versions_out[-1]["blind"] else take_review.ranking(versions_out),
                    "frame_suggestion": 2 if take_budget.enabled() and current_workspace() in pilot else 1,
                    "current_version": int(clip.get("current_version") or len(versions_out) or 0),
                    "index": idx,
                    "clip_no": clip_no,
                    "clip_id": clip.get("clip_id") or (db_row.id if db_row else ""),
                    "narration_segment": narr,
                    "narration_limit": get_shot_narration_char_limit(float(dur), chars_per_sec),
                    "scene_summary": str(clip.get("scene_summary") or ""),
                    "location": str(clip.get("location") or ""),
                    "image_prompt": str(clip.get("image_prompt") or ""),
                    "kling_prompt": str(clip.get("kling_prompt") or ""),
                    "duration_sec": dur,
                    "status": status,
                    "regen_count": int(clip.get("regen_count") or 0),
                    "dirty_reason": str(clip.get("dirty_reason") or ""),
                    "editable": editable,
                    # a locked clip can be re-shot / switched on its own (earlier clip during review,
                    # or any clip after the final video)
                    "reshootable": status in ("locked", "done")
                    and (
                        is_completed_snapshot
                        or (is_active_review and current_index is not None and idx < int(current_index))
                    ),
                    # after the final video: text can change for free, the refresh plan quotes the redo
                    "script_editable": is_completed_snapshot and status in ("locked", "done"),
                    "script_stale": f"shot:{idx}" in script_stale,
                    "preview_asset_id": preview_asset.id if preview_asset else "",
                    "preview_url": f"/api/v1/web/assets/{preview_asset.id}" if preview_asset else "",
                    "first_frame_url": f"/api/v1/web/assets/{frame_asset.id}" if frame_asset else "",
                    "first_frame_source": first_frame_source,
                    "frame_options": frame_options_out,
                    "frame_batch": batches.get(idx),
                    "frame_review_unit_cny": frame_review.unit_quote(clip, review),
                    "selection_tracking": selections.enabled(),
                    "frame_blind": blind,
                    "frame_ranking": frame_review.rank(frame_options_out) if reviewing and not blind else None,
                    "frame_inputs_stale": changed and reviewing,
                    "frame_pick_stale": bool(frame_pick and not any(
                        o["n"] == frame_pick and not o["stale"] for o in frame_options_out)),
                    "frame_pick": frame_pick,
                    # picked after the take in use was made: the next retake starts from it
                    "frame_pick_next": bool(frame_pick and active_take and frame_pick != used_pick),
                    "frame_editable": editor_ready,
                    "shot_params": dict(clip.get("shot_params") or {}),
                    "subject_refs": list(clip.get("subject_refs") or []),
                    "subject_stale": GenerationOrchestrator.subject_stale(review, idx, latest)
                    if clip.get("versions") else [],
                    "character_stale": f"shot:{idx}" in character_stale,
                    "frame_unit_cost_cny": GenerationOrchestrator.frame_options_cost(1),
                    # options can still be made / picked: not shot yet, or the shot under review
                    "frame_pickable": (
                        bool(payload.get("prepared_storyboard"))
                        or (is_active_review and current_index is not None and idx >= int(current_index))
                    ),
                    # the take in use started from a previous-clip take that is no longer in use
                    "chain_stale": status in ("locked", "done", "waiting_review")
                    and GenerationOrchestrator.chain_stale(review["enriched_clips"], idx),
                    "estimated_cost_cny": clip_cost,
                }
            )
    elif clips_db:
        for idx, c in enumerate(clips_db):
            preview_title = f"clip_{c.seq:02d}_preview.mp4"
            preview_asset = asset_by_title.get(preview_title)
            shots.append(
                {
                    "index": idx,
                    "clip_no": c.seq,
                    "clip_id": c.id,
                    "subject_refs": [],
                    "subject_stale": [],
                    "narration_segment": c.narration_segment,
                    "narration_limit": get_narration_char_limit(float(c.duration_sec or 5)),
                    "scene_summary": "",
                    "image_prompt": c.prompt,
                    "kling_prompt": c.kling_prompt,
                    "duration_sec": int(c.duration_sec or 5),
                    "status": c.status,
                    "regen_count": int(c.regen_count or 0),
                    "dirty_reason": c.dirty_reason or "",
                    "editable": False,
                    "preview_asset_id": preview_asset.id if preview_asset else "",
                    "preview_url": f"/api/v1/web/assets/{preview_asset.id}" if preview_asset else "",
                    "estimated_cost_cny": float(c.cost_cny or 0.0),
                }
            )

    est_total = round(sum(s["estimated_cost_cny"] for s in shots), 2)
    if payload.get("prepared_storyboard"):
        est_total = GenerationOrchestrator.start_estimate(proj.conversation_id, review).total
    spent_override = (review or {}).get("spent_cny")
    if proj.status == "cancelled":
        spent_override = payload.get("cancelled_spent_cny", spent_override)
    if spent_override is not None:
        spent_override = round(float(spent_override), 2)
    spent_cny = spent_override if spent_override is not None else round(
        sum(
            s["estimated_cost_cny"] * (1 + s["regen_count"])
            for s in shots
            if s["status"] != "pending" or s["preview_asset_id"]
        ),
        2,
    )

    sb_meta = (sb_row.storyboard_metadata if sb_row and isinstance(sb_row.storyboard_metadata, dict) else {})
    quality_report = sb_meta.get("quality_report") or payload.get("last_quality_report")

    final_video = None
    if final_video_asset_id or proj.last_video_id or proj.status == "completed":
        final_video = {
            "video_id": proj.last_video_id or payload.get("last_video_id", ""),
            "asset_id": final_video_asset_id,
            "url": f"/api/v1/web/assets/{final_video_asset_id}" if final_video_asset_id else "",
            "download_url": (
                f"/api/v1/web/assets/{final_video_asset_id}?download=1"
                if final_video_asset_id
                else ""
            ),
            "cover_asset_id": cover_asset_id,
            "cover_url": f"/api/v1/web/assets/{cover_asset_id}" if cover_asset_id else "",
            "title": payload.get("last_title") or (video_rec.title if video_rec else proj.title),
            "tags": payload.get("last_tags") or (video_rec.tags if video_rec else []) or [],
            "quality_score": video_rec.quality_score if video_rec else None,
            "final_score": gs_row.final_score if gs_row else None,
            "pending_score": bool(payload.get("pending_final_score_session_id")),
            "quality_report": _public_quality_report(quality_report),
        }

    final_reasons = stale_inputs.get("final", []) if is_completed_snapshot else []
    base = _project_summary_dict(proj, cover_asset_id=cover_asset_id)
    base.update(
        {
            "scene_graph_enabled": scene_store.enabled(),
            "scene_render_enabled": scene_budget.enabled(),
            "scene_studio_enabled": scene_store.studio_enabled(),
            "experiments_enabled": experiments.edit_enabled(),
            "studio_selection": await scene_studio.workbench_selection(proj),
            "preferences": {
                "style_name": state.style_name,
                "character_key": state.character_key,
                "skill_id": state.skill_id,
            },
            "plans": _format_plans(payload.get("evaluation"), project_provider),
            "selected_choice": int(review["choice_idx"]) if review and review.get("choice_idx") else None,
            "shots": shots,
            "subjects": subjects.public(products, latest),
            "character": roles.public(review, person),
            # how many pictures an opening image can be made from, and its price; null = not supported
            "frame_compose": frame_edit.compose_offer(),
            "current_review_index": int(current_index) if (proj.status == "reviewing" and current_index is not None) else None,
            "final_video": final_video,
            # a shot of the finished video was switched to another take: the final video is old
            "final_stale": bool(final_reasons),
            "final_stale_reasons": [reason.message for reason in final_reasons],
            "recompose_cost_cny": _recompose_cost(review, project_provider) if is_completed_snapshot else 0.0,
            "cost": {
                "estimated_total_cny": est_total,
                "spent_cny": spent_cny,
                "budget_cny": float(_get_settings().project_budget_cny or 0),
                "over_budget": bool(
                    float(_get_settings().project_budget_cny or 0) > 0
                    and est_total + (spent_cny if payload.get("prepared_storyboard") else 0)
                    > float(_get_settings().project_budget_cny or 0)
                ),
                "price_verified": _provider_dict(project_provider).get("price_verified", False),
                "continue_extra_cny": _next_shot_short(proj.conversation_id, review) if is_active_review else 0,
            },
            "video": {
                **_provider_dict(project_provider),
                "ref_images": len((review or {}).get("ref_image_paths") or []),
                **_draft_choice(payload.get("prepared_storyboard"), project_provider),
            },
            "events": [
                {
                    "id": int(ev.id),
                    "project_id": ev.project_id,
                    "type": ev.type,
                    "payload": ev.payload or {},
                    "created_at": ev.created_at.isoformat() if ev.created_at else "",
                }
                for ev in events
            ],
        }
    )
    return base


def _draft_choice(prepared: dict[str, Any] | None, provider: str) -> dict[str, Any]:
    """Before filming starts: what the whole storyboard costs as cheap drafts and as normal videos."""
    if not prepared or not video_registry.get_capabilities(provider).drafts:
        return {}
    clips = prepared.get("enriched_clips") or []

    def total(draft: bool) -> float:
        priced = [{**c, "quality": take_budget.quality_of(c, provider, draft)} for c in clips]
        return gen_cost.estimate_plan_cost(priced, provider).total

    return {"draft_choice": {
        "enabled": bool(clips) and all(c.get("quality") == "draft" for c in clips),
        "draft_cny": total(True), "normal_cny": total(False),
        "normal_resolution": str(getattr(_get_settings(), f"{provider}_resolution", "") or "720p"),
        "final_cny": round(sum(video_registry.estimate_cost(provider, c.get("duration_sec") or 5, "final")
                               for c in clips), 2),
    }}


def _recompose_cost(review: dict[str, Any] | None, provider: str) -> float:
    """Making the final video again re-synthesises the narration and re-runs the critic."""
    est = gen_cost.estimate_plan_cost((review or {}).get("enriched_clips") or [], provider)
    return round(sum(c.tts for c in est.clips) + est.postprod, 2)


async def _load_project_or_404(project_id: str) -> WebProject:
    async with db_connection.get_session_factory()() as db_sess:
        proj = await db_sess.get(WebProject, project_id)
        if proj is None or (proj.workspace_id or "default") != current_workspace():
            raise HTTPException(status_code=404, detail=f"项目 {project_id} 不存在")
        if is_commercial(proj):
            raise HTTPException(409, "商业稿请从商家工单打开，普通工作台不能修改或重合成")
        return proj


# ── Endpoints ─────────────────────────────────────────────────────────────────


def _project_provider(proj: WebProject, payload: dict[str, Any], review: dict[str, Any] | None) -> str:
    for cand in ((review or {}).get("video_provider"), payload.get("video_provider"), getattr(proj, "video_provider", None)):
        name = str(cand or "").strip().lower()
        if name:
            try:
                video_registry.get_capabilities(name)
                return name
            except KeyError:
                continue
    return video_registry.default_provider_name()


def _provider_dict(name: str) -> dict[str, Any]:
    try:
        d = video_registry.get_capabilities(name).to_dict()
    except KeyError:
        return {"name": name}
    d["available"] = video_registry.is_available(name)
    return d


@router.get("/options", dependencies=[Depends(require_web_auth)])
async def get_options() -> dict[str, Any]:
    templates = load_all_templates()
    styles = []
    for name in list_template_names():
        tpl = templates.get(name) or get_template(name)
        styles.append(
            {
                "value": tpl.name,
                "label": tpl.display_name or tpl.name,
                "description": (tpl.core_concept or "").strip()[:80],
                "aspect_ratio": tpl.aspect_ratio,
            }
        )

    await char_store.refresh_if_stale(ttl_sec=0)
    characters = [
        {
            "value": c.key,
            "label": c.display_name,
            "description": (c.description or "").strip()[:80],
            "has_ref": bool(c.best_ref_path()),
            "builtin": c.builtin,
        }
        for c in list_characters()
        if char_store.visible_profile(c)
    ]

    skills = [
        {
            "value": s.id,
            "label": s.name,
            "description": (s.description or "").strip()[:80],
            "default_style": s.default_prompt_style,
            "default_intensity": s.default_intensity,
        }
        for s in list_creative_skills()
    ]

    include_fake = bool(os.getenv("WEB_FAKE_PIPELINE"))
    providers = [_provider_dict(c.name) for c in video_registry.list_providers(include_fake=include_fake)]
    return {
        "styles": styles,
        "characters": characters,
        "skills": skills,
        "modes": _SCRIPT_MODES,
        "video_providers": providers,
        "default_video_provider": video_registry.default_provider_name(),
        **({"experiment_insights_enabled": True} if experiments.insight_enabled() else {}),
        "narration_chars_per_sec": float(_get_settings().narration_chars_per_sec),
        "budget_cny": float(_get_settings().project_budget_cny or 0),
        "shot_params": shot_params_mod.options(),
    }


def _ensure_idle(project_id: str) -> None:
    """409 when the project already has work queued or running (two runs would race on its state)."""
    if get_generation_queue().holds(project_id):
        raise HTTPException(status_code=409, detail=BUSY_MESSAGE)


def _queue_ticket(project_id: str, label: str = "", *, uses_slot: bool = True) -> Ticket:
    """Take the project's place in the generation queue (see services/generation/gate.py)."""
    try:
        return get_generation_queue().claim(project_id, current_workspace(), label[:60], uses_slot=uses_slot)
    except QueueBusy:
        raise HTTPException(status_code=409, detail=BUSY_MESSAGE)


def _one_click_version(project: WebProject, state: ConversationState, draft: OneClickDraft) -> None:
    """Keep the exact local edit and expose only its latest script to the standard plan picker."""
    doc = state.payload["one_click"]
    if doc.get("writing") and doc["locale"] != "zh":
        script = " ".join(s.text.strip() for s in draft.shots if s.text.strip())
    else:
        script = "".join(shot.text for shot in draft.shots)
    if draft.locked and (doc["mode"] != "copy" or script != doc["topic"]):
        raise HTTPException(422, "锁定原文时只能使用已有文案，且分镜文字必须与原文一致。")
    if draft.cover >= len(draft.shots):
        raise HTTPException(422, "镜头不存在")

    project.title = draft.title
    project.cover_path = draft.shots[draft.cover].media
    clips = [
        {
            "clip_no": i,
            "narration_segment": shot.text,
            "scene_summary": shot.visual,
            "duration_sec": video_registry.clamp_duration(project.video_provider, shot.seconds),
        }
        for i, shot in enumerate(draft.shots, start=1)
    ]
    plan = {"angle": draft.title, "clips": clips, "total_duration_sec": sum(c["duration_sec"] for c in clips)}
    state.payload = {
        **state.payload,
        "one_click": {**doc, "versions": [*doc.get("versions", []), draft.model_dump()]},
        "source": "oneclick",
        "current_theme": project.theme,
        "scripts": script,
        "evaluation": {"plans": [plan]},
    }


def _one_click_response(project: WebProject, state: ConversationState) -> dict[str, Any]:
    return {
        "id": project.id,
        **state.payload["one_click"],
        "editable": project.status == "planned" and not state.payload.get("prepared_storyboard"),
        "professional": project.status == "planned" and not is_fake_pipeline_enabled(),
    }


async def _one_click_rows(db, project_id: str, *, lock: bool = False) -> tuple[WebProject, ConversationState]:
    stmt = (select(WebProject, ConversationState)
            .join(ConversationState, ConversationState.conversation_id == WebProject.conversation_id)
            .where(WebProject.id == project_id, WebProject.workspace_id == current_workspace(),
                   WebProject.mode == "oneclick"))
    row = (await db.execute(stmt.with_for_update() if lock else stmt)).one_or_none()
    if not row or "one_click" not in row[1].payload:
        raise HTTPException(404, "项目不存在")
    return row[0], row[1]


def _new_story(topic: str, locale: str, mode: str = "idea", reference: str = ""):
    project_id = uuid.uuid4().hex[:16].upper()
    project = WebProject(id=project_id, conversation_id=f"web:{project_id}", workspace_id=current_workspace(),
                         theme=topic, mode="oneclick", status="planned")
    brief = dict(mode=mode, topic=topic, locale=locale, reference=reference)
    state = ConversationState(conversation_id=project.conversation_id, style_name="emotional_story",
                              payload={"one_click": brief})
    return project, state


def _check_story_edit(project, state, base):
    if project.status != "planned" or state.payload.get("prepared_storyboard"):
        raise HTTPException(409, "项目已进入专业制作，请在工作台继续编辑。")
    if base != len(state.payload["one_click"]["versions"]):
        raise HTTPException(409, "当前版本已更新，请刷新后再操作。")


@router.post("/one-click", status_code=201, dependencies=[Depends(require_web_auth)])
async def create_one_click(body: CreateOneClickRequest) -> dict[str, Any]:
    project, state = _new_story(body.topic, body.locale, body.mode, body.reference)
    _one_click_version(project, state, body.draft)
    async with db_connection.get_session_factory()() as db:
        db.add(project)
        db.add(state)
        await db.commit()
    return _one_click_response(project, state)


# V4 Pro peak rates in CNY per million tokens, including reasoning in the output.
# https://api-docs.deepseek.com/zh-cn/quick_start/pricing/
_WRITING_HOLD = Decimal("0.50")


@router.get("/one-click/writer", dependencies=[Depends(require_web_auth)])
async def story_writer_options():
    return {"enabled": one_click_writer.enabled(), "model": one_click_writer.MODEL,
            "reserve_cny": float(_WRITING_HOLD)}


async def _hold_writing_fee(principal: Principal, ref: str, topic: str):
    # One confirmation can only place one hold, even across a tab reload or a server restart.
    ws = principal.workspace_id
    async with usage.reservation_lock, db_connection.get_session_factory()() as db:
        await db.execute(select(Workspace.id).where(Workspace.id == ws).with_for_update())
        existing = select(UsageCharge.id).filter_by(workspace_id=ws, kind="story_write", ref_id=ref)
        if (await db.execute(existing)).first():
            raise HTTPException(409, "这次编剧请求已提交，请到「我的作品」查看。")
        try:
            await usage.place_hold(db, ws, "story_write", ref, _WRITING_HOLD, topic, principal)
        except usage.QuotaExceeded as exc:
            raise HTTPException(402, str(exc)) from exc
        await db.commit()


@router.post("/one-click/write", status_code=201)
async def write_one_click(
    body: WriteStory | RewriteStory, principal: Principal = Depends(require_web_auth),
) -> dict[str, Any]:
    if not one_click_writer.enabled():
        raise HTTPException(403, "当前工作区未启用 AI 编剧。")
    if body.confirmed_cny != _WRITING_HOLD:
        raise HTTPException(409, "编剧费用已变更，请刷新后重新确认。")

    ref = hashlib.sha256(f"{principal.workspace_id}:{body.request_id}".encode()).hexdigest()
    rewrite = isinstance(body, RewriteStory)
    key = body.project_id if rewrite else ref
    async with get_generation_queue().run(_queue_ticket(key, uses_slot=False)):
        previous = ""
        if rewrite:
            async with db_connection.get_session_factory()() as db:
                project, state = await _one_click_rows(db, body.project_id)
                _check_story_edit(project, state, body.base)
                doc = state.payload["one_click"]
                if doc["mode"] != "idea" or not doc.get("writing") or body.source > body.base:
                    raise HTTPException(409, "请从已保存的 AI 故事选择一个版本。")
                source = doc["versions"][body.source - 1]
                topic, locale, ratio = doc["topic"], doc["locale"], source["ratio"]
                seconds = round(sum(s["seconds"] for s in source["shots"]), 2)
                previous = source["title"] + "\n" + "\n".join(s["text"] or s["visual"] for s in source["shots"])
        else:
            topic, locale, ratio, seconds = body.topic, body.locale, body.ratio, body.seconds

        messages = one_click_writer.messages(topic=topic, locale=locale, seconds=seconds, previous=previous)
        # Bound the input by UTF-8 bytes plus framing, including the selected version on rewrites.
        input_bound = sum(len(m["content"].encode()) for m in messages) + 512
        if input_bound * 9 + one_click_writer.MAX_TOKENS * 27 > _WRITING_HOLD * 1_000_000:
            raise HTTPException(422, "内容超过单次编剧预算，请精简后再试。")
        await _hold_writing_fee(principal, ref, topic)
        try:
            async with asyncio.timeout(155):
                result, inputs, outputs, hits = await one_click_writer.write_story(
                    messages=messages, ratio=ratio, seconds=seconds,
                )
            amount = ((inputs - hits) * 9 + hits * Decimal("0.30") + outputs * 27) / 1_000_000
            if amount > _WRITING_HOLD:
                raise ValueError("Unexpected usage above the confirmed amount")
        except Exception as exc:
            if isinstance(exc, APIStatusError) and exc.status_code in {400, 401, 402, 403, 404, 422, 429}:
                await usage.release("story_write", ref)
                raise HTTPException(502, "编剧服务未接受请求，已释放预留额度。") from None
            # The provider may have processed the request. Never retry a paid call here.
            async with db_connection.get_session_factory()() as db:
                charge = (await db.execute(select(UsageCharge).filter_by(kind="story_write", ref_id=ref))).scalar_one()
                charge.status = "unverified"
                await db.commit()
            raise HTTPException(502, "未能核实编剧用量，额度暂留待核对。未自动重试。") from None

        cost = float(amount.quantize(Decimal("0.0001")))
        if not await usage.settle("story_write", ref, cost):
            raise HTTPException(503, "编剧费用待核对，请勿重复提交。")
        if result is None:
            raise HTTPException(502, "模型未返回完整剧本，本次用量已记录。未自动重试。")

        async with db_connection.get_session_factory()() as db:
            if rewrite:
                project, state = await _one_click_rows(db, body.project_id, lock=True)
                _check_story_edit(project, state, body.base)
            else:
                project, state = _new_story(topic, locale)
                db.add(project)
                db.add(state)
            doc = state.payload["one_click"]
            number = str(len(doc.get("versions", [])) + 1)
            receipt = dict(model=one_click_writer.MODEL, prompt_tokens=inputs, completion_tokens=outputs,
                           cache_hit_tokens=hits, cost_cny=cost, source=body.source if rewrite else None)
            doc["writing"] = {**doc.get("writing", {}), number: receipt}
            _one_click_version(project, state, OneClickDraft.model_validate(result))
            await db.commit()
            return _one_click_response(project, state)


@router.get("/one-click/{project_id}", dependencies=[Depends(require_web_auth)])
async def get_one_click(project_id: str) -> dict[str, Any]:
    async with db_connection.get_session_factory()() as db:
        project, state = await _one_click_rows(db, project_id)
        return _one_click_response(project, state)


@router.post("/one-click/{project_id}/versions", status_code=201, dependencies=[Depends(require_web_auth)])
async def append_one_click_version(project_id: str, body: OneClickVersionRequest) -> dict[str, Any]:
    async with db_connection.get_session_factory()() as db:
        project, state = await _one_click_rows(db, project_id, lock=True)
        # Serialize with professional plan selection without taking a generation slot.
        async with get_generation_queue().run(_queue_ticket(project_id, uses_slot=False)):
            _check_story_edit(project, state, body.base)
            _one_click_version(project, state, body.draft)
            await db.commit()
            return _one_click_response(project, state)


@router.post("/projects", status_code=201, dependencies=[Depends(require_web_auth)])
async def create_project(
    body: CreateProjectRequest,
    bg: BackgroundTasks,
) -> dict[str, Any]:
    video_provider = (body.video_provider or "").strip().lower() or None
    if video_provider:
        try:
            video_registry.get_capabilities(video_provider)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    if body.character:
        try:
            await _character_or_404(body.character, usable=True)
        except HTTPException as exc:  # a bad request field, not a missing URL
            raise HTTPException(status_code=400, detail=exc.detail)

    products = _product_snapshots(body.product_ids)
    project_id = uuid.uuid4().hex[:16].upper()
    conv_id = f"web:{project_id}"
    theme = body.theme.strip()

    async with db_connection.get_session_factory()() as db_sess:
        proj = WebProject(
            id=project_id,
            title=theme[:80],
            theme=theme,
            mode=body.mode,
            status="scripting",
            conversation_id=conv_id,
            video_provider=video_provider,
            workspace_id=current_workspace(),
        )
        db_sess.add(proj)
        await db_sess.commit()
        await db_sess.refresh(proj)

    orch = _build_orchestrator(project_id)
    if products:
        await _get_state_store().save(conv_id, subjects=products)
    if video_provider:
        await _get_state_store().save(conv_id, video_provider=video_provider)
    if body.skill:
        await orch.set_skill(conv_id, body.skill)
    if body.style_name:
        try:
            await orch.set_style(conv_id, body.style_name)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if body.character:
        char = await orch.set_character(conv_id, body.character)
        if char is None:
            raise HTTPException(status_code=400, detail=f"角色 '{body.character}' 不存在")

    ticket = _queue_ticket(project_id, theme)

    async def _run_script_bg() -> None:
        async with get_generation_queue().run(ticket):
            try:
                evaluation = await orch.start_script(
                    conv_id,
                    body.mode,
                    theme,
                    style_name=body.style_name,
                )
                if not evaluation or not evaluation.get("plans"):
                    await update_project_fields(
                        project_id, status="failed", error="内容被拦截或未返回可用方案"
                    )
                    await append_project_event(
                        project_id,
                        "status",
                        {"status": "failed", "message": "内容被拦截或未返回可用方案"},
                    )
                else:
                    first_angle = str(evaluation["plans"][0].get("angle") or "")
                    updates: dict[str, Any] = {"status": "planned", "error": ""}
                    if first_angle:
                        updates["title"] = first_angle[:120]
                    await update_project_fields(project_id, **updates)
            except Exception as exc:
                log.error("[web_api] script failed project=%s: %s", project_id, exc, exc_info=True)
                await orch.record_failure(conv_id, stage="session", exc=exc)
                await update_project_fields(project_id, status="failed", error=str(exc)[:500])
                await append_project_event(
                    project_id,
                    "status",
                    {"status": "failed", "message": f"写稿失败：{str(exc)[:200]}"},
                )

    bg.add_task(_run_script_bg)
    return await _build_project_detail(proj)


@router.get("/projects", dependencies=[Depends(require_web_auth)])
async def list_projects(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    async with db_connection.get_session_factory()() as db_sess:
        projects = (
            await db_sess.execute(
                select(WebProject)
                .where(WebProject.workspace_id == current_workspace(),
                       ~WebProject.conversation_id.startswith(COMMERCIAL_PREFIX))
                .order_by(desc(WebProject.created_at))
                .limit(limit)
            )
        ).scalars().all()
        proj_ids = [p.id for p in projects]
        cover_map: dict[str, str] = {}
        if proj_ids:
            assets = (
                await db_sess.execute(
                    select(WebAsset)
                    .where(WebAsset.project_id.in_(proj_ids), WebAsset.kind == "image")
                    .order_by(WebAsset.created_at.desc())
                )
            ).scalars().all()
            for a in assets:
                cover_map.setdefault(a.project_id, a.id)

    return {
        "items": [
            _project_summary_dict(p, cover_asset_id=cover_map.get(p.id, ""))
            for p in projects
        ]
    }


@router.get("/projects/{project_id}", dependencies=[Depends(require_web_auth)])
async def get_project(project_id: str) -> dict[str, Any]:
    proj = await _load_project_or_404(project_id)
    return await _build_project_detail(proj)


async def _scene_response(operation):
    try:
        return await operation
    except usage.QuotaExceeded as exc:
        raise HTTPException(402, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except scene_store.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/projects/{project_id}/studio", dependencies=[Depends(require_web_auth)])
async def studio_index(project_id: str):
    return await _scene_response(scene_studio.index(project_id))


@router.get("/projects/{project_id}/branches/{branch_id}/studio", dependencies=[Depends(require_web_auth)])
async def studio_view(project_id: str, branch_id: str):
    return await _scene_response(scene_studio.view(project_id, branch_id))


@router.post("/projects/{project_id}/branches/{branch_id}/lifecycle", dependencies=[Depends(require_web_auth)])
async def studio_lifecycle(project_id: str, branch_id: str, body: scene_studio.Lifecycle):
    return await _scene_response(scene_studio.lifecycle(project_id, branch_id, body))


@router.post("/projects/{project_id}/branches/{branch_id}/studio/preview", dependencies=[Depends(require_web_auth)])
async def studio_preview(project_id: str, branch_id: str, body: scene_studio.Change):
    return await _scene_response(scene_studio.command(project_id, branch_id, body, preview=True))


@router.post("/projects/{project_id}/branches/{branch_id}/studio", dependencies=[Depends(require_web_auth)])
async def studio_command(project_id: str, branch_id: str, body: scene_studio.Change):
    return await _scene_response(scene_studio.command(project_id, branch_id, body))


@router.get("/projects/{project_id}/branches", dependencies=[Depends(require_web_auth)])
async def list_scene_branches(project_id: str):
    return await _scene_response(scene_store.read(project_id))


@router.post("/projects/{project_id}/branches", dependencies=[Depends(require_web_auth)])
async def create_scene_branch(project_id: str, body: scene_store.CreateBranch):
    return await _scene_response(scene_store.create(project_id, body))


@router.get("/projects/{project_id}/branches/{branch_id}/graph", dependencies=[Depends(require_web_auth)])
async def read_scene_graph(project_id: str, branch_id: str, revision: int | None = Query(None, ge=1)):
    return await _scene_response(scene_store.read(project_id, branch_id, revision))


@router.post("/projects/{project_id}/branches/{branch_id}/commands", dependencies=[Depends(require_web_auth)])
async def edit_scene_graph(project_id: str, branch_id: str, body: scene_graph.Command):
    return await _scene_response(scene_store.command(project_id, branch_id, body))


@router.post("/projects/{project_id}/branches/{branch_id}/scenes/{scene_id}/quote", dependencies=[Depends(require_web_auth)])
async def scene_quotes(project_id: str, branch_id: str, scene_id: str, body: scene_budget.Options):
    return await _scene_response(scene_budget.preview(project_id, branch_id, scene_id, body))


@router.post("/projects/{project_id}/branches/{branch_id}/compose/quote", dependencies=[Depends(require_web_auth)])
async def compose_quote(project_id: str, branch_id: str, body: scene_budget.Options):
    return await _scene_response(scene_budget.preview(project_id, branch_id, None, body))


async def _confirm_scene(pid, bid, body, bg, compose):
    if (body.mode == "compose") != compose or (body.scene_id is None) != compose:
        raise HTTPException(422, "订单类型与确认入口不一致")
    row, ticket = await _scene_response(scene_budget.reserve(pid, bid, body))
    if ticket:
        bg.add_task(scene_render.run, row, ticket)
    return scene_budget.public(row)


@router.post("/projects/{project_id}/branches/{branch_id}/renders", dependencies=[Depends(require_web_auth)])
async def scene_order(project_id: str, branch_id: str, body: scene_budget.Confirm, bg: BackgroundTasks):
    return await _confirm_scene(project_id, branch_id, body, bg, False)


@router.post("/projects/{project_id}/branches/{branch_id}/compose", dependencies=[Depends(require_web_auth)])
async def compose_branch(project_id: str, branch_id: str, body: scene_budget.Confirm, bg: BackgroundTasks):
    return await _confirm_scene(project_id, branch_id, body, bg, True)


@router.get("/projects/{project_id}/renders/{order_id}", dependencies=[Depends(require_web_auth)])
async def scene_order_status(project_id: str, order_id: str):
    return await _scene_response(scene_budget.get(project_id, order_id))


@router.post("/projects/{project_id}/renders/{order_id}/resume", dependencies=[Depends(require_web_auth)])
async def resume_scene_order(project_id: str, order_id: str, bg: BackgroundTasks):
    row, ticket = await _scene_response(scene_render.resume(project_id, order_id))
    bg.add_task(scene_render.run, row, ticket)
    return scene_budget.public(row)


@router.get("/projects/{project_id}/branches/{branch_id}/renders", dependencies=[Depends(require_web_auth)])
async def scene_order_history(project_id: str, branch_id: str):
    async with db_connection.get_session_factory()() as db:
        await _scene_response(scene_store._branch(db, project_id, branch_id))
        query = scene_budget.orders(project_id).filter_by(branch_id=branch_id)
        rows = (await db.execute(query.order_by(scene_budget.SceneOrder.created_at.desc()).limit(50))).scalars()
        return {"orders": [scene_budget.public(row) for row in rows]}


@router.post("/projects/{project_id}/renders/{order_id}/cancel", dependencies=[Depends(require_web_auth)])
async def cancel_scene_order(project_id: str, order_id: str):
    return await _scene_response(scene_render.cancel(project_id, order_id))


@router.post("/projects/{project_id}/branches/{branch_id}/select", dependencies=[Depends(require_web_auth)])
async def select_scene_result(project_id: str, branch_id: str, body: scene_render.Select):
    return await _scene_response(scene_render.select_candidate(project_id, branch_id, body))


@router.get("/projects/{project_id}/comparisons", dependencies=[Depends(require_web_auth)])
async def get_scene_comparisons(
    project_id: str,
    scope: scene_compare.Scope = Query("final"),
    left_branch_id: str | None = Query(None),
    left_revision: int | None = Query(None, ge=1),
    right_branch_id: str | None = Query(None),
    right_revision: int | None = Query(None, ge=1),
    scene_id: str | None = Query(None),
):
    return await _scene_response(
        scene_compare.read_comparison(
            project_id,
            scope=scope,
            left_branch_id=left_branch_id,
            left_revision=left_revision,
            right_branch_id=right_branch_id,
            right_revision=right_revision,
            scene_id=scene_id,
        )
    )


@router.post("/projects/{project_id}/comparisons/decisions", dependencies=[Depends(require_web_auth)])
async def create_scene_comparison_decision(project_id: str, body: scene_compare.Decision):
    return await _scene_response(scene_compare.record_decision(project_id, body))


_experiment_root = "/projects/{project_id}/experiments/{experiment_id}"


@router.get(_experiment_root + "/report", dependencies=[Depends(require_web_auth)])
async def experiment_results(project_id: str, experiment_id: str):
    return await _scene_response(experiment_report.read(project_id, experiment_id))


@router.post(_experiment_root + "/reports/freeze", dependencies=[Depends(require_web_auth)])
async def freeze_experiment(project_id: str, experiment_id: str, body: experiment_report.Freeze):
    return await _scene_response(experiment_report.freeze(project_id, experiment_id, body))


@router.post(_experiment_root + "/insights/{report_id}/{operation}", dependencies=[Depends(require_web_auth)])
async def review_insight(project_id: str, experiment_id: str, report_id: str,
                         operation: Literal["approve", "revoke"], body: experiment_report.Review):
    return await _scene_response(experiment_report.review(project_id, experiment_id, report_id, operation, body))


@router.get("/experiment-preferences", dependencies=[Depends(require_web_auth)])
async def experiment_preferences(category: str, style: str, platform: experiments.Platform,
                                 account: str, simulated: bool = False):
    from layers.L2_creative.structure_library import experiment_preferences as read_preferences
    async with db_connection.get_session_factory()() as db:
        return await read_preferences(db, category=category, style=style, platform=platform,
                                      account=account, simulated=simulated)


@router.post(_experiment_root + "/imports/preview", dependencies=[Depends(require_web_auth)])
async def preview_observations(project_id: str, experiment_id: str, body: experiment_import.Upload):
    return await _scene_response(experiment_import.upload(project_id, experiment_id, body))


@router.post(_experiment_root + "/imports/confirm", dependencies=[Depends(require_web_auth)])
async def confirm_observations(project_id: str, experiment_id: str, body: experiment_import.Upload):
    return await _scene_response(experiment_import.upload(project_id, experiment_id, body, confirm=True))


@router.post(_experiment_root + "/imports/undo", dependencies=[Depends(require_web_auth)])
async def undo_observations(project_id: str, experiment_id: str, body: experiment_import.Undo):
    return await _scene_response(experiment_import.undo(project_id, experiment_id, body))


@router.get(_experiment_root + "/imports", dependencies=[Depends(require_web_auth)])
async def observation_history(project_id: str, experiment_id: str):
    return await _scene_response(experiment_import.history(project_id, experiment_id))


@router.get(_experiment_root + "/variants/{variant_id}/delivery", dependencies=[Depends(require_web_auth)])
async def experiment_delivery_manifest(project_id: str, experiment_id: str, variant_id: str, download: bool = False):
    manifest, stream = await _scene_response(experiment_delivery.delivery(
        project_id, experiment_id, variant_id, download=download
    ))
    if not download:
        return manifest
    return StreamingResponse(iter(lambda: stream.read(256 * 1024), b""), media_type="video/mp4",
                             headers={"Content-Disposition": f'attachment; filename="{manifest["code"]}.mp4"',
                                      "Cache-Control": "private, no-store"},
                             background=BackgroundTask(stream.close))


@router.get(_experiment_root + "/publications", dependencies=[Depends(require_web_auth)])
async def experiment_publications(project_id: str, experiment_id: str):
    return await _scene_response(experiment_delivery.list_publications(project_id, experiment_id))


@router.post(_experiment_root + "/publications", dependencies=[Depends(require_web_auth)])
async def register_publication(project_id: str, experiment_id: str, body: experiment_delivery.Registration):
    return await _scene_response(experiment_delivery.register(project_id, experiment_id, body))


@router.post(_experiment_root + "/publications/withdraw", dependencies=[Depends(require_web_auth)])
async def withdraw_publication(project_id: str, experiment_id: str, body: experiment_delivery.Withdrawal):
    return await _scene_response(experiment_delivery.register(project_id, experiment_id, body))


# ── Stage 6a: Publish experiments (definition, preview & draft creation) ──────


@router.get("/projects/{project_id}/experiments/options", dependencies=[Depends(require_web_auth)])
async def experiment_options(project_id: str):
    return await _scene_response(experiments.options(project_id))


@router.post("/projects/{project_id}/experiments/preview", dependencies=[Depends(require_web_auth)])
async def preview_experiment(project_id: str, body: experiments.PreviewRequest):
    return await _scene_response(experiments.preview(project_id, body))


@router.post("/projects/{project_id}/experiments", dependencies=[Depends(require_web_auth)])
async def create_experiment(project_id: str, body: experiments.CreateExperimentRequest):
    return await _scene_response(experiments.create(project_id, body))


@router.get("/projects/{project_id}/experiments", dependencies=[Depends(require_web_auth)])
async def list_experiments(project_id: str):
    return await _scene_response(experiments.list_experiments(project_id))


@router.get("/projects/{project_id}/experiments/{experiment_id}", dependencies=[Depends(require_web_auth)])
async def get_experiment_detail(project_id: str, experiment_id: str):
    return await _scene_response(experiments.get_experiment(project_id, experiment_id))


# ── Stage 6b: Batch quote, atomic reservation, incremental render & recovery ──


class _BatchRefBody(BaseModel):
    batch_id: str


@router.get("/projects/{project_id}/experiments/{experiment_id}/batches", dependencies=[Depends(require_web_auth)])
async def list_experiment_batches(project_id: str, experiment_id: str):
    return await _scene_response(experiment_batch.list_batches(project_id, experiment_id))


@router.post("/projects/{project_id}/experiments/{experiment_id}/quote", dependencies=[Depends(require_web_auth)])
async def quote_experiment_batch(
    project_id: str,
    experiment_id: str,
    body: experiment_batch.BatchQuoteRequest | None = None,
):
    return await _scene_response(experiment_batch.quote_experiment(project_id, experiment_id, body))


@router.post(
    "/projects/{project_id}/experiments/{experiment_id}/confirm",
    dependencies=[Depends(require_web_auth),
                  Depends(exact_json_amount("maximum_cny", experiment_batch.BatchConfirmRequest.checked_maximum))],
)
async def confirm_experiment_batch(
    project_id: str,
    experiment_id: str,
    body: experiment_batch.BatchConfirmRequest,
):
    return await _scene_response(experiment_batch.confirm_batch(project_id, experiment_id, body))


@router.post("/projects/{project_id}/experiments/{experiment_id}/cancel", dependencies=[Depends(require_web_auth)])
async def cancel_experiment_batch(
    project_id: str,
    experiment_id: str,
    body: _BatchRefBody,
):
    return await _scene_response(experiment_batch.cancel_batch(project_id, experiment_id, body.batch_id))


@router.post("/projects/{project_id}/experiments/{experiment_id}/resume", dependencies=[Depends(require_web_auth)])
async def resume_experiment_batch(
    project_id: str,
    experiment_id: str,
    body: _BatchRefBody,
):
    return await _scene_response(experiment_batch.resume_batch(project_id, experiment_id, body.batch_id, execute_inline=False))


@router.get("/projects/{project_id}/graph-check", dependencies=[Depends(require_admin)])
async def check_project_graph(project_id: str) -> dict[str, Any]:
    await _load_project_or_404(project_id)
    return await graph_store.report(project_id)


@router.post("/projects/{project_id}/plans/{choice}/select", dependencies=[Depends(require_web_auth)])
async def select_plan(project_id: str, choice: int) -> dict[str, Any]:
    proj = await _load_project_or_404(project_id)
    ticket = _queue_ticket(project_id, uses_slot=False)

    orch = _build_orchestrator(project_id)
    async with get_generation_queue().run(ticket):
        try:
            review = await orch.prepare_storyboard(proj.conversation_id, choice=choice)
        except Exception as exc:
            log.error("[web_api] select_plan failed project=%s: %s", project_id, exc, exc_info=True)
            await update_project_fields(project_id, status="failed", error=str(exc)[:500])
            raise HTTPException(status_code=500, detail=f"准备分镜失败：{str(exc)[:200]}")

    if review is None:
        raise HTTPException(status_code=400, detail=f"方案序号 {choice} 无效或尚无可用方案")

    await update_project_fields(
        project_id,
        status="storyboard_ready",
        storyboard_id=review.get("storyboard_id"),
        title=str(review.get("operator") or proj.title)[:120],
        error="",
    )
    refreshed = await _load_project_or_404(project_id)
    return await _build_project_detail(refreshed)


def _product_snapshots(ids: list[str]) -> list[dict[str, Any]]:
    try:
        return subjects.snapshots(ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/projects/{project_id}/products", dependencies=[Depends(require_web_auth)])
async def set_project_products(project_id: str, body: ProjectProductsRequest) -> dict[str, Any]:
    proj = await _load_project_or_404(project_id)
    if proj.status not in ("planned", "storyboard_ready"):
        raise HTTPException(status_code=400, detail="已经开始生成，换商品请新建项目或单镜重拍")
    async with get_generation_queue().run(_queue_ticket(project_id, uses_slot=False)):
        store = _get_state_store()
        payload = (await store.get(proj.conversation_id)).payload
        review = payload.get("prepared_storyboard")
        products = _product_snapshots(body.product_ids)
        saved = (review or payload).get("subjects") or []
        products += [s for s in saved if is_material(s["id"])]  # the project's places and props stay
        patch: dict[str, Any] = {"subjects": products}
        if review:
            subjects.replace(review, products)
            patch["prepared_storyboard"] = review
        await store.save(proj.conversation_id, **patch)
    return await _build_project_detail(proj)


@router.post("/projects/{project_id}/products/refresh", dependencies=[Depends(require_web_auth)])
async def refresh_project_products(project_id: str) -> dict[str, Any]:
    proj = await _load_project_or_404(project_id)
    async with get_generation_queue().run(_queue_ticket(project_id, uses_slot=False)):
        store = _get_state_store()
        payload = (await store.get(proj.conversation_id)).payload
        key = next((k for k in ("pending_visual_clip_review", "prepared_storyboard", "completed_review")
                    if payload.get(k)), None)
        review = payload[key] if key else payload
        try:
            subjects.refresh(review)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        patch: dict[str, Any] = {"subjects": review.get("subjects") or []}
        if key:
            patch[key] = review
        await store.save(proj.conversation_id, **patch)
    return await _build_project_detail(proj)


@router.post("/projects/{project_id}/character/refresh", dependencies=[Depends(require_web_auth)])
async def refresh_project_character(project_id: str) -> dict[str, Any]:
    """Use the lead's current portraits from now on. Free: shots already made are not re-shot."""
    proj = await _load_project_or_404(project_id)
    async with get_generation_queue().run(_queue_ticket(project_id, uses_slot=False)):
        store = _get_state_store()
        payload = (await store.get(proj.conversation_id)).payload
        key, review = _open_review(payload)
        if review and await roles.refresh(review):
            await store.save(proj.conversation_id, **{key: review})
    return await _build_project_detail(proj)


def _open_review(payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    for key in ("pending_visual_clip_review", "prepared_storyboard", "completed_review"):
        if payload.get(key):
            return key, payload[key]
    return "", None


@router.get("/projects/{project_id}/character/image", dependencies=[Depends(require_web_auth_with_query)])
async def project_character_image(project_id: str, look: Literal["used", "latest"] = "used"):
    """The lead's portrait: the one this project shoots with, or the library's current one."""
    proj = await _load_project_or_404(project_id)
    _, review = _open_review((await _get_state_store().get(proj.conversation_id)).payload)
    if look == "latest":
        now = await roles.latest(review)
        path = roles.image_path({"character_ref_path": now["ref_path"], **now}) if now else None
    else:
        path = roles.image_path(review or {})
    if not path:
        raise HTTPException(status_code=404, detail="这个角色还没有定妆照")
    return _safe_image_response(Path(path))


@router.patch("/projects/{project_id}/shots/{index}", dependencies=[Depends(require_web_auth)])
async def update_shot(
    project_id: str,
    index: int,
    body: UpdateShotRequest,
) -> dict[str, Any]:
    proj = await _load_project_or_404(project_id)
    orch = _build_orchestrator(project_id)
    async with get_generation_queue().run(_queue_ticket(project_id, uses_slot=False)):
        try:
            await orch.update_shot(
                proj.conversation_id,
                index,
                narration=body.narration,
                visual_prompt=body.visual_prompt,
                duration_sec=body.duration_sec,
                shot_params=body.shot_params,
                subject_refs=body.subject_refs,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    refreshed = await _load_project_or_404(project_id)
    detail = await _build_project_detail(refreshed)
    return {"shot": detail["shots"][index], "project": detail}


@router.patch("/projects/{project_id}/shots/{index}/script", dependencies=[Depends(require_web_auth)])
async def edit_shot_script(project_id: str, index: int, body: EditScriptRequest) -> dict[str, Any]:
    """After the final video: change a shot's text for free; the refresh plan quotes the redo."""
    proj = await _load_project_or_404(project_id)
    async with get_generation_queue().run(_queue_ticket(project_id, uses_slot=False)):
        if proj.status != "completed":
            raise HTTPException(status_code=400, detail="成片做好之后才能这样改；审核中请逐镜处理")
        try:
            changed = await _build_orchestrator(project_id).edit_script(
                proj.conversation_id, index, narration=body.narration, visual_prompt=body.visual_prompt,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        detail = await _build_project_detail(await _load_project_or_404(project_id))
        return {"changed": changed, "shot": detail["shots"][index], "project": detail}


class DraftModeRequest(BaseModel):
    enabled: bool


@router.put("/projects/{project_id}/draft-mode", dependencies=[Depends(require_web_auth)])
async def set_draft_mode(project_id: str, body: DraftModeRequest) -> dict[str, Any]:
    """Film the storyboard as cheap drafts first. Free; only before the first shot is made."""
    proj = await _load_project_or_404(project_id)
    async with get_generation_queue().run(_queue_ticket(project_id, uses_slot=False)):
        try:
            await _build_orchestrator(project_id).set_draft_mode(proj.conversation_id, body.enabled)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return await _build_project_detail(await _load_project_or_404(project_id))


class GenerationConfirmation(BaseModel):
    frame_picks: list[int] | None = None
    estimated_total_cny: float | None = None


@router.post("/projects/{project_id}/generate", status_code=202, dependencies=[Depends(require_web_auth)])
async def start_project_generation(
    project_id: str,
    bg: BackgroundTasks,
    body: GenerationConfirmation | None = None,
) -> dict[str, Any]:
    proj = await _load_project_or_404(project_id)
    ticket = _queue_ticket(project_id, proj.title or proj.theme)
    try:
        state = await _get_state_store().get(proj.conversation_id)
        prepared = state.payload.get("prepared_storyboard")
        if not prepared:
            raise HTTPException(status_code=400, detail="没有待生成的分镜，请先选择方案")
        for index, clip in enumerate(prepared.get("enriched_clips") or []):
            _validate_frame_pick(project_id, index, prepared, clip)
        estimate = GenerationOrchestrator.start_estimate(proj.conversation_id, prepared)
        picks = [int(c.get("frame_pick") or 0) for c in prepared.get("enriched_clips", [])]
        if body and ((body.frame_picks is not None and body.frame_picks != picks) or
                     (body.estimated_total_cny is not None and body.estimated_total_cny != estimate.total)):
            raise HTTPException(409, "首帧选择或报价已变动，请刷新后重新确认")
        try:
            gen_cost.check_budget(estimate.total, spent=float(prepared.get("spent_cny") or 0))
        except gen_cost.BudgetExceeded as exc:
            raise HTTPException(status_code=400, detail=f"{exc}，请减少镜头、缩短时长或换更便宜的模型")
        if take_budget.enabled():
            take_budget.open_project(prepared, estimate)
        await _reserve_or_402("project", prepared.get("project_hold", {}).get("id", project_id),
                              estimate.total, title=proj.title or proj.theme)
        # Should the service restart while the film waits for its turn, a resume goes on with this hold.
        await _get_state_store().save(proj.conversation_id, prepared_storyboard=prepared)

        await update_project_fields(project_id, status="generating", error="")
        orch = _build_orchestrator(project_id)

    except BaseException:
        get_generation_queue().drop(ticket)
        raise

    async def _gen_bg() -> None:
        async with get_generation_queue().run(ticket):
            try:
                await orch.start_generation(proj.conversation_id, prepared)
            except Exception as exc:
                await take_budget.close_project(prepared, completed=False)
                log.error("[web_api] start_generation failed project=%s: %s", project_id, exc, exc_info=True)
                await orch.record_failure(proj.conversation_id, stage="clip", exc=exc)
                await update_project_fields(project_id, status="failed", error=str(exc)[:500])
                await append_project_event(
                    project_id,
                    "status",
                    {"status": "failed", "message": f"生成失败：{str(exc)[:200]}"},
                )

    bg.add_task(_gen_bg)
    return {"project_id": project_id, "status": "generating"}


@router.post(
    "/projects/{project_id}/clips/{index}/review",
    status_code=202,
    dependencies=[Depends(require_web_auth)],
)
async def review_project_clip(
    project_id: str,
    index: int,
    body: ReviewClipRequest,
    bg: BackgroundTasks,
) -> dict[str, Any]:
    proj = await _load_project_or_404(project_id)
    if body.action == "regenerate" and take_budget.enabled():
        return await _buy_takes(proj, index, "regenerate", body, bg)
    if body.quote_id and not take_budget.enabled():
        raise HTTPException(409, "报价已失效")
    ticket = _queue_ticket(project_id, proj.title or proj.theme)
    try:
        return await _start_review(proj, index, body, bg, ticket)
    except BaseException:
        get_generation_queue().drop(ticket)
        raise


async def _start_review(
    proj: WebProject, index: int, body: ReviewClipRequest, bg: BackgroundTasks, ticket: Ticket,
) -> dict[str, Any]:
    project_id = proj.id
    state = await _get_state_store().get(proj.conversation_id)
    review = state.payload.get("pending_visual_clip_review")
    if not review:
        raise HTTPException(status_code=400, detail="当前没有待审核的片段")
    current_index = int(review.get("current_index", 0))
    if index != current_index:
        raise HTTPException(
            status_code=400,
            detail=f"当前待审核的是第 {current_index + 1} 段（index={current_index}），而非 index={index}",
        )

    if body.action == "continue" and body.expected_version is not None:
        if body.expected_version != review["enriched_clips"][index].get("current_version"):
            raise HTTPException(409, "当前视频版本已变化，请刷新后确认")
    next_index = index + 1 if body.action == "continue" else index
    clips = review.get("enriched_clips") or []
    if body.action != "cancel" and next_index < len(clips):
        _validate_frame_pick(project_id, next_index, review, clips[next_index])
    note = body.note.strip()
    if body.action == "regenerate":
        if not note and body.hints:
            note = " + ".join(body.hints)
        if not note:
            raise HTTPException(status_code=400, detail="重新生成时请填写改动意见或选择快捷标签")
        clips = review.get("enriched_clips") or []
        clip = clips[current_index] if current_index < len(clips) else {}
        regen_cost = gen_cost.estimate_plan_cost([clip], review.get("video_provider")).total if clip else 0.0
        await _reserve_or_402(
            "clip_regen", project_id, round(regen_cost * body.candidates, 2), title=proj.title or proj.theme
        )

    short = _next_shot_short(proj.conversation_id, review) if body.action == "continue" else 0.0
    if short:
        if body.max_cost_cny is None or body.max_cost_cny < short:
            raise HTTPException(409, take_budget.HOLD_SHORT.format(index + 2, short))
        hold = review["project_hold"]
        await _reserve_or_402("project", hold["id"], short, title=proj.title or proj.theme)
        hold["limit"] = take_budget.price(hold["limit"] + short)
        await _get_state_store().save(proj.conversation_id, pending_visual_clip_review=review)

    total_clips = int(review.get("total_clips", len(review.get("enriched_clips") or [])))
    if body.action == "cancel":
        next_status = "cancelled"
    elif body.action == "continue" and current_index + 1 >= total_clips:
        next_status = "postprod"
    else:
        next_status = "generating"

    await update_project_fields(project_id, status=next_status, error="")
    regen_text = f"@镜头{index + 1} {note}" + (f"（出 {body.candidates} 版）" if body.candidates > 1 else "")
    user_text = {
        "regenerate": regen_text,
        "continue": f"@镜头{index + 1} 用这版",
        "cancel": "取消后续生成",
    }[body.action]
    await append_project_event(
        project_id, "user", {"text": user_text, "clip_index": index, "action": body.action, "hints": body.hints}
    )
    orch = _build_orchestrator(project_id)

    async def _review_bg() -> None:
        async with get_generation_queue().run(ticket):
            try:
                await orch.review_clip(
                    proj.conversation_id,
                    body.action,
                    note,
                    hints=body.hints,
                    candidates=body.candidates if body.action == "regenerate" else 1,
                    **({"presentation": body.presentation_id} if body.presentation_id else {}),
                )
                if body.action == "cancel":
                    await take_budget.close_project(review, completed=False)
                    # Cancelling drops the review. Clip rows alone omit earlier billed attempts and frames.
                    if review.get("spent_cny") is not None:
                        await _get_state_store().save(
                            proj.conversation_id, cancelled_spent_cny=review["spent_cny"],
                            cancelled_takes=review.get("accounted_takes", {}))  # a refund may still come for one
                elif next_status == "postprod":
                    await take_budget.close_project(review, completed=True)
            except Exception as exc:
                log.error("[web_api] review_clip failed project=%s: %s", project_id, exc, exc_info=True)
                await orch.record_failure(proj.conversation_id, stage="clip", exc=exc)
                await update_project_fields(project_id, status="failed", error=str(exc)[:500])
                await append_project_event(
                    project_id,
                    "status",
                    {"status": "failed", "message": f"审核处理失败：{str(exc)[:200]}"},
                )

    bg.add_task(_review_bg)
    return {
        "project_id": project_id,
        "index": index,
        "action": body.action,
        "status": next_status,
    }


@router.post("/projects/{project_id}/resume", status_code=202, dependencies=[Depends(require_web_auth)])
async def resume_project(
    project_id: str,
    bg: BackgroundTasks,
) -> dict[str, Any]:
    proj = await _load_project_or_404(project_id)
    if proj.status != "interrupted":
        raise HTTPException(status_code=400, detail=f"仅 interrupted 状态的项目支持续跑（当前：{proj.status}）")
    ticket = _queue_ticket(project_id, proj.title or proj.theme)
    try:
        return await _start_resume(proj, bg, ticket)
    except BaseException:
        get_generation_queue().drop(ticket)
        raise


def _filmed(conversation_id: str, review: dict[str, Any], index: int) -> bool:
    """Whether a shot has a take to review, with no other video of it still running at the provider."""
    clip = review["enriched_clips"][index]
    take = next((v for v in clip.get("versions") or [] if v.get("n") == clip.get("current_version")), None)
    return bool(clip.get("status") == "waiting_review" and take and os.path.isfile(str(take.get("path") or ""))
                and not GenerationOrchestrator.open_video(conversation_id, index, review))


async def _start_resume(proj: WebProject, bg: BackgroundTasks, ticket: Ticket) -> dict[str, Any]:
    project_id = proj.id
    state = await _get_state_store().get(proj.conversation_id)
    payload = state.payload or {}
    review = payload.get("pending_visual_clip_review")
    prepared = payload.get("prepared_storyboard")
    if not review and not prepared:
        raise HTTPException(status_code=400, detail="找不到可续跑的分镜状态")

    orch = _build_orchestrator(project_id)

    if review:
        enriched_clips = review.get("enriched_clips") or []
        total_clips = int(review.get("total_clips", len(enriched_clips)))
        # Find the first non-locked clip to resume from
        resume_index = next(
            (i for i, c in enumerate(enriched_clips) if c.get("status") != "locked"),
            total_clips,
        )
        if resume_index < total_clips and _filmed(proj.conversation_id, review, resume_index):
            # The stored review is from before the work that was cut off, so this shot still waits for
            # a decision although it is paid for. Ask again: Continue goes on from there.
            await update_project_fields(project_id, status="reviewing", error="")
            await append_project_event(project_id, "status", {
                "status": "reviewing", "message": f"第 {resume_index + 1} 段已经拍好，请确认后继续"})
            get_generation_queue().drop(ticket)
            return {"project_id": project_id, "status": "reviewing", "resume_index": resume_index}
        next_status = "postprod" if resume_index >= total_clips else "generating"
        await update_project_fields(project_id, status=next_status, error="")

        async def _resume_bg() -> None:
            async with get_generation_queue().run(ticket):
                try:
                    if resume_index >= total_clips:
                        await orch.finalize(proj.conversation_id, review)
                    else:
                        await orch.generate_next_clip(
                            proj.conversation_id, review, start_index=resume_index
                        )
                except Exception as exc:
                    log.error("[web_api] resume failed project=%s: %s", project_id, exc, exc_info=True)
                    await orch.record_failure(proj.conversation_id, stage="clip", exc=exc)
                    await update_project_fields(project_id, status="failed", error=str(exc)[:500])
                    await append_project_event(
                        project_id,
                        "status",
                        {"status": "failed", "message": f"续跑失败：{str(exc)[:200]}"},
                    )

        bg.add_task(_resume_bg)
        return {"project_id": project_id, "status": next_status, "resume_index": resume_index}

    await update_project_fields(project_id, status="generating", error="")

    async def _resume_start_bg() -> None:
        async with get_generation_queue().run(ticket):
            try:
                await orch.start_generation(proj.conversation_id, review=prepared)
            except Exception as exc:
                await take_budget.close_project(prepared, completed=False)
                log.error("[web_api] resume start failed project=%s: %s", project_id, exc, exc_info=True)
                await orch.record_failure(proj.conversation_id, stage="clip", exc=exc)
                await update_project_fields(project_id, status="failed", error=str(exc)[:500])
                await append_project_event(
                    project_id,
                    "status",
                    {"status": "failed", "message": f"续跑失败：{str(exc)[:200]}"},
                )

    bg.add_task(_resume_start_bg)
    return {"project_id": project_id, "status": "generating", "resume_index": 0}


@router.post("/projects/{project_id}/score", dependencies=[Depends(require_web_auth)])
async def score_project(project_id: str, body: ScoreRequest) -> dict[str, Any]:
    proj = await _load_project_or_404(project_id)
    orch = _build_orchestrator(project_id)
    state = await _get_state_store().get(proj.conversation_id)
    if not state.get("pending_final_score_session_id"):
        gs_id = state.get("generation_session_id")
        if gs_id:
            await _get_state_store().save(
                proj.conversation_id, pending_final_score_session_id=gs_id
            )
    outcome = await orch.submit_final_score(proj.conversation_id, body.score)
    if outcome is None:
        raise HTTPException(status_code=400, detail="当前项目尚无可评分的生成会话")
    return {
        "project_id": project_id,
        "score": body.score,
        "memory_written": outcome.memory_written,
        "memory_id": outcome.memory_id,
        "message": outcome.to_feishu_line(),
    }


@router.get("/projects/{project_id}/events", dependencies=[Depends(require_web_auth_with_query)])
async def stream_project_events(
    project_id: str,
    request: Request,
    after: int | None = Query(default=None, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    await _load_project_or_404(project_id)

    cursor = 0
    if after is not None:
        cursor = max(cursor, int(after))
    if last_event_id:
        try:
            cursor = max(cursor, int(last_event_id.strip()))
        except ValueError:
            pass

    broadcaster = get_event_broadcaster()

    def _format_sse(ev: dict[str, Any]) -> str:
        ev_id = ev.get("id", 0)
        ev_type = ev.get("type", "message")
        data = json.dumps(ev, ensure_ascii=False)
        return f"id: {ev_id}\nevent: {ev_type}\ndata: {data}\n\n"

    async def _event_generator():
        async with broadcaster.subscribe(project_id) as queue:
            last_sent_id = cursor
            # Replay missed persisted events first
            async with db_connection.get_session_factory()() as db_sess:
                missed = (
                    await db_sess.execute(
                        select(WebProjectEvent)
                        .where(
                            WebProjectEvent.project_id == project_id,
                            WebProjectEvent.id > cursor,
                        )
                        .order_by(WebProjectEvent.id.asc())
                    )
                ).scalars().all()

            for row in missed:
                ev = {
                    "id": int(row.id),
                    "project_id": row.project_id,
                    "type": row.type,
                    "payload": row.payload or {},
                    "created_at": row.created_at.isoformat() if row.created_at else "",
                }
                last_sent_id = max(last_sent_id, int(row.id))
                yield _format_sse(ev)

            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=SSE_HEARTBEAT_SEC)
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                ev_id = int(ev.get("id") or 0)
                if ev_id and ev_id <= last_sent_id:
                    continue
                if ev_id:
                    last_sent_id = ev_id
                yield _format_sse(ev)

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def stream_file_response(
    file_path: Path,
    request: Request,
    *,
    media_type: str | None = None,
    download_name: str | None = None,
) -> StreamingResponse:
    """Serve a local file with HTTP Range support (video seeking in the browser)."""
    file_size = file_path.stat().st_size
    headers: dict[str, str] = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=3600",
    }
    if download_name:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(download_name)}"

    range_header = request.headers.get("range")
    start = 0
    end = max(0, file_size - 1)
    status_code = 200

    if range_header:
        match = _RANGE_RE.match(range_header.strip())
        if not match:
            raise HTTPException(status_code=416, detail="无效的 Range 请求头")
        raw_start, raw_end = match.groups()
        if raw_start == "" and raw_end == "":
            raise HTTPException(status_code=416, detail="无效的 Range 请求头")
        if raw_start == "":
            suffix_len = int(raw_end)
            start = max(0, file_size - suffix_len)
            end = max(0, file_size - 1)
        else:
            start = int(raw_start)
            end = int(raw_end) if raw_end != "" else max(0, file_size - 1)
        if start >= file_size or end < start:
            raise HTTPException(
                status_code=416,
                detail="请求范围超出文件大小",
                headers={"Content-Range": f"bytes */{file_size}"},
            )
        end = min(end, file_size - 1)
        status_code = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

    content_length = (end - start + 1) if file_size > 0 else 0
    headers["Content-Length"] = str(content_length)

    def _file_iterator(path: Path, offset: int, length: int, chunk_size: int = 64 * 1024):
        with open(path, "rb") as f:
            f.seek(offset)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(chunk_size, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(
        _file_iterator(file_path, start, content_length),
        status_code=status_code,
        media_type=media_type or "application/octet-stream",
        headers=headers,
    )


@router.get("/assets/{asset_id:path}", dependencies=[Depends(require_web_auth_with_query)])
async def get_asset(
    asset_id: str,
    request: Request,
    download: bool = Query(default=False),
) -> StreamingResponse:
    # Reject any traversal / path-separator attempt in asset_id immediately
    if not asset_id or "/" in asset_id or "\\" in asset_id or ".." in asset_id:
        raise HTTPException(status_code=400, detail="非法资产标识")

    async with db_connection.get_session_factory()() as db_sess:
        asset = await db_sess.get(WebAsset, asset_id)
        owner = await db_sess.get(WebProject, asset.project_id) if asset is not None else None
        if (asset is None or owner is None or is_commercial(owner)
                or (owner.workspace_id or "default") != current_workspace()):
            raise HTTPException(status_code=404, detail="资产不存在")

    try:
        file_path: Path = resolve_safe_asset_path(asset.rel_path)
    except ValueError:
        raise HTTPException(status_code=403, detail="禁止访问输出目录以外的文件")

    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="资产文件不存在")

    return stream_file_response(
        file_path,
        request,
        media_type=asset.mime_type,
        download_name=(asset.title or file_path.name) if download else None,
    )


# ── Round 2: cost estimate & character asset library ────────────────────────


@router.get("/projects/{project_id}/estimate", dependencies=[Depends(require_web_auth)])
async def get_project_estimate(project_id: str) -> dict[str, Any]:
    """Per-shot cost estimate of the prepared / in-progress storyboard."""
    proj = await _load_project_or_404(project_id)
    payload = (await _get_state_store().get(proj.conversation_id)).payload
    review = payload.get("pending_visual_clip_review") or payload.get("prepared_storyboard")
    if not review:
        raise HTTPException(status_code=400, detail="还没有分镜，无法预估费用")
    provider = _project_provider(proj, payload, review)
    est = gen_cost.estimate_plan_cost(review.get("enriched_clips") or [], provider)
    out = est.to_dict()
    out["video"] = _provider_dict(provider)
    out["spent_cny"] = round(float(review.get("spent_cny") or 0.0), 2)
    return out


class CharacterAssetUpload(BaseModel):
    view: str = Field(default="front")
    filename: str = Field(..., min_length=1, max_length=200)
    data_base64: str = Field(..., min_length=10)


class CharacterAssetPatch(BaseModel):
    enabled: bool | None = None
    view: str | None = None


class TurnaroundRequest(BaseModel):
    views: list[str] = Field(default_factory=lambda: ["front", "three_quarter", "side"])
    confirm: bool = False


class AdoptCandidateRequest(BaseModel):
    candidate: str = Field(..., min_length=1, max_length=200)
    view: str = "front"


class CharacterBody(BaseModel):
    display_name: str = Field(..., max_length=char_store.MAX_NAME)
    visual_tags: str = Field(..., max_length=char_store.MAX_TAGS)
    description: str = Field(default="", max_length=char_store.MAX_TEXT)
    kind: str = "fictional"
    profile: dict[str, Any] = Field(default_factory=dict)
    compatible_styles: list[str] = Field(default_factory=list)


class CharacterPatchBody(BaseModel):
    display_name: str | None = Field(default=None, max_length=char_store.MAX_NAME)
    visual_tags: str | None = Field(default=None, max_length=char_store.MAX_TAGS)
    description: str | None = Field(default=None, max_length=char_store.MAX_TEXT)
    kind: str | None = None
    profile: dict[str, Any] | None = None
    compatible_styles: list[str] | None = None


class ConsentBody(BaseModel):
    signer: str = Field(..., max_length=char_store.MAX_NAME)
    scope: str = Field(..., max_length=char_store.MAX_TEXT)
    confirmed: bool = False
    filename: str = Field(..., min_length=1, max_length=200)
    data_base64: str = Field(..., min_length=10)


def _decode_base64(data: str) -> bytes:
    import base64
    import binascii

    try:
        return base64.b64decode(data.split(",", 1)[-1], validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="文件数据不是合法的 base64")


async def _character_or_404(key: str, *, writable: bool = False, usable: bool = False) -> dict[str, Any]:
    """Look up a live character. ``writable``: not an example; ``usable``: a real person has consent."""
    try:
        item = await char_store.get_any(key)
    except Exception as exc:  # noqa: BLE001 - examples still work without the database
        log.warning("[web_api] character store unavailable: %s", exc)
        item = None
        if not char_store.is_custom_key(key):
            preset = char_mgr_get(key)
            item = {**char_store.preset_dict(preset), "builtin": True} if preset and preset.builtin else None
    if item is None:
        raise HTTPException(status_code=404, detail=f"角色 '{key}' 不存在")
    if writable and item.get("builtin"):
        raise HTTPException(status_code=400, detail="示例角色不能修改，请先复制一份再改")
    if usable and not char_store.usable(item):
        raise HTTPException(status_code=400, detail="真人角色需要先上传本人授权，才能用来生成")
    return item


def char_mgr_get(key: str):
    from layers.L2_creative.character_manager import get_character

    return get_character(key)


def _asset_public(a: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in a.items() if k != "path"}
    if not str(a.get("id", "")).startswith("yaml:"):
        out["url"] = f"/api/v1/web/character-assets/{a['id']}/file"
    return out


def _character_public(item: dict[str, Any], assets: list[dict[str, Any]], db_ok: bool) -> dict[str, Any]:
    consent = item.get("consent")
    return {
        "key": item["key"],
        "display_name": item["display_name"],
        "description": item.get("description", ""),
        "visual_tags": item.get("visual_tags", ""),
        "profile": item.get("profile") or {},
        "compatible_styles": item.get("compatible_styles") or [],
        "kind": item.get("kind", "fictional"),
        "builtin": bool(item.get("builtin")),
        "source_key": item.get("source_key"),
        # never the stored file path
        "consent": (
            {"signer": consent.get("signer", ""), "scope": consent.get("scope", ""),
             "filename": consent.get("filename", ""), "confirmed_at": consent.get("confirmed_at", "")}
            if consent else None
        ),
        "usable": char_store.usable(item),
        "assets": [_asset_public(a) for a in assets],
        "enabled_count": sum(1 for a in assets if a.get("enabled", True)),
        "db_available": db_ok,
    }


async def _character_detail(item: dict[str, Any]) -> dict[str, Any]:
    preset = None if char_store.is_custom_key(item["key"]) else char_mgr_get(item["key"])
    try:
        if preset is not None:
            await char_assets.sync_from_yaml(preset)
        assets = await char_assets.list_assets(item["key"])
        db_ok = True
    except Exception as exc:  # noqa: BLE001
        log.warning("[web_api] character assets unavailable: %s", exc)
        assets, db_ok = (char_assets.yaml_assets(preset) if preset else []), False
    return _character_public(item, assets, db_ok)


@router.get("/characters", dependencies=[Depends(require_web_auth)])
async def list_character_library() -> dict[str, Any]:
    """Example characters (read-only) first, then the user's own."""
    items: list[dict[str, Any]] = [
        {**char_store.preset_dict(c), "builtin": True} for c in list_characters() if c.builtin
    ]
    try:
        items += await char_store.list_custom()
    except Exception as exc:  # noqa: BLE001
        log.warning("[web_api] character store unavailable: %s", exc)
    return {
        "characters": [await _character_detail(i) for i in items],
        "views": [{"value": v, "label": char_assets.VIEW_LABELS[v]} for v in char_assets.VIEWS],
        "kinds": [{"value": k, "label": char_store.KIND_LABELS[k]} for k in char_store.KINDS],
        "image_cost_cny": float(_get_settings().image_cost_cny),
    }


@router.post("/characters", status_code=201, dependencies=[Depends(require_web_auth)])
async def create_character(body: CharacterBody) -> dict[str, Any]:
    try:
        item = await char_store.create(body.model_dump())
    except char_store.CharacterError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return await _character_detail(item)


@router.get("/characters/{key}", dependencies=[Depends(require_web_auth)])
async def get_character_detail(key: str) -> dict[str, Any]:
    return await _character_detail(await _character_or_404(key))


@router.patch("/characters/{key}", dependencies=[Depends(require_web_auth)])
async def patch_character(key: str, body: CharacterPatchBody) -> dict[str, Any]:
    await _character_or_404(key, writable=True)
    try:
        item = await char_store.update(key, body.model_dump(exclude_none=True))
    except char_store.CharacterError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except char_store.CharacterNotFound:
        raise HTTPException(status_code=404, detail=f"角色 '{key}' 不存在")
    return await _character_detail(item)


@router.post("/characters/{key}/copy", status_code=201, dependencies=[Depends(require_web_auth)])
async def copy_character(key: str) -> dict[str, Any]:
    await _character_or_404(key)
    try:
        item = await char_store.copy(key)
    except char_store.CharacterError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return await _character_detail(item)


@router.delete("/characters/{key}", status_code=204, dependencies=[Depends(require_web_auth)])
async def delete_character(key: str) -> None:
    """Soft delete: hidden from lists and new projects; existing projects keep working."""
    await _character_or_404(key, writable=True)
    try:
        await char_store.soft_delete(key)
    except char_store.CharacterNotFound:
        raise HTTPException(status_code=404, detail=f"角色 '{key}' 不存在")


@router.post("/characters/{key}/consent", dependencies=[Depends(require_web_auth)])
async def upload_character_consent(key: str, body: ConsentBody) -> dict[str, Any]:
    await _character_or_404(key, writable=True)
    try:
        item = await char_store.record_consent(
            key, signer=body.signer, scope=body.scope, confirmed=body.confirmed,
            filename=body.filename, data=_decode_base64(body.data_base64),
        )
    except char_store.CharacterError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return await _character_detail(item)


@router.post("/characters/{key}/assets", status_code=201, dependencies=[Depends(require_web_auth)])
async def upload_character_asset(key: str, body: CharacterAssetUpload) -> dict[str, Any]:
    await _character_or_404(key, writable=True)
    data = _decode_base64(body.data_base64)
    try:
        asset = await char_assets.save_upload(key, body.view, body.filename, data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    await char_store.refresh()
    return _asset_public(asset)


@router.patch("/character-assets/{asset_id}", dependencies=[Depends(require_web_auth)])
async def patch_character_asset(asset_id: str, body: CharacterAssetPatch) -> dict[str, Any]:
    if not asset_id.isalnum():
        raise HTTPException(status_code=400, detail="非法资产标识")
    existing = await char_assets.get_asset(asset_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="参考图不存在")
    await _character_or_404(existing["character_key"], writable=True)
    try:
        asset = await char_assets.update_asset(asset_id, enabled=body.enabled, view=body.view)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if asset is None:
        raise HTTPException(status_code=404, detail="参考图不存在")
    await char_store.refresh()
    return _asset_public(asset)


def _safe_image_response(path: Path):
    from fastapi.responses import FileResponse

    if not path.is_file() or path.suffix.lower() not in char_assets.ALLOWED_EXTS:
        raise HTTPException(status_code=404, detail="图片不存在")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=600"})


@lru_cache(maxsize=64)
def _portrait_thumb(path: str, mtime_ns: int) -> bytes:
    """列表里用的小图；原图一张就有一两 MB。mtime 进缓存键，换图后自动重做。"""
    from PIL import Image, ImageOps

    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
    image.thumbnail((640, 860))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=84, optimize=True)
    return buffer.getvalue()


@router.get("/character-assets/{asset_id}/file", dependencies=[Depends(require_web_auth_with_query)])
async def get_character_asset_file(asset_id: str, thumb: bool = False):
    if not asset_id.isalnum():
        raise HTTPException(status_code=400, detail="非法资产标识")
    asset = await char_assets.get_asset(asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="参考图不存在")
    await _character_or_404(asset["character_key"])
    # only files registered in the table are served (no user-supplied paths)
    path = char_assets.resolve_path(asset["path"])
    original = _safe_image_response(path)
    if not thumb:
        return original
    try:
        data = await asyncio.to_thread(_portrait_thumb, str(path), path.stat().st_mtime_ns)
    except (OSError, ValueError):
        return original
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=600"})


_TURNAROUND_PROMPTS = {
    "front": "front view, facing the camera, neutral expression, full head and shoulders",
    "three_quarter": "three-quarter view, head turned 45 degrees, head and shoulders",
    "side": "side profile view, head and shoulders",
    "half_body": "half-body portrait, waist up, natural pose",
    "full_body": "full-body shot, standing, head to toe",
    "back": "back view, from behind",
    "expression": "close-up, smiling expression",
}


def _candidate_dir(key: str) -> Path:
    d = char_assets.upload_dir(key) / "candidates"
    d.mkdir(parents=True, exist_ok=True)
    return d


@router.post("/characters/{key}/turnaround", dependencies=[Depends(require_web_auth)])
async def generate_turnaround(key: str, body: TurnaroundRequest) -> dict[str, Any]:
    """Generate candidate reference views. Without ``confirm`` only the cost estimate is returned.

    With no reference image yet (a character just described in words) this is text-to-image:
    the first adopted view becomes the reference for the next ones.
    """
    await _character_or_404(key, writable=True, usable=True)
    char = await char_store.profile_for(key)
    views = [v for v in body.views if v in _TURNAROUND_PROMPTS][:7]
    if not views:
        raise HTTPException(status_code=400, detail="请至少选择一个视角")
    estimate = round(len(views) * float(_get_settings().image_cost_cny), 2)
    if not body.confirm:
        return {"confirm_required": True, "views": views, "estimated_cost_cny": estimate}
    await _reserve_or_402("turnaround", key, estimate, title=char.display_name)

    from layers.L3_visual.text_to_image import generate_image

    ref = char.best_ref_path()
    out_dir = _candidate_dir(key)
    candidates = []
    for view in views:
        name = f"{view}_{uuid.uuid4().hex[:8]}.png"
        prompt = (
            f"{char.visual_tags}. {_TURNAROUND_PROMPTS[view]}. character reference sheet, "
            "plain light grey background, soft studio lighting, no text"
        )
        try:
            await generate_image(
                prompt=prompt,
                output_path=str(out_dir / name),
                aspect_ratio="3:4",
                character_ref_path=str(ref) if ref else None,
            )
            candidates.append({
                "view": view,
                "candidate": name,
                "url": f"/api/v1/web/characters/{key}/candidates/{name}",
            })
        except Exception as exc:  # noqa: BLE001
            log.warning("[web_api] turnaround %s/%s failed: %s", key, view, exc)
            candidates.append({"view": view, "candidate": "", "error": str(exc)[:200]})
    return {"confirm_required": False, "estimated_cost_cny": estimate, "candidates": candidates}


def _candidate_path(key: str, name: str) -> Path:
    if not re.fullmatch(r"[a-z_]+_[0-9a-f]{8}\.png", name or ""):
        raise HTTPException(status_code=400, detail="非法候选文件名")
    return _candidate_dir(key) / name


@router.get("/characters/{key}/candidates/{name}", dependencies=[Depends(require_web_auth_with_query)])
async def get_turnaround_candidate(key: str, name: str):
    await _character_or_404(key)
    return _safe_image_response(_candidate_path(key, name))


@router.post("/characters/{key}/candidates/adopt", status_code=201, dependencies=[Depends(require_web_auth)])
async def adopt_turnaround_candidate(key: str, body: AdoptCandidateRequest) -> dict[str, Any]:
    await _character_or_404(key, writable=True)
    path = _candidate_path(key, body.candidate)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="候选图不存在")
    try:
        asset = await char_assets.register_generated(key, body.view, str(path))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    await char_store.refresh()
    return _asset_public(asset)


class RefreshRequest(BaseModel):
    plan_id: str


_PLAN_CHANGED = "情况有变化，请重新确认价格"


async def _current_plan(review: dict, provider: str) -> dict[str, Any]:
    person = await roles.latest(review)
    return _refresh_plan(review, provider, subjects.latest_versions(review.get("subjects") or []),
                         person["version"] if person else None)


def _refresh_plan(
    review: dict, provider: str, latest: dict[str, str], character: str | None = None,
) -> dict[str, Any]:
    projection = graph.build(review, latest, character)
    changes = graph.planned_changes(projection)
    items = []
    for i, clip in enumerate(review.get("enriched_clips") or []):
        reasons = list(dict.fromkeys(
            "material" if r.kind == "subject" and is_material(r.subject_id) else r.kind
            for r in changes.get(f"shot:{i}", [])))
        if not reasons or not clip.get("versions"):
            continue
        # Narration is made once during composition. Chained shots reuse the tail frame.
        cost = gen_cost.estimate_clip_cost(
            provider, clip["duration_sec"], quality=clip.get("quality") or "standard",
            fresh_first_frame=clip.get("first_frame_source") != "chain",
        ).total
        items.append({"kind": "reshoot", "index": i, "reasons": reasons, "cost_cny": cost})
    if items or "final" in changes:
        # Re-made shots change the cut; new narration also means a new voice-over and subtitles.
        final = changes.get("final", [])
        sound = [k for k in graph.SOUNDTRACK if any(r.kind == k for r in final)]
        reasons = (["final"] if items or any(r.kind not in graph.SOUNDTRACK for r in final) else []) + sound
        items.append({"kind": "recompose", "reasons": reasons, "cost_cny": _recompose_cost(review, provider)})
    # Bind even equal-priced plans to the inputs the user saw (e.g. another photo replacement).
    signature = json.dumps([items, provider, projection.nodes], sort_keys=True).encode()
    return {
        "items": items,
        "total_cny": round(sum(item["cost_cny"] for item in items), 2),
        "plan_id": hashlib.sha256(signature).hexdigest(),
    }


async def _completed_review(proj: WebProject) -> tuple[dict, str]:
    payload = (await _get_state_store().get(proj.conversation_id)).payload
    review = payload.get("completed_review")
    if proj.status != "completed" or not review or payload.get("pending_visual_clip_review"):
        raise HTTPException(status_code=400, detail="审核中请逐镜处理")
    return review, _project_provider(proj, payload, review)


@router.get("/projects/{project_id}/refresh-plan", dependencies=[Depends(require_web_auth)])
async def quote_refresh(project_id: str) -> dict[str, Any]:
    proj = await _load_project_or_404(project_id)
    review, provider = await _completed_review(proj)
    return await _current_plan(review, provider)


async def _final_plan(review: dict, provider: str, only: list[int] | None = None) -> dict[str, Any]:
    person = await roles.latest(review)
    return finals.plan(review, subjects.latest_versions(review.get("subjects") or []),
                       person["version"] if person else None, _recompose_cost(review, provider), only)


@router.get("/projects/{project_id}/final-plan", dependencies=[Depends(require_web_auth)])
async def quote_finals(project_id: str, shots: str | None = Query(None, pattern=r"^(\d+(,\d+)*)?$")) -> dict[str, Any]:
    """Price of turning the drafts in use into full-resolution finals (``shots``: only these)."""
    proj = await _load_project_or_404(project_id)
    review, provider = await _completed_review(proj)
    return await _final_plan(review, provider, None if shots is None else [int(s) for s in shots.split(",") if s])


class FinalsRequest(BaseModel):
    plan_id: str
    shots: list[int] = Field(..., min_length=1, max_length=100)


@router.post("/projects/{project_id}/finals", status_code=202, dependencies=[Depends(require_web_auth)])
async def make_finals(project_id: str, body: FinalsRequest, bg: BackgroundTasks) -> dict[str, str]:
    return await _start_plan(
        project_id, body.plan_id, bg, lambda review, provider: _final_plan(review, provider, body.shots), "出正片")


async def _execute_refresh(
    orch: GenerationOrchestrator, cid: str, plan: dict, provider: str, charge: str, replan: Callable,
) -> None:
    items = plan["items"]
    completed = 0
    charged = 0.0
    step = "核对价格"
    try:
        # Products may change while this project waits for a slot.
        review = (await orch.state_store.get(cid)).payload["completed_review"]
        quoted_subjects = subjects.latest_versions(review.get("subjects") or [])
        quoted_character = await roles.latest(review)
        if (await replan(review, provider))["plan_id"] != plan["plan_id"]:
            raise ValueError(_PLAN_CHANGED)
        for item in items:
            if completed and subjects.latest_versions(review.get("subjects") or []) != quoted_subjects:
                step = "核对商品"
                raise ValueError(_PLAN_CHANGED)
            if completed and await roles.latest(review) != quoted_character:
                step = "核对角色"
                raise ValueError(_PLAN_CHANGED)
            if item["kind"] == "finish":
                i = item["index"]
                step = f"镜头 {i + 1} 出正片"
                version = await orch.finish_draft(cid, i, item["version"])
                charged += item["cost_cny"]
                step = f"选用镜头 {i + 1} 的新版本"
                await orch.select_clip_version(cid, i, version, source="refresh")
                review = (await orch.state_store.get(cid)).payload["completed_review"]
            elif item["kind"] == "reshoot":
                i = item["index"]
                step = f"重拍镜头 {i + 1}"
                reasons = item["reasons"]
                note = next((text for kind, text in (
                    ("subject", "换成商品的新图"), ("character", "换成角色的新定妆照"),
                    ("material", "按新的场景和道具重拍"), ("script", "按新的画面描述重拍"),
                ) if kind in reasons), "")
                made = await orch.reshoot_clip(
                    cid, i, note, rechain="chain" in reasons, batch_refresh=True,
                )
                if not made:
                    raise RuntimeError("未生成新版本，请检查项目预算")
                charged += item["cost_cny"]
                step = f"选用镜头 {i + 1} 的新版本"
                review = (await orch.state_store.get(cid)).payload["completed_review"]
                version = review["enriched_clips"][i]["versions"][-1]["n"]
                await orch.select_clip_version(cid, i, version, source="refresh")
            else:
                step = "重新合成成片"
                if not await orch.recompose_final(cid):
                    raise RuntimeError("未能生成成片")
                charged += item["cost_cny"]
            completed += 1
    except Exception as exc:
        attempts = getattr(exc, "video_attempts", None)
        if attempts:
            # Keep the quote when no receipt is available. An explicit zero only releases
            # the video portion: newly generated first frames still count.
            if any(a.actual_cny is not None for a in attempts):
                frames = gen_cost.generated_frame_cost(exc)
                charged += min(item["cost_cny"], video_registry.attempts_cost(attempts) + frames)
            else:
                charged += item["cost_cny"]
        reason = _PLAN_CHANGED if str(exc) == _PLAN_CHANGED else "请检查预算或稍后重试"
        if isinstance(exc, gen_cost.BudgetExceeded):
            reason = "已达到项目预算，请调整预算后再试"
        message = f"已完成 {completed}/{len(items)} 项，在「{step}」时停止。{reason}"
        await orch.notifier.send_text(cid, message)
        raise RuntimeError(message) from exc
    finally:
        # Release unstarted items. The existing estimates are per-run, not a provider invoice.
        if charged:
            await usage.settle("refresh", charge, round(charged, 2))
        else:
            await usage.release("refresh", charge)


@router.post("/projects/{project_id}/refresh", status_code=202, dependencies=[Depends(require_web_auth)])
async def refresh_project(project_id: str, body: RefreshRequest, bg: BackgroundTasks) -> dict[str, str]:
    return await _start_plan(project_id, body.plan_id, bg, _current_plan, "确认更新")


async def _start_plan(
    project_id: str, plan_id: str, bg: BackgroundTasks, replan: Callable, title: str,
) -> dict[str, str]:
    """Check the plan the person confirmed is still the same, hold its price, run it in the background."""
    proj = await _load_project_or_404(project_id)
    ticket = _queue_ticket(project_id, proj.title or proj.theme)
    charge = f"{project_id}:{uuid.uuid4().hex}"
    reserved = False
    try:
        review, provider = await _completed_review(proj)
        plan = await replan(review, provider)
        if plan_id != plan["plan_id"]:
            raise HTTPException(status_code=409, detail=_PLAN_CHANGED)
        if not plan["items"]:
            raise HTTPException(status_code=400, detail="没有要更新的内容")
        try:
            gen_cost.check_budget(plan["total_cny"], spent=float(review.get("spent_cny") or 0))
        except gen_cost.BudgetExceeded as exc:
            raise HTTPException(status_code=402, detail=str(exc)) from exc
        await _reserve_or_402("refresh", charge, plan["total_cny"], title=proj.title or proj.theme)
        reserved = True
        orch = _build_orchestrator(project_id)
        await append_project_event(project_id, "user", {"text": f"{title} {len(plan['items'])} 项", "action": "refresh"})
        await update_project_fields(project_id, status="generating", error="")
        bg.add_task(_run_in_background(
            project_id, proj, "refresh", "completed",
            lambda: _execute_refresh(orch, proj.conversation_id, plan, provider, charge, replan), ticket=ticket,
        ))
    except BaseException:
        get_generation_queue().drop(ticket)
        if reserved:
            await usage.release("refresh", charge)
        raise
    return {"project_id": project_id, "status": "generating"}


def _take_note(body):
    return body.note.strip() or " + ".join(body.hints) or ("接上一段新的结尾画面" if body.rechain else "")


async def _take_plan(proj, index, action, body, exclude=None):
    payload = (await _get_state_store().get(proj.conversation_id)).payload
    key = "pending_visual_clip_review" if payload.get("pending_visual_clip_review") else "completed_review"
    review = payload.get(key) or {}
    clips = review.get("enriched_clips") or []
    if not 0 <= index < len(clips):
        raise HTTPException(404, "镜头不存在")
    active = key == "pending_visual_clip_review"
    if action == "regenerate":
        if not active or index != review.get("current_index"):
            raise HTTPException(400, "当前镜头不在审核中")
    elif clips[index].get("status") not in ("locked", "done") or (active and index >= review["current_index"]):
        raise HTTPException(400, "只能重拍已经通过的镜头")
    if body.rechain and (not index or clips[index].get("first_frame_source") != "chain"):
        raise HTTPException(400, "当前版本不是接拍镜头")
    if not _take_note(body):
        raise HTTPException(422 if action == "reshoot" else 400, "请填写重拍意见")
    provider = review.get("video_provider") or video_registry.default_provider_name()
    if body.draft and not video_registry.get_capabilities(provider).drafts:
        raise HTTPException(400, "当前视频模型不支持先拍样片")
    try:
        plan = await take_budget.quote(proj.id, review, index, action, _take_note(body),
                                       body.candidates, body.retries_per_take, body.rechain, exclude,
                                       quality=take_budget.quality_of(clips[index], provider, body.draft))
    except (ValueError, KeyError) as exc:
        raise HTTPException(409, "输入或价格不可用，请同步后重新报价") from exc
    if body.blind:
        plan["blind"] = True
        plan["quote_id"] = frame_review.digest([plan["quote_id"], "blind"])
    return plan, review, key


@router.post("/projects/{project_id}/clips/{index}/take-quote", dependencies=[Depends(require_web_auth)])
async def quote_takes(project_id: str, index: int, body: TakeQuoteRequest):
    proj = await _load_project_or_404(project_id)
    if not take_budget.enabled():
        raise HTTPException(409, "按预算重拍已关闭")
    return (await _take_plan(proj, index, body.action, body))[0]


@router.get("/projects/{project_id}/take-batches/{batch_id}", dependencies=[Depends(require_web_auth)])
async def get_takes(project_id: str, batch_id: str):
    await _load_project_or_404(project_id)
    batch = await take_budget.find(project_id, id=batch_id)
    if not batch:
        raise HTTPException(404, "批次不存在")
    return take_budget.public(batch)


_waiters: dict[str, asyncio.Task] = {}


@router.post("/projects/{project_id}/take-batches/{batch_id}/cancel", dependencies=[Depends(require_web_auth)])
async def cancel_takes(project_id: str, batch_id: str):
    await _load_project_or_404(project_id)
    batch = await take_budget.find(project_id, id=batch_id)
    if not batch:
        raise HTTPException(404, "批次不存在")
    if batch.status == "cancelled":
        return take_budget.public(batch)
    if not await take_budget.finish(batch, "cancelled", only_queued=True):
        raise HTTPException(409, "只能取消尚未开始的重拍")
    if task := _waiters.get(batch_id):
        task.cancel()
    await update_project_fields(project_id, status=batch.quote["restore"], error="")
    await append_project_event(project_id, "status", {"status": batch.quote["restore"], "message": "已取消并释放预扣"})
    return take_budget.public(batch)


async def _release_unstarted(proj, batch, ticket):
    if not ticket.attached and await take_budget.finish(batch, "cancelled", only_queued=True):
        get_generation_queue().drop(ticket)
        await update_project_fields(proj.id, status=proj.status, error="重拍未启动，已释放预扣")
        await append_project_event(proj.id, "status", {"status": proj.status})


async def _run_takes(proj, batch, ticket, body, approval_revision):
    status = "interrupted"
    message = ""
    _waiters[batch.id] = asyncio.current_task()
    try:
        async with get_generation_queue().run(ticket):
            _waiters.pop(batch.id, None)
            await take_budget.checkpoint(batch, status="running")
            plan, review, key = await _take_plan(proj, batch.clip_index, batch.quote["action"], body, batch.id)
            if plan["quote_id"] != batch.quote["quote_id"] or not take_budget.enabled():
                raise take_budget.Changed()
            orch = _build_orchestrator(proj.id)
            status = await take_budget.shoot(orch, proj.conversation_id, batch, review, key,
                                             _take_note(body), body.hints)
            count = len(batch.outcome.get("versions", []))
            message = f"镜头 {batch.clip_index + 1} 重拍成功 {count}/{plan['candidates']} 版"
            if approval_revision and await take_budget.finish(batch, status):
                await auto_approval.process(orch, proj, batch, "video", approval_revision,
                                            body.extra_max_cny, _take_note(body))
    except asyncio.CancelledError:
        if (await take_budget.find(proj.id, id=batch.id)).status != "cancelled":
            raise
    except (HTTPException, take_budget.Changed):
        status, message = "expired", "确认后输入或报价变动，请重新报价"
    except Exception:
        log.exception("budgeted retake failed batch=%s", batch.id)
        status, message = "failed", "本批重拍失败，请核对明细"
    finally:
        _waiters.pop(batch.id, None)
        if batch.status in ("done", "partial", "failed") or await take_budget.finish(batch, status):
            await update_project_fields(proj.id, status=proj.status, error=message if status in ("expired","failed") else "")
            await append_project_event(proj.id, "status", {"status": proj.status, "message": message or "任务中断，已对账"})


async def _buy_takes(proj, index, action, body, bg):
    request_id = body.request_id or uuid.uuid4().hex
    fingerprint = frame_review.digest([index, action, body.model_dump(exclude={"request_id"})])
    previous = await take_budget.find(proj.id, request_id=request_id)
    if previous:
        if previous.request_hash != fingerprint:
            raise HTTPException(409, "请求号已用于另一批重拍")
        return {"project_id": proj.id, "replayed": True, **take_budget.public(previous)}
    ticket = _queue_ticket(proj.id, proj.title or proj.theme)
    batch = None
    try:
        if proj.status not in ("reviewing", "completed"):
            raise HTTPException(400, "当前项目不可重拍")
        plan, _, _ = await _take_plan(proj, index, action, body)
        if body.quote_id is not None and body.quote_id != plan["quote_id"]:
            raise HTTPException(409, "数量、费用或输入已变化，请重新报价")
        if (body.candidates > 1 or body.quote_id or body.retries_per_take) and (
                body.max_cost_cny is None or not body.quote_id or not body.request_id):
            raise HTTPException(409, "请重新确认本批报价和上限")
        # Legacy single-take actions are capped at one base call with no retries.
        maximum = plan["total_cny"] if body.max_cost_cny is None else body.max_cost_cny
        approval_revision = await approval_policy.capture("video")
        if body.extra_max_cny:
            if body.retries_per_take or not body.quote_id or body.extra_max_cny != plan["total_cny"]:
                raise HTTPException(409, "请重新确认低分补拍上限")
            plan["extra_max_cny"] = body.extra_max_cny
        batch = await take_budget.reserve(proj, plan, request_id, fingerprint, maximum)
        text = f"@镜头{index + 1} {_take_note(body)}"
        if body.candidates > 1:
            text += f"（出 {body.candidates} 版）"
        await append_project_event(proj.id, "user", {
            "text": text, "hints": body.hints,
            "clip_index": index, "action": action, "batch_id": batch.id,
        })
        await update_project_fields(proj.id, status="generating", error="")
        bg.add_task(_run_takes, proj, batch, ticket, body, approval_revision)
        # A disconnected client may lose the response before the task attaches.
        from services.generation.gate import RESERVATION_TTL_SEC
        asyncio.get_running_loop().call_later(
            RESERVATION_TTL_SEC, lambda: None if ticket.attached else
            asyncio.create_task(_release_unstarted(proj, batch, ticket)))
    except BaseException as exc:
        get_generation_queue().drop(ticket)
        if batch:
            await take_budget.finish(batch, "failed")
        if isinstance(exc, usage.QuotaExceeded):
            raise HTTPException(402, str(exc)) from exc
        if isinstance(exc, (IntegrityError, take_budget.Changed)):
            raise HTTPException(409, "批次冲突，请刷新后重试") from exc
        raise
    return dict(project_id=proj.id, index=index, action=action, batch_id=batch.id,
                request_id=request_id, status="generating", quote=batch.quote)


class ReshootClipRequest(TakeConfirmation):
    # may be empty only with rechain (re-shoot from the previous clip's new last frame)
    note: str = Field("", max_length=500)
    rechain: bool = False
    hints: list[str] = Field(default_factory=list)
    candidates: int = Field(1, ge=1, le=4)


def _run_in_background(
    project_id: str, proj: WebProject, stage: str, restore_status: str, work: Callable[[], Awaitable[Any]],
    *, ticket: Ticket | None = None,
) -> Callable[[], Awaitable[None]]:
    ticket = ticket or _queue_ticket(project_id, proj.title or proj.theme)

    async def _bg() -> None:
        async with get_generation_queue().run(ticket):
            try:
                await work()
                await update_project_fields(project_id, status=restore_status, error="")
                await append_project_event(project_id, "status", {"status": restore_status})
            except Exception as exc:
                log.error("[web_api] %s failed project=%s: %s", stage, project_id, exc, exc_info=True)
                # the shot that was being changed is untouched: go back to where the project was
                await update_project_fields(project_id, status=restore_status, error=str(exc)[:500])
                await append_project_event(
                    project_id, "status", {"status": restore_status, "message": f"处理失败：{str(exc)[:200]}"}
                )

    return _bg


@router.post(
    "/projects/{project_id}/clips/{index}/reshoot",
    status_code=202,
    dependencies=[Depends(require_web_auth)],
)
async def reshoot_project_clip(
    project_id: str, index: int, body: ReshootClipRequest, bg: BackgroundTasks
) -> dict[str, Any]:
    """Re-shoot a shot that was already locked, without going back in the review.

    The locked take stays in use until another one is picked; after the final video,
    picking another take marks the final video stale (see ``/recompose``).
    """
    proj = await _load_project_or_404(project_id)
    if take_budget.enabled():
        return await _buy_takes(proj, index, "reshoot", body, bg)
    if body.quote_id:
        raise HTTPException(409, "报价已失效")
    _ensure_idle(project_id)
    if proj.status not in ("reviewing", "completed"):
        raise HTTPException(status_code=400, detail="只有审核中或已出成片的项目可以单独重拍镜头")
    payload = (await _get_state_store().get(proj.conversation_id)).payload
    review = payload.get("pending_visual_clip_review") or payload.get("completed_review")
    clips = (review or {}).get("enriched_clips") or []
    if not 0 <= index < len(clips):
        raise HTTPException(status_code=404, detail=f"没有第 {index + 1} 段")
    clip = clips[index]
    if clip.get("status") not in ("locked", "done") or (
        payload.get("pending_visual_clip_review") and index >= int(review.get("current_index", 0))
    ):
        raise HTTPException(status_code=400, detail="只能重拍已经通过的镜头；正在审核的镜头请直接重新生成")
    if not body.note.strip() and not body.rechain:
        raise HTTPException(status_code=422, detail="重拍时请写清楚要怎么改")
    if body.rechain and (index == 0 or clip.get("first_frame_source") != "chain"):
        raise HTTPException(status_code=400, detail=f"第 {index + 1} 段不是接上一段结尾拍的")
    unit = gen_cost.estimate_plan_cost([clip], (review or {}).get("video_provider")).total
    await _reserve_or_402(
        "clip_reshoot", project_id, round(unit * body.candidates, 2), title=proj.title or proj.theme
    )
    restore = proj.status
    await update_project_fields(project_id, status="generating", error="")
    what = body.note.strip() or "接上一段新的结尾画面"
    text = (f"@镜头{index + 1} 按新结尾重拍" if body.rechain else f"@镜头{index + 1} 重拍：{what}") + (
        f"（出 {body.candidates} 版）" if body.candidates > 1 else ""
    )
    await append_project_event(project_id, "user", {"text": text, "clip_index": index, "action": "reshoot"})
    orch = _build_orchestrator(project_id)
    bg.add_task(
        _run_in_background(
            project_id,
            proj,
            "reshoot",
            restore,
            lambda: orch.reshoot_clip(
                proj.conversation_id,
                index,
                body.note,
                hints=body.hints,
                candidates=body.candidates,
                rechain=body.rechain,
            ),
        )
    )
    return {"project_id": project_id, "index": index, "status": "generating"}


async def _part_plan(
    proj: WebProject, index: int, version: int | None, start: float | None, length: int | None,
) -> dict[str, Any]:
    payload = (await _get_state_store().get(proj.conversation_id)).payload
    key = "pending_visual_clip_review" if payload.get("pending_visual_clip_review") else "completed_review"
    review = payload.get(key)
    if not review:
        raise HTTPException(status_code=400, detail="只有审核中或已出成片的项目可以单独重拍镜头")
    try:
        clip = GenerationOrchestrator._check_changeable(key, review, index)
        return await asyncio.to_thread(
            segments.plan, clip, _project_provider(proj, payload, review), version, start, length)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/projects/{project_id}/clips/{index}/part-plan", dependencies=[Depends(require_web_auth)])
async def quote_part(
    project_id: str, index: int, version: int | None = Query(None, ge=1),
    start: float | None = Query(None, ge=0, allow_inf_nan=False), length: int | None = Query(None, ge=1, le=60),
) -> dict[str, Any]:
    """Which part of a take can be shot again, by which model and for how much. Free."""
    proj = await _load_project_or_404(project_id)
    quote_ = await _part_plan(proj, index, version, start, length)
    return {k: v for k, v in quote_.items() if k not in ("frames", "tier")}


class ReshootPartRequest(BaseModel):
    plan_id: str
    version: int = Field(..., ge=1)
    start_sec: float = Field(..., ge=0, allow_inf_nan=False)
    length_sec: int = Field(..., ge=1, le=60)
    note: str = Field(..., max_length=500)


async def _execute_part(orch: GenerationOrchestrator, cid: str, index: int, plan: dict, change: str, charge: str) -> None:
    async def spent() -> float:
        payload = (await orch.state_store.get(cid)).payload
        review = payload.get("pending_visual_clip_review") or payload.get("completed_review") or {}
        return float(review.get("spent_cny") or 0)

    before = await spent()
    try:
        await orch.reshoot_part(cid, index, plan, change)
    finally:
        # A part that was shot but could not be put back has still been paid for.
        paid = round(await spent() - before, 4)
        if paid > 0:
            await usage.settle("clip_part", charge, paid)
        else:
            await usage.release("clip_part", charge)


@router.post("/projects/{project_id}/clips/{index}/reshoot-part", status_code=202, dependencies=[Depends(require_web_auth)])
async def reshoot_part(project_id: str, index: int, body: ReshootPartRequest, bg: BackgroundTasks) -> dict[str, Any]:
    """Shoot a few seconds of a shot again; the rest of the take stays exactly as it is."""
    proj = await _load_project_or_404(project_id)
    change = " ".join(body.note.split())
    if not change:
        raise HTTPException(status_code=422, detail="重拍时请写清楚要怎么改")
    if proj.status not in ("reviewing", "completed"):
        raise HTTPException(status_code=400, detail="只有审核中或已出成片的项目可以单独重拍镜头")
    ticket = _queue_ticket(project_id, proj.title or proj.theme)
    charge, reserved = f"{project_id}:{uuid.uuid4().hex}", False
    try:
        plan = await _part_plan(proj, index, body.version, body.start_sec, body.length_sec)
        if plan["plan_id"] != body.plan_id:
            raise HTTPException(status_code=409, detail="片段或价格有变化，请重新确认")
        await _reserve_or_402("clip_part", charge, plan["cost_cny"], title=proj.title or proj.theme)
        reserved = True
        orch = _build_orchestrator(project_id)
        await append_project_event(project_id, "user", {
            "text": f"@镜头{index + 1} {segments.note(plan, change)}", "clip_index": index, "action": "reshoot"})
        await update_project_fields(project_id, status="generating", error="")
        bg.add_task(_run_in_background(
            project_id, proj, "reshoot_part", proj.status,
            lambda: _execute_part(orch, proj.conversation_id, index, plan, change, charge), ticket=ticket))
    except BaseException:
        get_generation_queue().drop(ticket)
        if reserved:
            await usage.release("clip_part", charge)
        raise
    return {"project_id": project_id, "index": index, "status": "generating"}


def _validate_frame_pick(project_id, index, review, clip):
    try:
        frame_review.validate_pick(project_id, index, review, clip, clip.get("frame_pick"))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


class PresentationRequest(BaseModel):
    stage: Literal["frame", "video"]
    presentation_id: str = Field(..., min_length=1, max_length=64)
    order: list[int] = Field(..., min_length=1, max_length=500)


@router.post("/projects/{project_id}/clips/{index}/presentations", dependencies=[Depends(require_web_auth)])
async def record_presentation(project_id: str, index: int, body: PresentationRequest):
    proj = await _load_project_or_404(project_id)
    payload = (await _get_state_store().get(proj.conversation_id)).payload
    review = (payload.get("pending_visual_clip_review") or payload.get("prepared_storyboard")
              or payload.get("completed_review") or {})
    if not 0 <= index < len(review.get("enriched_clips", [])):
        raise HTTPException(404, "镜头不存在")
    try:
        await selections.present(project_id, index, review, body.stage, body.presentation_id, body.order)
    except selections.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"presentation_id": body.presentation_id}


class FrameOptionsRequest(BaseModel):
    extra_max_cny: float = Field(0, ge=0, allow_inf_nan=False)
    blind: bool | None = None
    request_id: str | None = Field(None, min_length=1, max_length=80)
    estimated_cost_cny: float | None = None
    n: int = Field(4, ge=1, le=4)
    note: str = Field("", max_length=300)


class SelectionRequest(BaseModel):
    presentation_id: str | None = Field(None, min_length=1, max_length=64)
    request_id: str | None = Field(None, min_length=1, max_length=64)


class FramePickRequest(SelectionRequest):
    candidate_id: str | None = Field(None, max_length=32)
    n: int = Field(..., ge=0)  # 0 = back to automatic


def _frame_review_or_400(payload: dict[str, Any], index: int, *, picking: bool = False) -> dict[str, Any]:
    review = payload.get("prepared_storyboard") or payload.get("pending_visual_clip_review")
    if picking:
        # passed shots can be given another opening image for their next retake
        review = review or payload.get("completed_review")
    if not review:
        raise HTTPException(status_code=400, detail="只有分镜就绪或审核中的项目可以挑首帧")
    clips = review.get("enriched_clips") or []
    if not 0 <= index < len(clips):
        raise HTTPException(status_code=404, detail=f"没有第 {index + 1} 段")
    if not picking and payload.get("pending_visual_clip_review") and index < int(review.get("current_index", 0)):
        raise HTTPException(status_code=400, detail=f"第 {index + 1} 段已经通过了，要换画面请用重拍")
    return review


@router.post(
    "/projects/{project_id}/clips/{index}/frames",
    status_code=202,
    dependencies=[Depends(require_web_auth)],
)
async def make_frame_options(
    project_id: str, index: int, body: FrameOptionsRequest, bg: BackgroundTasks
) -> dict[str, Any]:
    """Make 1–4 opening images for a shot so one can be picked before the video is paid for."""
    proj = await _load_project_or_404(project_id)
    enabled = _get_settings().frame_review_enabled
    note = body.note.strip()
    request_id = body.request_id or uuid.uuid4().hex
    request_hash = frame_review.digest([index, body.n, note] + ([] if body.blind is None else [body.blind]))
    if body.extra_max_cny:
        if not body.request_id or not enabled:
            raise HTTPException(409, "请重新确认本次出图与补拍上限")
        request_hash = frame_review.digest([request_hash, body.extra_max_cny])
    if enabled and body.request_id:
        previous = await frame_batches.find(project_id, request_id=request_id)
        if previous:
            if previous.request_hash != request_hash:
                raise HTTPException(409, "请求号已用于其他首帧请求")
            return {"project_id": project_id, **frame_batches.public(previous), "replayed": True}

    ticket = _queue_ticket(project_id, proj.title or proj.theme)
    batch_id = uuid.uuid4().hex
    batch = None
    reserved = False
    try:
        payload = (await _get_state_store().get(proj.conversation_id)).payload
        review = _frame_review_or_400(payload, index)
        clip = review["enriched_clips"][index]
        if enabled and frame_review.outdated(review, clip, subjects.latest_versions(subjects.selected(review, clip))):
            raise HTTPException(409, "商品参考已变化，请先同步项目商品")
        blind = bool(clip.get("frame_blind"))
        if body.blind is not None and selections.enabled():
            if clip.get("frame_options") and blind != body.blind:
                raise HTTPException(409, "已展示过候选，不能事后更改盲选模式")
            blind = body.blind
        unit = GenerationOrchestrator.frame_options_cost(1)
        cost = round((unit + frame_review.unit_quote(clip, review)) * body.n, 2)
        if body.estimated_cost_cny is not None and body.estimated_cost_cny != cost:
            raise HTTPException(409, "首帧报价已变化，请刷新后重新确认")
        try:
            gen_cost.check_budget(cost, spent=float(review.get("spent_cny") or 0))
        except gen_cost.BudgetExceeded as exc:
            raise HTTPException(402, str(exc)) from exc
        approval_revision = await approval_policy.capture("frame") if enabled else None
        if body.extra_max_cny and body.extra_max_cny != cost:
            raise HTTPException(409, "请重新确认低分补拍上限")
        await _reserve_or_402("frame_options", batch_id, cost, title=proj.title or proj.theme)
        reserved = True
        if enabled:
            try:
                batch = await frame_batches.create(batch_id, project_id, index, request_id, request_hash,
                                                   review, body.n, note, unit, blind)
                if body.extra_max_cny:
                    await frame_batches.transition(batch, batch.status, extra_max_cny=body.extra_max_cny)
            except IntegrityError as exc:
                raise HTTPException(409, "批次已存在，请刷新后查看") from exc
        orch = _build_orchestrator(project_id)
        await append_project_event(project_id, "user", {
            "text": f"@镜头{index + 1} 出 {body.n} 张首帧" + (f"：{note}" if note else ""),
            "clip_index": index, "action": "frames", "batch_id": batch_id,
        })
        await update_project_fields(project_id, status="generating", error="")
    except BaseException:
        get_generation_queue().drop(ticket)
        if reserved:
            await usage.release("frame_options", batch_id)
        if batch:
            await frame_batches.transition(batch, "failed")
        raise

    async def generate():
        charged = 0.0
        try:
            result = await orch.generate_frame_options(proj.conversation_id, index, body.n, note, batch=batch)
            if not batch:
                charged = unit * (len(result["frame_options"]) - len(clip.get("frame_options", [])))
        except Exception:
            if batch and batch.status in ("generating", "scoring"):
                await frame_batches.transition(batch, "failed")
            raise
        finally:
            if batch:
                charged = batch.details.get("image_estimate_cny", 0) + batch.details.get("review_estimate_cny", 0)
            if charged:
                await usage.settle("frame_options", batch_id, round(charged, 2))
            else:
                await usage.release("frame_options", batch_id)
        if batch and approval_revision:
            await auto_approval.process(orch, proj, batch, "frame", approval_revision, body.extra_max_cny, note)

    bg.add_task(_run_in_background(project_id, proj, "frames", proj.status, generate, ticket=ticket))
    return {"project_id": project_id, "index": index, "status": "generating", "estimated_cost_cny": cost,
            "batch_id": batch_id if batch else None, "request_id": request_id}


@router.get("/projects/{project_id}/frame-batches/{batch_id}", dependencies=[Depends(require_web_auth)])
async def get_frame_batch(project_id: str, batch_id: str):
    await _load_project_or_404(project_id)
    batch = await frame_batches.find(project_id, id=batch_id)
    if not batch:
        raise HTTPException(404, "批次不存在")
    results = await frame_batches.results(batch)
    if batch.details.get("blind"):
        results = [{k: v for k, v in row.items() if k != "evaluation"} for row in results]
    return {**frame_batches.public(batch), "candidates": results}


@router.post(
    "/projects/{project_id}/clips/{index}/frames/pick",
    dependencies=[Depends(require_web_auth)],
)
async def pick_frame_option(project_id: str, index: int, body: FramePickRequest) -> dict[str, Any]:
    """Use one of the shot's opening images (no API cost); n=0 goes back to automatic."""
    proj = await _load_project_or_404(project_id)
    async with get_generation_queue().run(_queue_ticket(project_id, uses_slot=False)):
        try:
            if await selections.replay(project_id, index, "frame", body.request_id, body.presentation_id, body.n):
                return {"project_id": project_id, "index": index, "frame_pick": body.n, "replayed": True}
        except selections.Conflict as exc:
            raise HTTPException(409, str(exc)) from exc
        payload = (await _get_state_store().get(proj.conversation_id)).payload
        review = _frame_review_or_400(payload, index, picking=True)
        options = review["enriched_clips"][index].get("frame_options") or []
        if body.candidate_id and not any(
            o.get("candidate_id") == body.candidate_id and o["n"] == body.n for o in options
        ):
            raise HTTPException(404, "候选不存在")
        try:
            await _build_orchestrator(project_id).pick_frame(
                proj.conversation_id, index, body.n, project_id=project_id,
                presentation=body.presentation_id, request=body.request_id)
            await approval_policy.control(project_id, index, "frame", "override", body.n)
        except selections.Conflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409 if "过期" in str(exc) else 400, str(exc)) from exc
    return {"project_id": project_id, "index": index, "frame_pick": body.n}


@router.post(
    "/projects/{project_id}/recompose",
    status_code=202,
    dependencies=[Depends(require_web_auth)],
)
async def recompose_project_final(project_id: str, bg: BackgroundTasks) -> dict[str, Any]:
    """Make the final video again from every shot's current take (after shots were changed)."""
    proj = await _load_project_or_404(project_id)
    ticket = _queue_ticket(project_id, proj.title or proj.theme)
    charge = f"{project_id}:{uuid.uuid4().hex}"
    reserved = False
    try:
        review, provider = await _completed_review(proj)
        cost = _recompose_cost(review, provider)
        await _reserve_or_402("recompose", charge, cost, title=proj.title or proj.theme)
        reserved = True
        orch = _build_orchestrator(project_id)

        async def compose() -> None:
            try:
                if not await orch.recompose_final(proj.conversation_id):
                    raise RuntimeError("未能生成成片")
            except BaseException:
                await usage.release("recompose", charge)
                raise
            await usage.settle("recompose", charge, cost)

        await append_project_event(project_id, "user", {"text": "重新合成成片", "action": "recompose"})
        await update_project_fields(project_id, status="postprod", error="")
        bg.add_task(_run_in_background(project_id, proj, "recompose", "completed", compose, ticket=ticket))
    except BaseException:
        get_generation_queue().drop(ticket)
        if reserved:
            await usage.release("recompose", charge)
        raise
    return {"project_id": project_id, "status": "postprod"}


@router.post(
    "/projects/{project_id}/clips/{index}/versions/{version}/select",
    dependencies=[Depends(require_web_auth)],
)
async def select_clip_version(project_id: str, index: int, version: int,
                              body: SelectionRequest | None = None) -> dict[str, Any]:
    """Switch a clip to another of its takes (free). Also for locked clips and after the final
    video — the final video is then marked stale until ``/recompose``."""
    proj = await _load_project_or_404(project_id)
    async with get_generation_queue().run(_queue_ticket(project_id, uses_slot=False)):
        orch = _build_orchestrator(project_id)
        try:
            choice = body or SelectionRequest()
            if not await selections.replay(project_id, index, "video", choice.request_id, choice.presentation_id, version):
                await orch.select_clip_version(proj.conversation_id, index, version,
                                               presentation=choice.presentation_id, request=choice.request_id)
                await approval_policy.control(project_id, index, "video", "override", version)
        except selections.Conflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        refreshed = await _load_project_or_404(project_id)
        return await _build_project_detail(refreshed)


# ── Post-publish metrics import ───────────────────────────────────────────────

_MAX_METRICS_UPLOAD = 20 * 1024 * 1024


@router.post("/metrics/import", dependencies=[Depends(require_web_auth)])
async def import_metrics(
    request: Request,
    filename: str = Query(..., description="原文件名，用来判断 .xlsx / .csv，也用来猜平台"),
    platform: str | None = Query(None, description="douyin / shipinhao / xiaohongshu / kuaishou / bilibili / other"),
    dry_run: bool = Query(False, description="只预览匹配结果，不写库"),
) -> dict[str, Any]:
    """Import a creator-dashboard export. The request body is the raw file (no multipart)."""
    from services.feedback.export_parser import ExportFormatError
    from services.feedback.metrics_import import format_report, import_metrics_export

    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="请求体为空：请直接上传文件内容")
    if len(data) > _MAX_METRICS_UPLOAD:
        raise HTTPException(status_code=413, detail="文件超过 20MB")
    try:
        report = await import_metrics_export(
            data,
            filename,
            platform=platform,
            dry_run=dry_run,
            session_factory=db_connection.get_session_factory(),
        )
    except ExportFormatError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {**report.to_dict(), "summary": format_report(report)}


@router.post("/projects/{project_id}/clips/{index}/approval/{stage}", dependencies=[Depends(require_web_auth)])
async def set_manual_review(project_id: str, index: int, stage: approval_policy.Stage, veto: bool):
    proj = await _load_project_or_404(project_id)
    payload = (await _get_state_store().get(proj.conversation_id)).payload
    review = (payload.get("pending_visual_clip_review") or payload.get("prepared_storyboard")
              or payload.get("completed_review") or {})
    if not 0 <= index < len(review.get("enriched_clips", [])):
        raise HTTPException(404, "镜头不存在")
    await approval_policy.control(project_id, index, stage, "veto" if veto else "allow")
    return {"veto": veto}
