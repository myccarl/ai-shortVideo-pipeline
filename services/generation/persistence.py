"""Non-blocking database persistence for Storyboard, Clip, GenerationSession, and ClipReviewEvent.

Every method catches exceptions (including DB timeouts), logs a warning, and returns
a safe fallback so database outages or latency spikes never block video generation.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, TypeVar

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import db.connection as db_connection
import layers.L2_creative.generation_session as gs_mod
from db.models import Clip, Plan, Storyboard
from layers.L2_creative.prompt_director.anchors import StoryAnchors

log = logging.getLogger(__name__)

DEFAULT_PERSISTENCE_DB_TIMEOUT_SEC = 3.0
_T = TypeVar("_T")


class GenerationPersistence:
    """Guarded DB persistence helper used by GenerationOrchestrator."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        db_timeout_sec: float = DEFAULT_PERSISTENCE_DB_TIMEOUT_SEC,
    ) -> None:
        self._explicit_factory = session_factory
        self._db_timeout_sec = float(db_timeout_sec)

    def _factory(self) -> async_sessionmaker[AsyncSession]:
        return self._explicit_factory or db_connection.get_session_factory()

    async def _run_bounded(
        self,
        coro: Awaitable[_T],
        *,
        op_name: str,
        default: _T,
    ) -> _T:
        try:
            return await asyncio.wait_for(coro, timeout=self._db_timeout_sec)
        except Exception as exc:
            log.warning("[persistence] %s failed/timed out (non-blocking): %s", op_name, exc)
            return default

    # ── GenerationSession & ClipReviewEvent ──────────────────────────────────

    async def create_generation_session(
        self,
        conversation_id: str,
        *,
        skill_id: str | None = None,
        theme: str = "",
    ) -> str | None:
        return await self._run_bounded(
            gs_mod.create_session(
                chat_id=conversation_id,
                skill_id=skill_id,
                theme=theme,
                session_factory=self._explicit_factory,
            ),
            op_name="create_generation_session",
            default=None,
        )

    async def lock_character(self, session_id: str | None, character_key: str) -> None:
        if not session_id or not character_key:
            return
        await self._run_bounded(
            gs_mod.lock_character(
                session_id,
                character_key,
                session_factory=self._explicit_factory,
            ),
            op_name="lock_character",
            default=None,
        )

    async def lock_storyboard(
        self,
        session_id: str | None,
        storyboard_id: str,
        *,
        plan_id: str | None = None,
    ) -> None:
        if not session_id:
            return
        await self._run_bounded(
            gs_mod.lock_storyboard(
                session_id,
                storyboard_id=storyboard_id[:16],
                plan_id=plan_id[:8] if isinstance(plan_id, str) and plan_id else None,
                session_factory=self._explicit_factory,
            ),
            op_name="lock_storyboard",
            default=None,
        )

    async def update_generation_session(self, session_id: str | None, **fields: Any) -> None:
        if not session_id:
            return
        await self._run_bounded(
            gs_mod.update_session(
                session_id,
                session_factory=self._explicit_factory,
                **fields,
            ),
            op_name="update_generation_session",
            default=None,
        )

    async def emit_review_event(
        self,
        session_id: str | None,
        *,
        stage: str,
        decision: str,
        clip_index: int | None = None,
        comment: str = "",
        hints: list[str] | None = None,
        event_metadata: dict[str, Any] | None = None,
    ) -> None:
        if not session_id:
            return
        await self._run_bounded(
            gs_mod.emit_event(
                session_id,
                stage=stage,
                decision=decision,
                clip_index=clip_index,
                comment=comment,
                hints=hints,
                event_metadata=event_metadata,
                session_factory=self._explicit_factory,
            ),
            op_name="emit_review_event",
            default=None,
        )

    # ── Storyboard & Clip ────────────────────────────────────────────────────

    async def create_storyboard(
        self,
        *,
        conversation_id: str,
        title: str,
        theme: str,
        style_name: str,
        clips: list[dict[str, Any]],
        plan_id: str | None = None,
        generation_session_id: str | None = None,
        anchors: StoryAnchors | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[str | None, dict[int, str]]:
        """Persist a Storyboard and its initial pending Clip rows."""

        async def _op() -> tuple[str | None, dict[int, str]]:
            async with self._factory()() as db_sess:
                valid_plan_id: str | None = None
                if isinstance(plan_id, str) and 0 < len(plan_id) <= 8:
                    existing_plan = await db_sess.get(Plan, plan_id)
                    if existing_plan is not None:
                        valid_plan_id = plan_id

                sb_meta = dict(metadata or {})
                sb_meta.setdefault("conversation_id", conversation_id)
                if generation_session_id:
                    sb_meta["generation_session_id"] = generation_session_id
                if plan_id and valid_plan_id is None:
                    sb_meta["plan_ref"] = plan_id

                anchors_json = (
                    anchors.model_dump(mode="json")
                    if anchors is not None and (anchors.characters or anchors.scenes)
                    else {}
                )

                storyboard = Storyboard(
                    plan_id=valid_plan_id,
                    title=title or theme or "",
                    theme=theme or "",
                    style_name=style_name or "",
                    status="in_progress",
                    storyboard_metadata=sb_meta,
                    anchors=anchors_json,
                )
                db_sess.add(storyboard)
                await db_sess.flush()

                clip_id_map: dict[int, str] = {}
                for idx, clip_spec in enumerate(clips, start=1):
                    seq = int(clip_spec.get("clip_no") or idx)
                    clip_row = Clip(
                        storyboard_id=storyboard.id,
                        seq=seq,
                        prompt=str(clip_spec.get("image_prompt") or ""),
                        kling_prompt=str(clip_spec.get("kling_prompt") or ""),
                        narration_segment=str(clip_spec.get("narration_segment") or ""),
                        duration_sec=int(clip_spec.get("duration_sec") or 5),
                        status=str(clip_spec.get("status") or "pending"),
                        regen_count=int(clip_spec.get("regen_count") or 0),
                        version=1 + int(clip_spec.get("regen_count") or 0),
                    )
                    db_sess.add(clip_row)
                    await db_sess.flush()
                    clip_id_map[seq] = clip_row.id

                await db_sess.commit()
                log.info(
                    "[persistence] created storyboard id=%s clips=%d conv=%s",
                    storyboard.id,
                    len(clip_id_map),
                    conversation_id,
                )
                return storyboard.id, clip_id_map

        return await self._run_bounded(_op(), op_name="create_storyboard", default=(None, {}))

    async def upsert_clip_generated(
        self,
        storyboard_id: str | None,
        *,
        clip_no: int,
        clip_id: str | None = None,
        video_url: str = "",
        first_frame_url: str = "",
        tail_frame_url: str = "",
        status: str = "waiting_review",
        model: str = "",
        cost_cny: float = 0.0,
        duration_ms: int = 0,
        duration_sec: int = 5,
        prompt: str = "",
        kling_prompt: str = "",
        narration_segment: str = "",
        regen_count: int = 0,
        dirty_reason: str = "",
    ) -> str | None:
        """Create or update a Clip row after clip video generation completes."""
        if not storyboard_id:
            return clip_id

        async def _op() -> str | None:
            async with self._factory()() as db_sess:
                clip_row = None
                if clip_id:
                    clip_row = await db_sess.get(Clip, clip_id)
                if clip_row is None:
                    result = await db_sess.execute(
                        select(Clip)
                        .where(Clip.storyboard_id == storyboard_id, Clip.seq == clip_no)
                        .limit(1)
                    )
                    clip_row = result.scalar_one_or_none()
                if clip_row is None:
                    clip_row = Clip(storyboard_id=storyboard_id, seq=clip_no)
                    db_sess.add(clip_row)

                clip_row.video_url = video_url or clip_row.video_url or ""
                if first_frame_url:
                    clip_row.first_frame_url = first_frame_url
                if tail_frame_url:
                    clip_row.tail_frame_url = tail_frame_url
                clip_row.status = status
                if model:
                    clip_row.model = model
                clip_row.cost_cny = float(cost_cny or 0.0)
                clip_row.duration_ms = int(duration_ms or 0)
                clip_row.duration_sec = int(duration_sec or 5)
                if prompt:
                    clip_row.prompt = prompt
                if kling_prompt:
                    clip_row.kling_prompt = kling_prompt
                if narration_segment:
                    clip_row.narration_segment = narration_segment
                clip_row.regen_count = int(regen_count or 0)
                clip_row.version = 1 + int(regen_count or 0)
                clip_row.dirty_reason = dirty_reason or ""
                breakdown = dict(clip_row.cost_breakdown or {})
                breakdown["video"] = round(float(cost_cny or 0.0), 4)
                breakdown["regen_total"] = round(float(cost_cny or 0.0) * int(regen_count or 0), 4)
                clip_row.cost_breakdown = breakdown

                await db_sess.flush()
                persisted_id = clip_row.id
                await db_sess.commit()
                return persisted_id

        return await self._run_bounded(
            _op(),
            op_name=f"upsert_clip_generated(sb={storyboard_id}, clip={clip_no})",
            default=clip_id,
        )

    async def update_clip_state(
        self,
        storyboard_id: str | None,
        *,
        clip_no: int,
        clip_id: str | None = None,
        status: str | None = None,
        regen_count: int | None = None,
        dirty_reason: str | None = None,
        tail_frame_url: str | None = None,
        prompt: str | None = None,
        kling_prompt: str | None = None,
        narration_segment: str | None = None,
        duration_sec: int | None = None,
    ) -> None:
        """Update Clip fields during storyboard edit or human review."""
        if not storyboard_id:
            return

        async def _op() -> None:
            async with self._factory()() as db_sess:
                clip_row = None
                if clip_id:
                    clip_row = await db_sess.get(Clip, clip_id)
                if clip_row is None:
                    result = await db_sess.execute(
                        select(Clip)
                        .where(Clip.storyboard_id == storyboard_id, Clip.seq == clip_no)
                        .limit(1)
                    )
                    clip_row = result.scalar_one_or_none()
                if clip_row is None:
                    return

                if status is not None:
                    clip_row.status = status
                if regen_count is not None:
                    clip_row.regen_count = int(regen_count)
                    clip_row.version = 1 + int(regen_count)
                if dirty_reason is not None:
                    clip_row.dirty_reason = dirty_reason
                if tail_frame_url is not None:
                    clip_row.tail_frame_url = tail_frame_url
                if prompt is not None:
                    clip_row.prompt = prompt
                if kling_prompt is not None:
                    clip_row.kling_prompt = kling_prompt
                if narration_segment is not None:
                    clip_row.narration_segment = narration_segment
                if duration_sec is not None:
                    clip_row.duration_sec = int(duration_sec)

                await db_sess.commit()

        await self._run_bounded(
            _op(),
            op_name=f"update_clip_state(sb={storyboard_id}, clip={clip_no})",
            default=None,
        )

    async def update_storyboard_anchors(
        self,
        storyboard_id_or_plan_id: str | None,
        anchors: StoryAnchors,
    ) -> None:
        if not storyboard_id_or_plan_id or not anchors or (not anchors.characters and not anchors.scenes):
            return

        async def _op() -> None:
            async with self._factory()() as db_sess:
                result = await db_sess.execute(
                    select(Storyboard)
                    .where(
                        or_(
                            Storyboard.id == storyboard_id_or_plan_id,
                            Storyboard.plan_id == storyboard_id_or_plan_id,
                        )
                    )
                    .limit(1)
                )
                storyboard = result.scalar_one_or_none()
                if storyboard is None:
                    log.warning(
                        "[anchors] storyboard not found for id=%s; skip anchors persist",
                        storyboard_id_or_plan_id,
                    )
                    return
                storyboard.anchors = anchors.model_dump(mode="json")
                await db_sess.commit()

        await self._run_bounded(_op(), op_name="update_storyboard_anchors", default=None)

    async def update_storyboard_metadata(
        self,
        storyboard_id: str | None,
        patch: dict[str, Any],
    ) -> None:
        """Merge a dict patch into Storyboard.storyboard_metadata (non-blocking)."""
        if not storyboard_id or not patch:
            return

        async def _op() -> None:
            async with self._factory()() as db_sess:
                sb = await db_sess.get(Storyboard, storyboard_id)
                if sb is None:
                    return
                merged = dict(sb.storyboard_metadata or {})
                merged.update(patch)
                sb.storyboard_metadata = merged
                await db_sess.commit()

        await self._run_bounded(
            _op(), op_name=f"update_storyboard_metadata(sb={storyboard_id})", default=None
        )

    async def update_storyboard_status(
        self,
        storyboard_id: str | None,
        status: str,
    ) -> None:
        if not storyboard_id:
            return

        async def _op() -> None:
            async with self._factory()() as db_sess:
                storyboard = await db_sess.get(Storyboard, storyboard_id)
                if storyboard is None:
                    return
                storyboard.status = status
                await db_sess.commit()

        await self._run_bounded(
            _op(),
            op_name=f"update_storyboard_status(sb={storyboard_id})",
            default=None,
        )
