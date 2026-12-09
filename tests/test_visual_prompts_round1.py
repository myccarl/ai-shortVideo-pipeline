"""Round 1 tests for multi-clip lobster_visual input and partial fallback warnings."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import layers.L2_creative.chains as chains_mod
import layers.L2_creative.hook_engine as hook_mod
import layers.L2_creative.prompt_director.anchors as anchors_mod
import layers.L2_creative.rhythm_engine as rhythm_mod
from config.settings import get_settings
from layers.L2_creative.hook_engine import HookResult, HookVariant
from layers.L2_creative.prompt_director.anchors import StoryAnchors
from layers.L2_creative.rhythm_engine import RhythmPlan
from services.generation.notifier import RecordingNotifier
from services.generation.orchestrator import GenerationOrchestrator
from services.generation.persistence import GenerationPersistence
from services.generation.state import ConversationStateStore


def _three_clip_plan() -> dict:
    return {
        "angle": "三段不同场景效率观察",
        "operator": "三段不同场景效率观察",
        "total_duration_sec": 15,
        "quality": "standard",
        "clips": [
            {
                "clip_no": 1,
                "duration_sec": 5,
                "scene_id": "cafe",
                "scene_summary": "清晨咖啡馆木桌上的热拿铁与笔记本",
                "narration_segment": "早上第一杯咖啡，决定了一天的专注力。",
            },
            {
                "clip_no": 2,
                "duration_sec": 5,
                "scene_id": "subway",
                "scene_summary": "早高峰地铁站疾驰列车与通勤人潮",
                "narration_segment": "通勤路上刷手机，精力不知不觉被掏空。",
            },
            {
                "clip_no": 3,
                "duration_sec": 5,
                "scene_id": "studio",
                "scene_summary": "深夜工作室暖黄台灯与整洁书桌",
                "narration_segment": "真正的高效，是把注意力留在最重要的三件事上。",
            },
        ],
    }


@pytest.mark.asyncio
async def test_three_clip_plan_passes_all_clips_and_produces_three_distinct_prompts(monkeypatch, tmp_path: Path):
    settings = get_settings()
    orig_out = settings.output_dir
    settings.output_dir = tmp_path

    captured: dict = {}

    async def _mock_visual(selected: str, style, character=None, plan_clips=None) -> str:
        captured["selected"] = selected
        captured["plan_clips"] = plan_clips
        return json.dumps(
            {
                "shots": [
                    {
                        "shot_no": 1,
                        "image_prompt": "morning coffee shop wooden table steaming latte sunlight",
                        "kling_prompt": "slow push in on steaming coffee cup",
                    },
                    {
                        "shot_no": 2,
                        "image_prompt": "busy subway station rush hour train motion blur commuters",
                        "kling_prompt": "dynamic tracking shot of passing subway train",
                    },
                    {
                        "shot_no": 3,
                        "image_prompt": "late night cozy studio desk warm desk lamp notebook",
                        "kling_prompt": "gentle pull out across tidy late night desk",
                    },
                ],
                "captions": ["专注力", "通勤耗能", "高效原则"],
                "tags": ["效率"],
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(chains_mod, "lobster_visual", _mock_visual)
    monkeypatch.setattr(
        hook_mod,
        "generate_hook_variants",
        lambda *a, **k: _async_val(HookResult(variants=[HookVariant("d", "数据", "hook", "r")], recommended="d")),
    )
    monkeypatch.setattr(
        rhythm_mod,
        "annotate_rhythm",
        lambda *a, **k: _async_val(RhythmPlan(total_duration_sec=15.0, attention_points=[], density_score=1.0)),
    )
    monkeypatch.setattr(anchors_mod, "extract_anchors_from_first_clip", lambda *a, **k: _async_val(StoryAnchors()))

    try:
        store = ConversationStateStore(session_factory=_DummyBrokenFactory())
        cid = "conv_3clips_1"
        await store.save(
            cid,
            evaluation={"plans": [_three_clip_plan()]},
            scripts="mock scripts",
            style_name="hot_news_commentary",
            current_theme="效率观察",
        )
        orch = GenerationOrchestrator(
            notifier=RecordingNotifier(),
            state_store=store,
            persistence=GenerationPersistence(session_factory=_DummyBrokenFactory()),
        )
        review = await orch.prepare_storyboard(cid, choice=1)
        assert review is not None
        # Verify ALL 3 scenes were passed into lobster_visual (not just clip 1!)
        assert "咖啡馆" in captured["selected"]
        assert "地铁站" in captured["selected"]
        assert "深夜工作室" in captured["selected"]
        assert len(captured["plan_clips"]) == 3

        clips = review["enriched_clips"]
        assert len(clips) == 3
        img_prompts = [c["image_prompt"] for c in clips]
        kling_prompts = [c["kling_prompt"] for c in clips]
        assert len(set(img_prompts)) == 3
        assert len(set(kling_prompts)) == 3
        assert "coffee shop" in img_prompts[0]
        assert "subway" in img_prompts[1]
        assert "studio desk" in img_prompts[2]
        assert review["quality_report"]["warning_count"] == 0
    finally:
        settings.output_dir = orig_out


@pytest.mark.asyncio
async def test_partial_missing_shot_falls_back_only_missing_clip_and_warns(monkeypatch, tmp_path: Path):
    settings = get_settings()
    orig_out = settings.output_dir
    settings.output_dir = tmp_path

    async def _partial_visual(selected: str, style, character=None, plan_clips=None) -> str:
        # Deliberately omit shot_no 2!
        return json.dumps(
            {
                "shots": [
                    {
                        "shot_no": 1,
                        "image_prompt": "morning cafe steaming latte wooden table",
                        "kling_prompt": "push in on latte",
                    },
                    {
                        "shot_no": 3,
                        "image_prompt": "late night cozy studio desk warm lamp",
                        "kling_prompt": "pull out from studio desk",
                    },
                ],
                "captions": ["一", "三"],
                "tags": [],
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(chains_mod, "lobster_visual", _partial_visual)
    monkeypatch.setattr(
        hook_mod,
        "generate_hook_variants",
        lambda *a, **k: _async_val(HookResult(variants=[HookVariant("d", "数据", "hook", "r")], recommended="d")),
    )
    monkeypatch.setattr(
        rhythm_mod,
        "annotate_rhythm",
        lambda *a, **k: _async_val(RhythmPlan(total_duration_sec=15.0, attention_points=[], density_score=1.0)),
    )
    monkeypatch.setattr(anchors_mod, "extract_anchors_from_first_clip", lambda *a, **k: _async_val(StoryAnchors()))

    try:
        store = ConversationStateStore(session_factory=_DummyBrokenFactory())
        cid = "conv_3clips_partial"
        await store.save(
            cid,
            evaluation={"plans": [_three_clip_plan()]},
            scripts="mock scripts",
            style_name="hot_news_commentary",
            current_theme="效率观察",
        )
        orch = GenerationOrchestrator(
            notifier=RecordingNotifier(),
            state_store=store,
            persistence=GenerationPersistence(session_factory=_DummyBrokenFactory()),
        )
        review = await orch.prepare_storyboard(cid, choice=1)
        assert review is not None
        clips = review["enriched_clips"]
        # Shots 1 & 3 retain LLM prompts; shot 2 falls back to shot 2's own subway scene (NOT shot 1!)
        assert "morning cafe" in clips[0]["image_prompt"]
        assert "地铁站" in clips[1]["image_prompt"]
        assert "morning cafe" not in clips[1]["image_prompt"]
        assert "studio desk" in clips[2]["image_prompt"]

        codes = [w["code"] for w in review["quality_report"]["warnings"]]
        assert "VISUAL_PROMPT_COUNT_MISMATCH" in codes
        assert "VISUAL_PROMPT_PARTIAL_FALLBACK" in codes
    finally:
        settings.output_dir = orig_out


async def _async_val(val):
    return val


class _DummyBrokenFactory:
    """Forces in-memory fallback without touching real PG."""

    def __call__(self):
        raise RuntimeError("no db in unit test")
