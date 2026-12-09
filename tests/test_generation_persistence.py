"""Tests for Storyboard / Clip / GenerationSession non-blocking persistence."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from db.models import Clip, ClipReviewEvent, GenerationSession, Storyboard
from services.generation.notifier import RecordingNotifier
from services.generation.orchestrator import GenerationOrchestrator
from services.generation.persistence import GenerationPersistence
from services.generation.state import ConversationStateStore
from tests.test_generation_golden import golden_harness  # noqa: F401


@pytest.mark.asyncio
async def test_persistence_writes_storyboard_clips_and_events_through_happy_path(golden_harness):
    sf = golden_harness["session_factory"]
    notifier = RecordingNotifier()
    store = ConversationStateStore(session_factory=sf)
    persistence = GenerationPersistence(session_factory=sf)
    orch = GenerationOrchestrator(notifier=notifier, state_store=store, persistence=persistence)

    conv = "conv_persist_happy"
    await orch.start_script(conv, "vertical", "AI视频新趋势")
    review = await orch.confirm_plan(conv, choice=1)
    sb_id = review["storyboard_id"]
    assert sb_id is not None

    # After clip 1 generated
    async with sf() as db_sess:
        sb = await db_sess.get(Storyboard, sb_id)
        assert sb is not None
        assert sb.status == "in_progress"
        assert sb.style_name == "hot_news_commentary"

        clips = (
            await db_sess.execute(select(Clip).where(Clip.storyboard_id == sb_id).order_by(Clip.seq))
        ).scalars().all()
        assert len(clips) == 2
        assert clips[0].status == "waiting_review"
        assert clips[0].video_url.endswith("clip_01.mp4")
        assert clips[0].regen_count == 0
        assert clips[1].status == "pending"

    # Continue clip 1 -> extracts tail frame and generates clip 2
    assert await orch.review_clip(conv, "continue") is True
    async with sf() as db_sess:
        clips = (
            await db_sess.execute(select(Clip).where(Clip.storyboard_id == sb_id).order_by(Clip.seq))
        ).scalars().all()
        assert clips[0].status == "locked"
        assert clips[0].tail_frame_url.endswith("tail_01.png")
        assert clips[1].status == "waiting_review"
        assert clips[1].first_frame_url.endswith("tail_01.png")
        assert clips[1].video_url.endswith("clip_02.mp4")

    # Continue clip 2 -> finalize
    assert await orch.review_clip(conv, "continue") is True
    async with sf() as db_sess:
        sb = await db_sess.get(Storyboard, sb_id)
        assert sb.status == "completed"
        clips = (
            await db_sess.execute(select(Clip).where(Clip.storyboard_id == sb_id).order_by(Clip.seq))
        ).scalars().all()
        assert [c.status for c in clips] == ["locked", "locked"]

        gs = (
            await db_sess.execute(
                select(GenerationSession).where(GenerationSession.chat_id == conv)
            )
        ).scalar_one()
        assert gs.locked_storyboard_id == sb_id
        assert gs.status == "completed"

        events = (
            await db_sess.execute(
                select(ClipReviewEvent)
                .where(ClipReviewEvent.session_id == gs.id)
                .order_by(ClipReviewEvent.id)
            )
        ).scalars().all()
        decisions = [(e.stage, e.decision) for e in events]
        assert ("session", "created") in decisions
        assert ("storyboard", "locked") in decisions
        assert ("clip", "continue") in decisions
        assert ("final", "completed") in decisions


@pytest.mark.asyncio
async def test_persistence_tracks_clip_regeneration_count_and_cancel(golden_harness):
    sf = golden_harness["session_factory"]
    notifier = RecordingNotifier()
    store = ConversationStateStore(session_factory=sf)
    persistence = GenerationPersistence(session_factory=sf)
    orch = GenerationOrchestrator(notifier=notifier, state_store=store, persistence=persistence)

    conv = "conv_persist_regen_cancel"
    await orch.start_script(conv, "vertical", "AI视频新趋势")
    review = await orch.confirm_plan(conv, choice=1)
    sb_id = review["storyboard_id"]

    assert await orch.review_clip(conv, "regenerate", "更近景", hints=["closer_shot"]) is True
    async with sf() as db_sess:
        clip1 = (
            await db_sess.execute(select(Clip).where(Clip.storyboard_id == sb_id, Clip.seq == 1))
        ).scalar_one()
        assert clip1.regen_count == 1
        assert clip1.version == 2
        assert clip1.dirty_reason == "更近景"
        assert "user revision: 更近景" in clip1.prompt
        assert clip1.status == "waiting_review"

    assert await orch.review_clip(conv, "cancel", "换题材") is True
    async with sf() as db_sess:
        sb = await db_sess.get(Storyboard, sb_id)
        clip1 = (
            await db_sess.execute(select(Clip).where(Clip.storyboard_id == sb_id, Clip.seq == 1))
        ).scalar_one()
        assert sb.status == "cancelled"
        assert clip1.status == "cancelled"


@pytest.mark.asyncio
async def test_persistence_db_failure_never_blocks_generation(golden_harness):
    """If DB writes raise errors, generation must still complete cleanly."""

    class _BrokenSessionFactory:
        def __call__(self):
            raise RuntimeError("Simulated PostgreSQL outage")

    notifier = RecordingNotifier()
    store = ConversationStateStore(session_factory=golden_harness["session_factory"])
    broken_persistence = GenerationPersistence(session_factory=_BrokenSessionFactory())
    orch = GenerationOrchestrator(
        notifier=notifier,
        state_store=store,
        persistence=broken_persistence,
    )

    conv = "conv_persist_outage"
    await orch.start_script(conv, "vertical", "AI视频新趋势")
    review = await orch.confirm_plan(conv, choice=1)
    assert review is not None
    assert review["storyboard_id"] is None

    assert await orch.review_clip(conv, "continue") is True
    assert await orch.review_clip(conv, "continue") is True

    file_titles = [m.title for m in notifier.messages if m.kind == "file"]
    assert "clip_01_preview.mp4" in file_titles
    assert "clip_02_preview.mp4" in file_titles
    assert "方案1.mp4" in file_titles
    assert any(e.stage == "completed" for e in notifier.progress_events)
