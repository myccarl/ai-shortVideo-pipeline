"""Round 1 Step 9 verification tests for the upgraded fake pipeline."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from config.settings import get_settings
from layers.L4_audio.mixer import measure_loudness
from services.generation.fakes import (
    _synthesize_speech_like_tts,
    install_fake_pipeline,
    uninstall_fake_pipeline,
)
from services.generation.notifier import RecordingNotifier
from services.generation.orchestrator import GenerationOrchestrator
from services.generation.persistence import GenerationPersistence
from services.generation.state import ConversationStateStore


class _NoopFactory:
    def __call__(self):
        raise RuntimeError("no db in unit test")


class _NoopPersistence(GenerationPersistence):
    async def _run_bounded(self, coro, *, op_name, default=None):
        coro.close()
        return default


def test_fake_tts_produces_real_audio_and_matching_word_timestamps(tmp_path: Path):
    out_mp3 = tmp_path / "vo.mp3"
    text = "很多人以为，自律只是短期风口。但真正的变化，已经发生！"
    dur_ms, word_ts = _synthesize_speech_like_tts(text, str(out_mp3), target_duration_sec=10.0)

    assert out_mp3.is_file() and out_mp3.stat().st_size > 8000
    assert 8500 <= dur_ms <= 10500
    assert len(word_ts) >= 20
    # Monotonic non-overlapping word timestamps
    for prev, cur in zip(word_ts, word_ts[1:]):
        assert prev.start_ms < prev.end_ms <= cur.start_ms


@pytest.mark.asyncio
async def test_fake_pipeline_plan2_runs_real_postprod_transitions_loudnorm_captions_and_strategy(tmp_path: Path):
    settings = get_settings()
    orig_output = settings.output_dir
    settings.output_dir = tmp_path
    # this test checks post-production on fixed 5s clips; newer models size each clip to its narration
    orig_provider = settings.visual_video_provider
    settings.visual_video_provider = "kling"

    install_fake_pipeline(force=True)
    observed_sources: list[str] = []
    import layers.L3_visual.image_to_video as i2v_mod

    orig_fake_gen = i2v_mod.generate_clip

    async def _spy_gen(*args, **kwargs):
        res = await orig_fake_gen(*args, **kwargs)
        observed_sources.append(getattr(res, "first_frame_source", ""))
        return res

    i2v_mod.generate_clip = _spy_gen
    try:
        store = ConversationStateStore(session_factory=_NoopFactory(), db_timeout_sec=0.05)
        orch = GenerationOrchestrator(
            state_store=store,
            notifier=RecordingNotifier(),
            persistence=_NoopPersistence(session_factory=_NoopFactory()),
        )
        # Plan 2 has 3 clips: data_room -> studio_desk -> studio_desk (fresh -> fresh -> chain)
        result = await orch.run_auto_job(
            "fake_round1_e2e",
            "为什么很多人越自律越焦虑",
            style_name="hot_news_commentary",
            choice_idx=2,
            source="test_round1",
            job_id="plan2check",
        )
    finally:
        uninstall_fake_pipeline()
        settings.output_dir = orig_output
        settings.visual_video_provider = orig_provider

    assert observed_sources == ["fresh", "fresh", "chain"]

    video_path = Path(result["video_path"])
    assert video_path.is_file() and video_path.stat().st_size > 10_000

    # 1. ffprobe must report 1 video stream and 1 audio stream
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(video_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    streams = json.loads(probe.stdout).get("streams") or []
    codec_types = [s.get("codec_type") for s in streams]
    assert codec_types.count("video") == 1
    assert codec_types.count("audio") == 1

    # 2. Integrated loudness must be within -14 ± 1 LUFS
    loud = measure_loudness(video_path)
    assert "integrated_lufs" in loud
    assert -15.0 <= loud["integrated_lufs"] <= -13.0, f"unexpected loudness: {loud}"

    # 3. QualityReport must confirm zero degradations, transitions, captions, and loudness metric
    qr = result["quality_report"]
    assert qr is not None
    assert qr["warnings"] == [], f"unexpected warnings: {qr['warnings']}"
    metrics = qr["metrics"]
    assert metrics["total_clips"] == 3
    assert metrics["succeeded_clips"] == 3
    assert metrics["caption_source"] == "tts_timestamps"
    assert metrics["caption_count"] >= 2
    assert "fade" in str(metrics["transition_type"])
    # clip 3 continues from clip 2's last frame: hard cut there, one 0.3s fade between 1 and 2
    assert metrics["hard_cuts_on_chained_shots"] == 1
    assert abs(float(metrics["video_duration_after_transitions_sec"]) - 14.7) <= 0.25
    assert -15.0 <= float(metrics["loudness_lufs"]) <= -13.0
