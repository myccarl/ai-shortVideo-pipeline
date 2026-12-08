"""Channel-agnostic GenerationOrchestrator unit tests using RecordingNotifier."""
from __future__ import annotations

import pytest

from services.generation.notifier import RecordingNotifier
from services.generation.orchestrator import GenerationOrchestrator
from services.generation.state import ConversationStateStore
from tests.test_generation_golden import golden_harness  # noqa: F401


@pytest.mark.asyncio
async def test_orchestrator_full_flow_without_feishu(golden_harness):
    """Verify GenerationOrchestrator runs end-to-end with RecordingNotifier (Web/headless ready)."""
    notifier = RecordingNotifier()
    store = ConversationStateStore(session_factory=golden_harness["session_factory"])
    orch = GenerationOrchestrator(notifier=notifier, state_store=store)

    project_id = "web_project_001"

    evaluation = await orch.start_script(project_id, "vertical", "AI视频新趋势")
    assert evaluation is not None
    assert len(evaluation["plans"]) == 1

    review_state = await orch.confirm_plan(project_id, choice=1)
    assert review_state is not None
    assert review_state["total_clips"] == 2

    # Approve clip 1 -> clip 2 generated
    assert await orch.review_clip(project_id, "continue") is True
    # Regenerate clip 2 with structured note & hints
    assert await orch.review_clip(project_id, "regenerate", "更近景", hints=["closer_shot"]) is True
    # Approve regenerated clip 2 -> finalize & deliver
    assert await orch.review_clip(project_id, "continue") is True

    # Confirm progress events were emitted for Web SSE consumers
    stages = [e.stage for e in notifier.progress_events]
    assert "script" in stages
    assert "confirm" in stages
    assert "clip" in stages
    assert "postprod" in stages
    assert "completed" in stages

    # Confirm state persisted final output
    final_state = await store.get(project_id)
    assert final_state.get("pending_visual_clip_review") is None
    assert final_state.get("last_video_id")
    assert final_state.get("last_title") == "AI视频爆发背后的真相"


def test_orchestrator_has_no_feishu_references():
    from pathlib import Path

    orch_path = Path(__file__).resolve().parent.parent / "services" / "generation" / "orchestrator.py"
    src = orch_path.read_text(encoding="utf-8")
    assert "feishu" not in src.lower()


@pytest.mark.asyncio
async def test_prepare_storyboard_update_shot_and_start_generation(golden_harness):
    """Step 1: prepare_storyboard -> update_shot (with P2 guard) -> start_generation."""
    from sqlalchemy import select

    import api.webhooks as webhooks
    from db.models import Clip
    from services.generation.gate import get_generation_semaphore
    from services.generation.persistence import GenerationPersistence

    assert webhooks._sem is get_generation_semaphore()

    sf = golden_harness["session_factory"]
    notifier = RecordingNotifier()
    store = ConversationStateStore(session_factory=sf)
    persistence = GenerationPersistence(session_factory=sf)
    orch = GenerationOrchestrator(notifier=notifier, state_store=store, persistence=persistence)

    conv = "web:proj_step1"
    await orch.start_script(conv, "vertical", "AI视频新趋势")

    review = await orch.prepare_storyboard(conv, choice=1)
    assert review is not None
    assert len(golden_harness["generate_clip_calls"]) == 0  # not generated yet

    # P2 narration length guard rejects > 40 chars for 5s shot without truncating
    with pytest.raises(ValueError, match="超过 5s 片段上限 40 字"):
        await orch.update_shot(conv, 0, narration="字" * 45, duration_sec=5)

    # Valid edit updates both state and Clip table
    updated = await orch.update_shot(
        conv,
        0,
        narration="改写后的第一段旁白。",
        visual_prompt="wide sunlit rooftop overlooking modern skyline",
        duration_sec=10,
    )
    assert updated["narration_segment"] == "改写后的第一段旁白。"
    assert updated["duration_sec"] == 10
    assert "rooftop" in updated["image_prompt"]

    async with sf() as db_sess:
        clip1 = (
            await db_sess.execute(
                select(Clip).where(Clip.storyboard_id == review["storyboard_id"], Clip.seq == 1)
            )
        ).scalar_one()
        assert clip1.narration_segment == "改写后的第一段旁白。"
        assert clip1.duration_sec == 10
        assert "rooftop" in clip1.prompt

    # Start generation -> generates clip 1 using the edited prompt & duration
    await orch.start_generation(conv)
    assert len(golden_harness["generate_clip_calls"]) == 1
    assert golden_harness["generate_clip_calls"][0]["duration_sec"] == 10
    assert "rooftop" in golden_harness["generate_clip_calls"][0]["image_prompt"]

    # Already-generated shot 0 can no longer be edited via update_shot
    with pytest.raises(ValueError, match="无法直接修改分镜"):
        await orch.update_shot(conv, 0, narration="不能再改")

    # Ungenerated shot 1 CAN still be edited
    updated2 = await orch.update_shot(conv, 1, narration="第二段更新后的旁白。")
    assert updated2["narration_segment"] == "第二段更新后的旁白。"
