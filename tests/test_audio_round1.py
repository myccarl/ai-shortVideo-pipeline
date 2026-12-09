"""Tests for Round 1 audio layer: manifest-driven BGM/SFX, ducking, fade, loudnorm (-14 LUFS), and asset CLI."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import layers.L4_audio.bgm as bgm_mod
import layers.L4_audio.sfx as sfx_mod
from layers.L4_audio.mixer import AudioTrack, MixConfig, _build_filter_complex, measure_loudness, mix_simple
from layers.L4_audio.sfx import SFXItem
from scripts.add_audio_asset import add_audio_asset


def test_audio_manifests_and_files_have_valid_licenses():
    for kind, directory in (("bgm", bgm_mod.BGM_LIBRARY_DIR), ("sfx", sfx_mod.SFX_LIBRARY_DIR)):
        manifest_path = directory / "manifest.json"
        assert manifest_path.is_file(), f"missing {manifest_path}"
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        items = data.get("items", [])
        assert len(items) >= 5
        for item in items:
            f = directory / item["filename"]
            assert f.is_file() and f.stat().st_size > 1000
            assert item["license"] in ("generated", "CC0", "CC-BY-4.0", "MIT")
            assert str(item["source_url"]).strip()
            assert len(item["tags"]) >= 1
            assert float(item["duration_sec"]) > 0
            if kind == "bgm":
                assert int(item["bpm"]) > 0


def test_bgm_manifest_matching_and_fallback(monkeypatch, tmp_path: Path):
    # Exact match from real library
    path, is_fb = bgm_mod._pick_bgm_file_with_status("cyberpunk")
    assert path is not None and path.is_file()
    assert is_fb is False

    # Unknown mood falls back to default_fallback track with is_fallback=True
    fb_path, is_fb2 = bgm_mod._pick_bgm_file_with_status("nonexistent_mood_xyz")
    assert fb_path is not None and fb_path.is_file()
    assert is_fb2 is True

    # Empty library returns (None, False)
    monkeypatch.setattr(bgm_mod, "BGM_LIBRARY_DIR", tmp_path / "empty_bgm")
    empty_path, is_fb3 = bgm_mod._pick_bgm_file_with_status("chill")
    assert empty_path is None and is_fb3 is False


def test_sfx_manifest_lookup_and_add_audio_asset_cli(tmp_path: Path):
    for tag in ("whoosh", "impact", "click", "riser", "chime", "suspense_sting"):
        resolved = sfx_mod._resolve_sfx_file(tag)
        assert resolved is not None and resolved.is_file(), f"SFX missing for {tag}"

    # Test scripts/add_audio_asset.py on isolated library root
    sample_src = sfx_mod.SFX_LIBRARY_DIR / "whoosh.mp3"
    dst = add_audio_asset(
        kind="sfx",
        src_file=sample_src,
        tags=["custom_whoosh"],
        license_name="CC0",
        source_url="https://example.org/cc0-whoosh",
        description="测试导入音效",
        name="custom_whoosh.mp3",
        library_root=tmp_path,
    )
    assert dst.is_file()
    manifest = json.loads((tmp_path / "sfx" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["items"][0]["filename"] == "custom_whoosh.mp3"
    assert manifest["items"][0]["license"] == "CC0"
    assert manifest["items"][0]["duration_sec"] > 0


@pytest.mark.asyncio
async def test_mixer_ducking_fade_and_loudnorm_minus_14_lufs(tmp_path: Path):
    """Real ffmpeg mix verifies sidechaincompress ducking, BGM fade, SFX mix, and -14 ± 1 LUFS output."""
    video_in = tmp_path / "vid.mp4"
    vo_in = tmp_path / "vo.mp3"
    mixed_out = tmp_path / "mixed.mp4"

    # Synthesize a 6s silent video + 6s intermittent speech-like voiceover (alternating tone/silence)
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=0x1e293b:s=360x640:r=24:d=6",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(video_in),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "aevalsrc=0.45*sin(2*PI*300*t)*gt(sin(2*PI*0.5*t)\\,0):s=44100:d=6",
            "-c:a", "libmp3lame", "-b:a", "128k",
            str(vo_in),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    bgm_file = bgm_mod.BGM_LIBRARY_DIR / "tech_pulse_pad.mp3"
    sfx_file = sfx_mod.SFX_LIBRARY_DIR / "whoosh.mp3"

    cfg = MixConfig(
        video_path=video_in,
        output_path=mixed_out,
        voiceover=AudioTrack(file_path=vo_in, volume=1.0),
        bgm=AudioTrack(file_path=bgm_file, volume=0.3, loop=True),
        sfx_tracks=[AudioTrack(file_path=sfx_file, volume=0.6, delay_ms=1500, duration_sec=0.6)],
        total_duration_sec=6.0,
    )
    _, filter_str = _build_filter_complex(cfg)
    assert "sidechaincompress=" in filter_str
    assert "afade=t=in" in filter_str
    assert "afade=t=out" in filter_str
    assert "loudnorm=" in filter_str

    await mix_simple(
        video_path=video_in,
        output_path=mixed_out,
        voiceover_path=vo_in,
        bgm_path=bgm_file,
        bgm_volume=0.3,
        sfx_items=[SFXItem(category="whoosh", name="whoosh", timestamp_sec=1.5, duration_sec=0.6, file_path=sfx_file)],
    )
    assert mixed_out.is_file() and mixed_out.stat().st_size > 5000

    loud = measure_loudness(mixed_out)
    assert "integrated_lufs" in loud, f"ebur128 failed to measure: {loud}"
    assert -15.0 <= loud["integrated_lufs"] <= -13.0, f"expected -14 ± 1 LUFS, got {loud}"
