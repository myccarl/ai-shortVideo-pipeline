"""Clips are sized to the measured narration (plus transition overlap), not a character count."""
from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest

from layers.L4_audio import visual_planner

FLEX = tuple(range(3, 21))


def _clips(*texts):
    return [{"clip_no": i, "narration_segment": t} for i, t in enumerate(texts, 1)]


def test_measured_lengths_win_over_the_estimate():
    plans = visual_planner.plan_clip_durations(_clips("短", "短"), allowed_durations=FLEX, measured_audio_sec=[6.2, 9.0])
    assert [p.target_video_sec for p in plans] == [7, 10]


def test_transition_overlap_is_added_to_every_clip_but_the_last():
    plans = visual_planner.plan_clip_durations(
        _clips("a", "b"), allowed_durations=FLEX, measured_audio_sec=[6.0, 6.0], overlap_sec=0.8
    )
    assert [p.target_video_sec for p in plans] == [8, 7]  # 6+0.8+0.4 -> 8 ; 6+0.4 -> 7


def test_the_92_character_case_is_no_longer_planned_at_half_length():
    text = "字" * 92  # took 19.06 s to speak
    old = visual_planner.plan_clip_durations(_clips(text), allowed_durations=FLEX)
    from layers.L4_audio.narration_timing import MEASURED_CHARS_PER_SEC

    new = visual_planner.plan_clip_durations(_clips(text), allowed_durations=FLEX, chars_per_sec=MEASURED_CHARS_PER_SEC)
    assert old[0].target_video_sec <= 13 and new[0].target_video_sec >= 19


@pytest.fixture
def timing(monkeypatch):
    import layers.L4_audio.narration_timing as mod

    return importlib.reload(mod)  # conftest stubs the measurer; test the real one


@pytest.mark.asyncio
async def test_measure_returns_seconds_per_line(timing, monkeypatch):
    import layers.L4_audio.voiceover as vo

    async def fake_synth(text, output_path, voice="", with_timestamps=True, **kw):
        assert with_timestamps is False and voice == "narrator_male"
        return SimpleNamespace(duration_ms=len(text) * 200)

    monkeypatch.setattr(vo, "synthesize", fake_synth)
    assert await timing.measure_clip_narrations(["一二三", "", "一二三四五"], "narrator_male") == [0.6, 0.0, 1.0]


@pytest.mark.asyncio
async def test_measure_failure_means_fall_back(timing, monkeypatch):
    import layers.L4_audio.voiceover as vo

    async def broken(**kw):
        raise RuntimeError("Unknown voice preset")

    monkeypatch.setattr(vo, "synthesize", broken)
    assert await timing.measure_clip_narrations(["一二三"], "cast_x") is None
