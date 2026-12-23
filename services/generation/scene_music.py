"""Authorized local BGM verification, deterministic FFmpeg mixing, and PCM diff helpers.

Never substitutes missing tracks, ignores unauthorized licenses, or writes outside trusted dirs.
"""
from __future__ import annotations

import hashlib
import math
import struct
import subprocess
from pathlib import Path
from typing import Any

from config.settings import get_settings
from layers.L3_visual.scene_contract import fingerprint
from services.generation import experiments as exp_mod

MIX_VERSION = "bgm-mix-v1"
AUTHORIZED_LICENSES = frozenset({"generated", "cc0", "cc-by", "royalty_free", "owned"})


def bgm_dir() -> Path:
    return (Path(__file__).resolve().parents[2] / "assets" / "bgm").resolve()


def bgm_fingerprint(bgm_intent: dict[str, Any] | None) -> str:
    if not bgm_intent:
        return fingerprint({"bgm": None, "mix_version": MIX_VERSION})
    return fingerprint(
        {
            "track_id": bgm_intent.get("track_id"),
            "filename": bgm_intent.get("filename"),
            "sha256": bgm_intent.get("sha256"),
            "license": bgm_intent.get("license"),
            "in_sec": round(float(bgm_intent.get("in_sec", 0.0)), 3),
            "out_sec": round(float(bgm_intent.get("out_sec", 0.0)), 3) if bgm_intent.get("out_sec") is not None else None,
            "volume_ratio": round(float(bgm_intent.get("volume_ratio", 0.3)), 3),
            "fade_in_sec": round(float(bgm_intent.get("fade_in_sec", 0.5)), 3),
            "fade_out_sec": round(float(bgm_intent.get("fade_out_sec", 0.5)), 3),
            "mix_version": MIX_VERSION,
        }
    )


def verify_bgm_live(
    bgm_intent: dict[str, Any],
    total_seconds: float,
    *,
    catalog: list[dict[str, Any]] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Re-verify live file bytes, manifest authorization, and mixing parameters against disk."""
    if not isinstance(bgm_intent, dict):
        raise ValueError("BGM 配置格式无效")
    fname = str(bgm_intent.get("filename") or "").strip()
    if not fname or "/" in fname or "\\" in fname or ".." in fname or Path(fname).is_absolute():
        raise ValueError("背景音乐只允许从本地已授权曲库选择，禁止路径")
    root = bgm_dir()
    path = (root / fname).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"背景音乐文件不存在或路径非法：{fname}")

    tracks = catalog if catalog is not None else exp_mod.load_bgm_catalog()
    entry = next((t for t in tracks if t["filename"] == fname), None)
    if not entry:
        raise ValueError(f"背景音乐不在本地曲库清单中：{fname}")
    if not entry.get("authorized") or str(entry.get("license") or "").lower() not in AUTHORIZED_LICENSES:
        raise ValueError(f"背景音乐未获使用授权：{fname}（许可：{entry.get('license')}）")

    live_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    expected_sha = str(bgm_intent.get("sha256") or "")
    if expected_sha and live_sha != expected_sha:
        raise ValueError(f"背景音乐文件内容已变化，请重新预览并确认：{fname}")
    if entry.get("sha256") and live_sha != entry["sha256"]:
        raise ValueError(f"背景音乐与清单摘要不一致：{fname}")

    dur = float(entry.get("duration_sec") or 0.0)
    if dur <= 0:
        raise ValueError(f"背景音乐时长无效：{fname}")

    in_sec = round(float(bgm_intent.get("in_sec", 0.0)), 3)
    raw_out = bgm_intent.get("out_sec")
    out_sec = round(float(raw_out) if raw_out is not None else min(dur, in_sec + total_seconds), 3)
    volume = round(float(bgm_intent.get("volume_ratio", 0.3)), 3)
    fade_in = round(float(bgm_intent.get("fade_in_sec", 0.5)), 3)
    fade_out = round(float(bgm_intent.get("fade_out_sec", 0.5)), 3)
    seg_len = round(out_sec - in_sec, 3)

    if in_sec < 0 or in_sec >= dur:
        raise ValueError(f"背景音乐入点 ({in_sec}s) 越界（曲目时长 {dur}s）")
    if out_sec <= in_sec or out_sec > dur or seg_len <= 0:
        raise ValueError(f"背景音乐出点 ({out_sec}s) 越界（曲目时长 {dur}s）")
    if volume <= 0 or volume > 1.0:
        raise ValueError(f"背景音乐音量 ({volume}) 须在 (0, 1.0] 范围内")
    if fade_in < 0 or fade_out < 0 or round(fade_in + fade_out, 3) > seg_len:
        raise ValueError("背景音乐淡入/淡出参数无效")

    normalized = {
        "track_id": entry["track_id"],
        "filename": entry["filename"],
        "sha256": live_sha,
        "license": entry["license"],
        "source_url": entry.get("source_url", ""),
        "authorized": True,
        "duration_sec": dur,
        "in_sec": in_sec,
        "out_sec": out_sec,
        "volume_ratio": volume,
        "fade_in_sec": fade_in,
        "fade_out_sec": fade_out,
        "mix_version": MIX_VERSION,
    }
    normalized["fingerprint"] = bgm_fingerprint(normalized)
    return path, normalized


def mix_audio_with_bgm(
    folder: Path,
    speech_wav: Path,
    bgm_path: Path,
    bgm_norm: dict[str, Any],
    total_seconds: float,
    out_wav: Path | None = None,
) -> Path:
    """Mix pure dry speech.wav with an authorized BGM track into a separate mixed.wav (never overwrites speech.wav)."""
    target = out_wav or (folder / "mixed.wav")
    if target.resolve() == speech_wav.resolve():
        raise ValueError("混音输出不能覆盖干声文件 speech.wav")
    in_sec = float(bgm_norm["in_sec"])
    out_sec = float(bgm_norm["out_sec"])
    seg_dur = max(0.05, min(out_sec - in_sec, total_seconds))
    fade_in = min(float(bgm_norm["fade_in_sec"]), seg_dur)
    fade_out = min(float(bgm_norm["fade_out_sec"]), max(0.0, seg_dur - fade_in))
    fade_out_st = max(0.0, seg_dur - fade_out)
    volume = float(bgm_norm["volume_ratio"])

    bgm_chain = (
        f"[1:a]aresample=44100,aformat=channel_layouts=stereo,"
        f"atrim=start={in_sec:.3f}:end={in_sec + seg_dur:.3f},asetpts=PTS-STARTPTS,"
        f"volume={volume:.3f}"
    )
    if fade_in > 0:
        bgm_chain += f",afade=t=in:st=0:d={fade_in:.3f}"
    if fade_out > 0:
        bgm_chain += f",afade=t=out:st={fade_out_st:.3f}:d={fade_out:.3f}"
    bgm_chain += f",apad,atrim=duration={total_seconds:.4f},asetpts=PTS-STARTPTS[bgm]"

    speech_chain = (
        f"[0:a]aresample=44100,aformat=channel_layouts=stereo,"
        f"apad,atrim=duration={total_seconds:.4f},asetpts=PTS-STARTPTS[sp]"
    )
    mix_chain = f"{speech_chain};{bgm_chain};[sp][bgm]amix=inputs=2:duration=first:normalize=0[out]"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-v",
            "error",
            "-i",
            str(speech_wav),
            "-i",
            str(bgm_path),
            "-filter_complex",
            mix_chain,
            "-map",
            "[out]",
            "-c:a",
            "pcm_s16le",
            str(target),
        ],
        timeout=120,
        check=True,
    )
    if not target.is_file() or target.stat().st_size == 0:
        raise ValueError("混音输出文件为空")
    return target


def _decode_pcm_mono_16k(media_path: Path) -> bytes:
    return subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(media_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "-",
        ],
        timeout=60,
    )


def pcm_diff_metrics(path_a: Path, path_b: Path) -> dict[str, Any]:
    """Decode two MP4/WAV files to identical 16kHz mono s16le PCM and quantify actual audio difference."""
    raw_a = _decode_pcm_mono_16k(path_a)
    raw_b = _decode_pcm_mono_16k(path_b)
    sha_a = hashlib.sha256(raw_a).hexdigest()
    sha_b = hashlib.sha256(raw_b).hexdigest()
    n_bytes = min(len(raw_a), len(raw_b))
    n_samples = n_bytes // 2
    if n_samples == 0:
        return {"pcm_sha_a": sha_a, "pcm_sha_b": sha_b, "identical": sha_a == sha_b, "rms_diff": 0.0, "max_abs_diff": 0}
    samples_a = struct.unpack(f"<{n_samples}h", raw_a[: n_samples * 2])
    samples_b = struct.unpack(f"<{n_samples}h", raw_b[: n_samples * 2])
    sq_sum = 0
    max_abs = 0
    for sa, sb in zip(samples_a, samples_b):
        d = abs(sa - sb)
        if d > max_abs:
            max_abs = d
        sq_sum += d * d
    rms = math.sqrt(sq_sum / n_samples)
    return {
        "pcm_sha_a": sha_a,
        "pcm_sha_b": sha_b,
        "identical": sha_a == sha_b,
        "samples_compared": n_samples,
        "rms_diff": round(rms, 3),
        "max_abs_diff": max_abs,
    }


def _ffmpeg_full_decode_check(path: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"],
        timeout=120,
        check=True,
    )


def ensure_bgm_enabled_guard() -> None:
    _ = get_settings()
