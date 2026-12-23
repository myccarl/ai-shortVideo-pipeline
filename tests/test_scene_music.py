"""Stage 6b tests for authorized local BGM verification, real FFmpeg mixing, and PCM diff."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from services.generation import experiments as exp_mod, scene_music


def _make_tone_wav(path: Path, seconds: float = 4.0, freq: int = 440) -> Path:
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}",
            "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le",
            str(path),
        ],
        check=True,
        timeout=30,
    )
    return path


def _authorized_intent(**overrides) -> dict:
    catalog = exp_mod.load_bgm_catalog()
    entry = next(t for t in catalog if t["filename"] == "chill_warm_pad.mp3")
    base = {
        "track_id": entry["track_id"],
        "filename": entry["filename"],
        "sha256": entry["sha256"],
        "license": entry["license"],
        "authorized": True,
        "duration_sec": entry["duration_sec"],
        "in_sec": 0.0,
        "out_sec": 4.0,
        "volume_ratio": 0.35,
        "fade_in_sec": 0.3,
        "fade_out_sec": 0.3,
    }
    base.update(overrides)
    return base


def test_verify_bgm_live_accepts_authorized_track_and_mixes_real_audio(tmp_path: Path):
    intent = _authorized_intent()
    bgm_path, norm = scene_music.verify_bgm_live(intent, 4.0)
    assert bgm_path.is_file()
    assert norm["mix_version"] == scene_music.MIX_VERSION
    assert norm["fingerprint"] == scene_music.bgm_fingerprint(norm)

    speech_wav = _make_tone_wav(tmp_path / "speech.wav", seconds=4.0, freq=520)
    speech_sha_before = hashlib.sha256(speech_wav.read_bytes()).hexdigest()

    mixed_wav = scene_music.mix_audio_with_bgm(tmp_path, speech_wav, bgm_path, norm, 4.0)
    assert mixed_wav.is_file() and mixed_wav.stat().st_size > 0
    # Pure dry speech.wav MUST never be overwritten!
    assert hashlib.sha256(speech_wav.read_bytes()).hexdigest() == speech_sha_before

    diff = scene_music.pcm_diff_metrics(speech_wav, mixed_wav)
    assert diff["identical"] is False
    assert diff["rms_diff"] > 50.0
    assert diff["max_abs_diff"] > 200
    scene_music._ffmpeg_full_decode_check(mixed_wav)


@pytest.mark.parametrize(
    "bad_intent,expected",
    [
        ({"filename": "../secret.mp3"}, "禁止路径"),
        ({"filename": "/etc/passwd"}, "禁止路径"),
        ({"filename": "nonexistent_track.mp3"}, "不存在"),
        ({"sha256": "0" * 64}, "已变化"),
        ({"in_sec": 99.0}, "越界"),
        ({"out_sec": 99.0}, "越界"),
        ({"volume_ratio": 0.0}, "范围"),
        ({"volume_ratio": 1.5}, "范围"),
        ({"fade_in_sec": 3.0, "fade_out_sec": 3.0, "out_sec": 4.0}, "淡入/淡出"),
    ],
)
def test_verify_bgm_live_rejects_invalid_inputs(bad_intent: dict, expected: str):
    intent = _authorized_intent(**bad_intent)
    with pytest.raises(ValueError, match=expected):
        scene_music.verify_bgm_live(intent, 4.0)


def test_verify_bgm_live_rejects_revoked_license_and_mix_version_changes_fingerprint():
    intent = _authorized_intent()
    catalog = exp_mod.load_bgm_catalog()
    revoked_catalog = [{**t, "authorized": False, "license": "restricted"} for t in catalog]
    with pytest.raises(ValueError, match="未获使用授权"):
        scene_music.verify_bgm_live(intent, 4.0, catalog=revoked_catalog)

    fp_a = scene_music.bgm_fingerprint(intent)
    fp_b = scene_music.bgm_fingerprint({**intent, "volume_ratio": 0.8})
    assert fp_a != fp_b


def test_mix_audio_refuses_overwriting_dry_speech_wav(tmp_path: Path):
    intent = _authorized_intent()
    bgm_path, norm = scene_music.verify_bgm_live(intent, 4.0)
    speech_wav = _make_tone_wav(tmp_path / "speech.wav", seconds=4.0)
    with pytest.raises(ValueError, match="不能覆盖干声"):
        scene_music.mix_audio_with_bgm(tmp_path, speech_wav, bgm_path, norm, 4.0, out_wav=speech_wav)
