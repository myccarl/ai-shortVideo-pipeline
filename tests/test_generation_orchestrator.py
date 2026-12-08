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
