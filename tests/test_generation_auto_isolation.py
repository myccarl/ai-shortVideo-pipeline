"""Tests for Fix #1: worker/batch auto-job state isolation from interactive chat."""
from __future__ import annotations

import pytest
from sqlalchemy import select

import api.webhooks as webhooks
import layers.L2_creative.chains as chains_mod
from db.models import ConversationState, GenerationSession
from services.generation.state import ConversationStateStore
from tests.test_generation_golden import golden_harness  # noqa: F401


@pytest.mark.asyncio
async def test_batch_worker_jobs_do_not_pollute_user_chat_session(golden_harness, monkeypatch):
    """Simulate: user sets skill/character -> batch worker runs 2 jobs -> user runs 解说 & 确认 1."""
    chat_id = "chat_batch_user"
    sf = golden_harness["session_factory"]
    store = ConversationStateStore(session_factory=sf)
    monkeypatch.setattr(webhooks, "_state_store", store)

    # Track character passed to lobster_visual and themes evaluated
    visual_chars: list[object] = []
    orig_visual = chains_mod.lobster_visual

    async def _spy_visual(selected: str, style, character=None) -> str:
        visual_chars.append(character)
        return await orig_visual(selected, style, character=character)

    monkeypatch.setattr(chains_mod, "lobster_visual", _spy_visual)

    # Return distinct angles per theme so we can prove user confirms their own script
    async def _themed_evaluate(review: str):
        angle = "用户专属角度" if "用户专属话题" in review else "批量热搜角度"
        return {
            "plans": [
                {
                    "script_index": 1,
                    "angle": angle,
                    "total_duration_sec": 10,
                    "quality": "standard",
                    "quality_reason": "解说",
                    "clips": [
                        {
                            "clip_no": 1,
                            "duration_sec": 5,
                            "scene_summary": "场景一",
                            "narration_segment": "第一段旁白测试文本。",
                            "reason": "开场",
                        }
                    ],
                }
            ]
        }

    monkeypatch.setattr(chains_mod, "lobster_evaluate", _themed_evaluate)

    # 1. User configures custom skill & character on their interactive chat
    await store.save(
        chat_id,
        style_name="emotional_story",
        character_key="su_wan",
        skill_id="cinematic_narrative",
    )

    # 2. Worker runs two batch jobs for the same chat_id
    res1 = await webhooks.run_auto_video_job(
        chat_id=chat_id,
        theme="批量热搜1",
        style_name="hot_news_commentary",
        choice_idx=1,
        source="batch",
        job_id="job-batch-001",
    )
    res2 = await webhooks.run_auto_video_job(
        chat_id=chat_id,
        theme="批量热搜2",
        style_name="knowledge_explainer",
        choice_idx=1,
        source="batch",
        job_id="job-batch-002",
    )

    # Messages from both jobs were delivered to the user's real chat_id
    assert any(
        m["kind"] == "text" and m["chat_id"] == chat_id and "批量热搜1" in m["text"]
        for m in golden_harness["outbound"]
    )
    assert any(
        m["kind"] == "text" and m["chat_id"] == chat_id and "批量热搜2" in m["text"]
        for m in golden_harness["outbound"]
    )

    # Each job used its own isolated state key, ran all the way to final video, AND cleaned up its state row
    assert res1["state_conversation_id"] == f"{chat_id}#job:job-batch-001"
    assert res2["state_conversation_id"] == f"{chat_id}#job:job-batch-002"
    assert res1["video_path"]
    assert res2["video_path"]
    async with sf() as db_sess:
        leftover_jobs = (
            await db_sess.execute(
                select(ConversationState).where(ConversationState.conversation_id.like(f"{chat_id}#job:%"))
            )
        ).scalars().all()
        assert leftover_jobs == []

    # Worker jobs did NOT inherit the user's character or skill
    assert visual_chars == [None, None]
    async with sf() as db_sess:
        gs_rows = (
            await db_sess.execute(
                select(GenerationSession).where(GenerationSession.chat_id == chat_id)
            )
        ).scalars().all()
        assert len(gs_rows) == 2
        assert all(gs.skill_id is None for gs in gs_rows)
        assert all(gs.locked_character_id is None for gs in gs_rows)

    # User's interactive chat row is completely unpolluted
    user_state = await store.get(chat_id)
    assert user_state.style_name == "emotional_story"
    assert user_state.character_key == "su_wan"
    assert user_state.skill_id == "cinematic_narrative"
    assert user_state.get("pending_visual_clip_review") is None
    assert user_state.get("evaluation") is None

    # 3. User sends 解说 and 确认 1 -> not hijacked by batch pending review, confirms own script
    golden_harness["outbound"].clear()
    send = golden_harness["send"]
    await send(chat_id, "解说 用户专属话题")
    await send(chat_id, "确认 1")

    texts = [m["text"] for m in golden_harness["outbound"] if m["kind"] == "text"]
    assert any("用户专属话题" in t for t in texts)
    assert any("确认方案1（用户专属角度" in t for t in texts)
    assert not any("请回复：1.继续" in t for t in texts)


@pytest.mark.asyncio
async def test_auto_job_runs_multi_clip_without_human_review_and_cleans_up_on_failure(golden_harness, monkeypatch):
    """Multi-clip auto job finishes all clips to final video; failing auto job still cleans up its #job state row."""
    chat_id = "chat_auto_multi"
    sf = golden_harness["session_factory"]
    store = ConversationStateStore(session_factory=sf)
    monkeypatch.setattr(webhooks, "_state_store", store)

    # Multi-clip (2 clips) auto job completes end-to-end with zero human review
    res = await webhooks.run_auto_video_job(
        chat_id=chat_id,
        theme="两段自动成片验证",
        style_name="hot_news_commentary",
        choice_idx=1,
        source="cron",
        job_id="job-multi-ok",
    )
    assert res["video_path"]
    assert res["last_video_id"]
    assert len(golden_harness["generate_clip_calls"]) == 2
    assert any(
        m["kind"] == "file" and m["title"] == "方案1.mp4"
        for m in golden_harness["outbound"]
    )
    async with sf() as db_sess:
        assert await db_sess.get(ConversationState, f"{chat_id}#job:job-multi-ok") is None

    # Failing auto job STILL cleans up its #job state row in finally
    async def _boom(*args, **kwargs):
        raise RuntimeError("simulated LLM outage")

    monkeypatch.setattr(chains_mod, "lobster_evaluate", _boom)
    with pytest.raises(RuntimeError, match="simulated LLM outage"):
        await webhooks.run_auto_video_job(
            chat_id=chat_id,
            theme="失败清理验证",
            style_name="hot_news_commentary",
            choice_idx=1,
            source="cron",
            job_id="job-multi-fail",
        )
    async with sf() as db_sess:
        assert await db_sess.get(ConversationState, f"{chat_id}#job:job-multi-fail") is None
