"""Storyboard read-only API.

W3 D16 used an in-memory store for v2 Storyboard objects. D24 upgrades reads to
prefer PostgreSQL v2 tables, while keeping the in-memory path as a compatibility
fallback until chains_v2 writes directly to PG.

Every route needs the web sign-in (an account, or the shared access token the Java gateway
sends). A storyboard belongs to the workspace of the web project that made it; storyboards
from Feishu / the command line (no web project) and in-memory ones belong to the default
workspace. Someone else's storyboard answers 404, like a missing one.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import or_, select

from api.web_api import _reserve_or_402, require_web_auth
from config.settings import get_settings
from db.connection import get_session_factory
from db.models import Clip as ClipORM
from db.models import ClipReviewEvent as ClipReviewEventORM
from db.models import FrameAsset as FrameAssetORM
from db.models import GenerationSession as GenerationSessionORM
from db.models import Storyboard as StoryboardORM
from db.models import WebAsset as WebAssetORM
from db.models import WebProject as WebProjectORM
from layers.L2_creative.canvas_node_service import (
    ClipNodeData,
    CostSummary,
    build_clip_node_data,
    build_cost_summary,
)
from layers.L2_creative.schemas import Storyboard
from layers.L2_creative.storyboard_engine import generate_storyboard_thumbnails
from services.accounts.context import DEFAULT_WORKSPACE, current_workspace
from services.generation.web_notifier import register_project_asset

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/storyboards", tags=["storyboard"], dependencies=[Depends(require_web_auth)])


async def storyboard_workspace(session, storyboard_id: str) -> str:
    """The workspace a stored storyboard belongs to (its web project's, else the default one)."""
    ws = (
        await session.execute(
            select(WebProjectORM.workspace_id).where(WebProjectORM.storyboard_id == storyboard_id).limit(1)
        )
    ).scalar_one_or_none()
    return ws or DEFAULT_WORKSPACE


async def storyboard_visible(session, storyboard_id: str) -> bool:
    return await storyboard_workspace(session, storyboard_id) == current_workspace()

_STORYBOARD_STORE: dict[str, Storyboard] = {}


def register_storyboard(storyboard: Storyboard) -> None:
    """Register a v2 Storyboard in memory during the compatibility window."""
    _STORYBOARD_STORE[storyboard.plan_id] = storyboard
    log.info("[storyboard_api] in-memory registered plan_id=%s", storyboard.plan_id)


class ClipResponse(BaseModel):
    id: str
    seq: int
    prompt: str
    narration_segment: str
    duration_sec: int
    video_url: str
    status: str
    r_metadata: dict | None = None


class FrameAssetResponse(BaseModel):
    id: str
    clip_id: str | None
    kind: str
    url: str
    width: int
    height: int


class StoryboardDbResponse(BaseModel):
    """Storyboard read from PG, including clips and optional frame assets."""

    id: str
    plan_id: str | None
    title: str
    theme: str
    style_name: str
    status: str
    metadata: dict | None
    clips: list[ClipResponse]
    frames: list[FrameAssetResponse] = []
    source: str = "db"
    # Phase P P10 新增：画布节点完整 7 类数据 + 整 storyboard 成本汇总
    clip_nodes: list[ClipNodeData] = []
    cost_summary: CostSummary | None = None


class ThumbnailItemResponse(BaseModel):
    scene_no: int
    success: bool
    image_url: str = ""
    prompt_used: str = ""
    error: str = ""
    duration_ms: int = 0


class StoryboardPreviewResponse(BaseModel):
    plan_id: str
    title: str
    total_shots: int
    succeeded: int
    failed: int
    storyboard: dict
    thumbnails: list[ThumbnailItemResponse]


class ClipReviewEventResponse(BaseModel):
    id: int
    session_id: str
    stage: str
    decision: str
    clip_index: int | None = None
    comment: str = ""
    hints: list[str] | None = None
    event_metadata: dict | None = None
    created_at: str = ""


def _is_local_file_path(url: str | None) -> bool:
    if not url:
        return False
    s = str(url).strip()
    if not s:
        return False
    return not (s.startswith("http://") or s.startswith("https://") or s.startswith("/api/"))


async def _rewrite_local_media_to_web_assets(
    session,
    storyboard_id: str,
    clip_nodes: list[ClipNodeData],
) -> None:
    """Replace local filesystem paths in clip previews with /api/v1/web/assets/{id} URLs."""
    needs_rewrite = any(
        _is_local_file_path(n.preview.first_frame_url)
        or _is_local_file_path(n.preview.video_url)
        or _is_local_file_path(n.preview.tail_frame_url)
        for n in clip_nodes
    )
    if not needs_rewrite:
        return

    proj_row = (
        await session.execute(
            select(WebProjectORM).where(WebProjectORM.storyboard_id == storyboard_id).limit(1)
        )
    ).scalar_one_or_none()
    if proj_row is None:
        return

    sf = get_session_factory()
    existing_assets = (
        await session.execute(
            select(WebAssetORM).where(WebAssetORM.project_id == proj_row.id)
        )
    ).scalars().all()
    asset_by_title = {a.title: a for a in existing_assets}

    for node in clip_nodes:
        for attr, kind, suffix in (
            ("first_frame_url", "image", "first_frame.png"),
            ("video_url", "video", "preview.mp4"),
            ("tail_frame_url", "image", "tail_frame.png"),
        ):
            raw = getattr(node.preview, attr, "")
            if not _is_local_file_path(raw):
                continue
            title = f"clip_{node.seq:02d}_{suffix}"
            asset = None
            if raw and not raw.startswith("fake://"):
                asset = await register_project_asset(
                    proj_row.id,
                    raw,
                    title=title,
                    kind=kind,
                    session_factory=sf,
                )
            if asset is None:
                asset = asset_by_title.get(title)
            setattr(node.preview, attr, f"/api/v1/web/assets/{asset.id}" if asset else "")


@router.get("/{plan_id}", response_model=StoryboardDbResponse)
async def get_storyboard(
    plan_id: str,
    include_frames: bool = Query(False, description="Return frame_assets as well"),
) -> StoryboardDbResponse:
    """Read a storyboard by plan_id. Prefer PG, fallback to in-memory."""
    async with get_session_factory()() as session:
        result = await session.execute(
            select(StoryboardORM)
            .where(or_(StoryboardORM.plan_id == plan_id, StoryboardORM.id == plan_id))
            .limit(1)
        )
        sb_orm = result.scalar_one_or_none()
        if sb_orm is not None and not await storyboard_visible(session, sb_orm.id):
            raise HTTPException(status_code=404, detail=f"storyboard for plan_id={plan_id} not found")

        if sb_orm:
            clips_result = await session.execute(
                select(ClipORM).where(ClipORM.storyboard_id == sb_orm.id).order_by(ClipORM.seq)
            )
            clips = clips_result.scalars().all()

            frames = []
            if include_frames and clips:
                clip_ids = [c.id for c in clips]
                frames_result = await session.execute(
                    select(FrameAssetORM).where(FrameAssetORM.clip_id.in_(clip_ids))
                )
                frames = frames_result.scalars().all()

            # Phase P P10：构造 clip_nodes（7 类数据组）+ cost_summary
            frame_list = list(frames) if frames else []
            clip_nodes = [build_clip_node_data(c, frame_assets=frame_list) for c in clips]
            cost_summary = build_cost_summary(list(clips))

            # Fallback regen_total_cny from Clip.cost_cny * Clip.regen_count when breakdown omitted it
            recomputed_regen = 0.0
            for node in clip_nodes:
                if node.cost.regen_count > 0 and node.cost.regen_total_cny <= 0 and node.cost.clip_cny > 0:
                    node.cost.regen_total_cny = round(node.cost.clip_cny * node.cost.regen_count, 2)
                recomputed_regen += node.cost.regen_total_cny
            if cost_summary is not None and cost_summary.regen_total_cny <= 0 and recomputed_regen > 0:
                cost_summary.regen_total_cny = round(recomputed_regen, 2)

            await _rewrite_local_media_to_web_assets(session, sb_orm.id, clip_nodes)
            node_video_by_id = {n.clip_id: n.preview.video_url for n in clip_nodes}

            return StoryboardDbResponse(
                id=sb_orm.id,
                plan_id=sb_orm.plan_id,
                title=sb_orm.title,
                theme=sb_orm.theme,
                style_name=sb_orm.style_name,
                status=sb_orm.status,
                metadata=sb_orm.storyboard_metadata,
                clips=[
                    ClipResponse(
                        id=c.id,
                        seq=c.seq,
                        prompt=c.prompt,
                        narration_segment=c.narration_segment,
                        duration_sec=c.duration_sec,
                        video_url=node_video_by_id.get(c.id, c.video_url),
                        status=c.status,
                        r_metadata=c.r_metadata,
                    )
                    for c in clips
                ],
                frames=[
                    FrameAssetResponse(
                        id=f.id,
                        clip_id=f.clip_id,
                        kind=f.kind,
                        url=f.url,
                        width=f.width,
                        height=f.height,
                    )
                    for f in frames
                ],
                clip_nodes=clip_nodes,
                cost_summary=cost_summary,
                source="db",
            )

    in_mem = _STORYBOARD_STORE.get(plan_id) if current_workspace() == DEFAULT_WORKSPACE else None
    if in_mem:
        return StoryboardDbResponse(
            id=f"mem_{plan_id}",
            plan_id=in_mem.plan_id,
            title=in_mem.title,
            theme=in_mem.theme,
            style_name=in_mem.style_name,
            status="in_memory",
            metadata={"source": "in_memory"},
            clips=[
                ClipResponse(
                    id=f"mem_{shot.scene_no}",
                    seq=shot.scene_no,
                    prompt="",
                    narration_segment=shot.narration_segment,
                    duration_sec=int(shot.estimated_duration_sec),
                    video_url="",
                    status="pending",
                    r_metadata=shot.model_dump(),
                )
                for shot in in_mem.shots
            ],
            source="in-memory",
        )

    raise HTTPException(status_code=404, detail=f"storyboard for plan_id={plan_id} not found")


@router.get("/{plan_id}/events", response_model=list[ClipReviewEventResponse])
async def get_storyboard_events(plan_id: str) -> list[ClipReviewEventResponse]:
    """Return real ClipReviewEvent timeline rows associated with a storyboard."""
    async with get_session_factory()() as session:
        sb_orm = (
            await session.execute(
                select(StoryboardORM)
                .where(or_(StoryboardORM.plan_id == plan_id, StoryboardORM.id == plan_id))
                .limit(1)
            )
        ).scalar_one_or_none()
        if sb_orm is None or not await storyboard_visible(session, sb_orm.id):
            return []

        conditions = [GenerationSessionORM.locked_storyboard_id == sb_orm.id]
        if sb_orm.plan_id:
            conditions.append(GenerationSessionORM.plan_id == sb_orm.plan_id)
        meta = sb_orm.storyboard_metadata or {}
        conv_id = meta.get("conversation_id") if isinstance(meta, dict) else None
        if conv_id:
            conditions.append(GenerationSessionORM.chat_id == str(conv_id))

        gs_rows = (
            await session.execute(select(GenerationSessionORM.id).where(or_(*conditions)))
        ).scalars().all()
        if not gs_rows:
            return []

        ev_rows = (
            await session.execute(
                select(ClipReviewEventORM)
                .where(ClipReviewEventORM.session_id.in_(list(gs_rows)))
                .order_by(ClipReviewEventORM.id.asc())
            )
        ).scalars().all()

    return [
        ClipReviewEventResponse(
            id=int(e.id),
            session_id=e.session_id,
            stage=e.stage,
            decision=e.decision,
            clip_index=e.clip_index,
            comment=e.comment or "",
            hints=list(e.hints) if isinstance(e.hints, list) else None,
            event_metadata=e.event_metadata if isinstance(e.event_metadata, dict) else None,
            created_at=e.created_at.isoformat() if e.created_at else "",
        )
        for e in ev_rows
    ]


@router.post("/{plan_id}/preview", response_model=StoryboardPreviewResponse)
async def preview_storyboard(plan_id: str) -> StoryboardPreviewResponse:
    """Generate preview thumbnails for in-memory storyboards.

    DB-backed preview waits for the D28 PG write/read integration.
    """
    sb = _STORYBOARD_STORE.get(plan_id) if current_workspace() == DEFAULT_WORKSPACE else None
    if not sb:
        raise HTTPException(
            status_code=404,
            detail=(
                f"in-memory storyboard {plan_id} not found "
                "(preview currently only supports in-memory storyboards)"
            ),
        )
    # one generated image per shot: counts against the monthly limit
    estimate = round(len(sb.shots) * float(get_settings().image_cost_cny), 2)
    await _reserve_or_402("storyboard_preview", plan_id, estimate, title=sb.title)

    batch = await generate_storyboard_thumbnails(sb)
    items = [
        ThumbnailItemResponse(
            scene_no=r.scene_no,
            success=r.success,
            image_url=(r.image.url if r.image else "") if r.success else "",
            prompt_used=r.prompt_used,
            error=r.error,
            duration_ms=r.duration_ms,
        )
        for r in batch.items
    ]

    return StoryboardPreviewResponse(
        plan_id=sb.plan_id,
        title=sb.title,
        total_shots=batch.total,
        succeeded=batch.succeeded,
        failed=batch.failed,
        storyboard=sb.model_dump(),
        thumbnails=items,
    )
