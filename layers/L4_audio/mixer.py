"""FFmpeg 多轨混音模块

将视频原始音轨、配音、音效、BGM 混合为最终音频并合成到视频。
支持：
- 人声触发 BGM 闪避（sidechaincompress ducking）
- BGM 首尾淡入淡出（afade）
- 两遍 EBU R128 响度标准化（loudnorm，目标 -14 LUFS / -1.5 dBTP）
- 实测响度探针（ebur128）
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config.settings import get_settings
from layers.L4_audio.sfx import SFXItem

logger = logging.getLogger(__name__)


@dataclass
class AudioTrack:
    """单条音频轨道"""
    file_path: Path
    volume: float = 1.0
    delay_ms: int = 0
    duration_sec: float | None = None
    loop: bool = False
    label: str = ""


@dataclass
class MixConfig:
    """混音配置"""
    video_path: Path
    output_path: Path
    voiceover: AudioTrack | None = None
    bgm: AudioTrack | None = None
    sfx_tracks: list[AudioTrack] = field(default_factory=list)
    keep_original_audio: bool = False
    # Round 2：保留视频模型原生环境声时的音量（会和 BGM 一样被人声压低）
    original_volume: float = 1.0
    total_duration_sec: float | None = None
    ducking_enabled: bool | None = None
    ducking_threshold: float | None = None
    ducking_ratio: float | None = None
    ducking_attack_ms: float | None = None
    ducking_release_ms: float | None = None
    bgm_fade_in_sec: float | None = None
    bgm_fade_out_sec: float | None = None
    loudnorm_enabled: bool | None = None
    target_lufs: float | None = None
    target_tp_db: float | None = None
    target_lra: float | None = None


def _get_duration(file_path: Path) -> float:
    """用 ffprobe 获取媒体文件时长（秒）"""
    result = subprocess.run(
        [
            "ffprobe", "-v", "quiet",
            "-show_entries", "format=duration",
            "-of", "csv=p=0",
            str(file_path),
        ],
        capture_output=True, text=True,
    )
    try:
        return float(result.stdout.strip())
    except ValueError:
        logger.warning("Cannot get duration for %s", file_path)
        return 0.0


def _resolve_mix_params(config: MixConfig) -> dict[str, Any]:
    s = get_settings()
    return {
        "ducking_enabled": s.bgm_ducking_enabled if config.ducking_enabled is None else config.ducking_enabled,
        "ducking_threshold": s.bgm_ducking_threshold if config.ducking_threshold is None else config.ducking_threshold,
        "ducking_ratio": s.bgm_ducking_ratio if config.ducking_ratio is None else config.ducking_ratio,
        "ducking_attack_ms": s.bgm_ducking_attack_ms if config.ducking_attack_ms is None else config.ducking_attack_ms,
        "ducking_release_ms": s.bgm_ducking_release_ms if config.ducking_release_ms is None else config.ducking_release_ms,
        "bgm_fade_in_sec": s.bgm_fade_in_sec if config.bgm_fade_in_sec is None else config.bgm_fade_in_sec,
        "bgm_fade_out_sec": s.bgm_fade_out_sec if config.bgm_fade_out_sec is None else config.bgm_fade_out_sec,
        "loudnorm_enabled": s.audio_loudnorm_enabled if config.loudnorm_enabled is None else config.loudnorm_enabled,
        "target_lufs": s.audio_target_lufs if config.target_lufs is None else config.target_lufs,
        "target_tp_db": s.audio_target_tp_db if config.target_tp_db is None else config.target_tp_db,
        "target_lra": s.audio_target_lra if config.target_lra is None else config.target_lra,
    }


def _build_filter_complex(
    config: MixConfig,
    *,
    loudnorm_filter: str | None = None,
) -> tuple[list[str], str]:
    """构建 ffmpeg filter_complex 和输入参数。"""
    params = _resolve_mix_params(config)
    input_args: list[str] = ["-i", str(config.video_path)]
    input_idx = 1
    filter_parts: list[str] = []
    mix_inputs: list[str] = []

    video_duration = config.total_duration_sec
    if not video_duration:
        video_duration = _get_duration(config.video_path)
    if video_duration <= 0:
        video_duration = 10.0

    has_vo = bool(config.voiceover and config.voiceover.file_path.exists())
    has_bgm = bool(config.bgm and config.bgm.file_path and config.bgm.file_path.exists())
    use_ducking = bool(has_vo and has_bgm and params["ducking_enabled"])
    duck_orig = bool(config.keep_original_audio and has_vo and params["ducking_enabled"])

    vo_sidechain_label = ""
    orig_sidechain_label = ""
    if has_vo and config.voiceover:
        input_args.extend(["-i", str(config.voiceover.file_path)])
        vol = config.voiceover.volume
        delay = config.voiceover.delay_ms
        chain = ["aformat=sample_rates=44100:channel_layouts=stereo"]
        if delay > 0:
            chain.append(f"adelay={delay}|{delay}")
        chain.append(f"volume={vol}")
        if use_ducking and duck_orig:
            filter_parts.append(f"[{input_idx}:a]{','.join(chain)},asplit=3[vo][vo_sc][vo_sc2]")
            vo_sidechain_label = "[vo_sc]"
            orig_sidechain_label = "[vo_sc2]"
        elif use_ducking:
            filter_parts.append(f"[{input_idx}:a]{','.join(chain)},asplit=2[vo][vo_sc]")
            vo_sidechain_label = "[vo_sc]"
        elif duck_orig:
            filter_parts.append(f"[{input_idx}:a]{','.join(chain)},asplit=2[vo][vo_sc2]")
            orig_sidechain_label = "[vo_sc2]"
        else:
            filter_parts.append(f"[{input_idx}:a]{','.join(chain)}[vo]")
        mix_inputs.append("[vo]")
        input_idx += 1

    if config.keep_original_audio:
        ovol = max(0.0, float(config.original_volume))
        orig_chain = f"[0:a]aformat=sample_rates=44100:channel_layouts=stereo,volume={ovol}"
        if orig_sidechain_label:
            th = max(0.001, min(1.0, float(params["ducking_threshold"])))
            ratio = max(1.0, min(20.0, float(params["ducking_ratio"])))
            att = max(0.01, float(params["ducking_attack_ms"]))
            rel = max(1.0, float(params["ducking_release_ms"]))
            filter_parts.append(f"{orig_chain}[orig_pre]")
            filter_parts.append(
                f"[orig_pre]{orig_sidechain_label}sidechaincompress="
                f"threshold={th}:ratio={ratio}:attack={att}:release={rel}:makeup=1[orig]"
            )
        else:
            filter_parts.append(f"{orig_chain}[orig]")
        mix_inputs.append("[orig]")

    if has_bgm and config.bgm:
        if config.bgm.loop:
            input_args.extend(["-stream_loop", "-1"])
        input_args.extend(["-i", str(config.bgm.file_path)])
        vol = config.bgm.volume
        fade_in = max(0.0, min(float(params["bgm_fade_in_sec"]), video_duration * 0.4))
        fade_out = max(0.0, min(float(params["bgm_fade_out_sec"]), video_duration * 0.4))
        fade_out_st = max(0.0, round(video_duration - fade_out, 3))

        bgm_chain = [
            "aformat=sample_rates=44100:channel_layouts=stereo",
            f"atrim=0:{video_duration:.3f}",
            "asetpts=PTS-STARTPTS",
            f"volume={vol}",
        ]
        if fade_in > 0:
            bgm_chain.append(f"afade=t=in:st=0:d={fade_in:.3f}")
        if fade_out > 0:
            bgm_chain.append(f"afade=t=out:st={fade_out_st:.3f}:d={fade_out:.3f}")

        if use_ducking and vo_sidechain_label:
            filter_parts.append(f"[{input_idx}:a]{','.join(bgm_chain)}[bgm_pre]")
            th = max(0.001, min(1.0, float(params["ducking_threshold"])))
            ratio = max(1.0, min(20.0, float(params["ducking_ratio"])))
            att = max(0.01, float(params["ducking_attack_ms"]))
            rel = max(1.0, float(params["ducking_release_ms"]))
            filter_parts.append(
                f"[bgm_pre]{vo_sidechain_label}sidechaincompress="
                f"threshold={th}:ratio={ratio}:attack={att}:release={rel}:makeup=1[bgm]"
            )
        else:
            filter_parts.append(f"[{input_idx}:a]{','.join(bgm_chain)}[bgm]")
        mix_inputs.append("[bgm]")
        input_idx += 1

    for i, sfx_track in enumerate(config.sfx_tracks):
        if not sfx_track.file_path or not sfx_track.file_path.exists():
            continue
        input_args.extend(["-i", str(sfx_track.file_path)])
        vol = sfx_track.volume
        delay = sfx_track.delay_ms
        label = f"sfx{i}"

        parts = ["aformat=sample_rates=44100:channel_layouts=stereo"]
        if sfx_track.duration_sec and sfx_track.duration_sec > 0:
            parts.append(f"atrim=0:{sfx_track.duration_sec:.3f}")
            parts.append("asetpts=PTS-STARTPTS")
        if delay > 0:
            parts.append(f"adelay={delay}|{delay}")
        parts.append(f"volume={vol}")

        filter_parts.append(f"[{input_idx}:a]{','.join(parts)}[{label}]")
        mix_inputs.append(f"[{label}]")
        input_idx += 1

    n_audio_streams = len(mix_inputs)
    if n_audio_streams == 0:
        return input_args, ""

    if n_audio_streams == 1:
        pre_out_label = mix_inputs[0]
        filter_str = ";".join(filter_parts)
    else:
        filter_str = ";".join(filter_parts)
        filter_str += (
            f";{''.join(mix_inputs)}amix=inputs={n_audio_streams}"
            f":duration=longest:dropout_transition=2:normalize=0,"
            f"atrim=0:{video_duration:.3f},asetpts=PTS-STARTPTS[amix_raw]"
        )
        pre_out_label = "[amix_raw]"

    if loudnorm_filter:
        filter_str += f";{pre_out_label}{loudnorm_filter}[aout]"
    elif params["loudnorm_enabled"]:
        ln = (
            f"loudnorm=I={params['target_lufs']}:TP={params['target_tp_db']}"
            f":LRA={params['target_lra']}"
        )
        filter_str += f";{pre_out_label}{ln}[aout]"
    else:
        filter_str += f";{pre_out_label}acopy[aout]"

    return input_args, filter_str


def _parse_loudnorm_stats(stderr_text: str) -> dict[str, Any] | None:
    """Extract JSON block printed by ffmpeg loudnorm print_format=json."""
    matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr_text, re.S)
    if not matches:
        return None
    try:
        data = json.loads(matches[-1])
        # Reject -inf / nan measurements (e.g. silent input)
        for key in ("input_i", "input_tp", "input_lra", "input_thresh"):
            val = float(data.get(key, "nan"))
            if val != val or val == float("-inf") or val == float("inf"):
                return None
        return data
    except Exception:
        return None


def measure_loudness(file_path: Path | str) -> dict[str, float]:
    """用 ffmpeg ebur128 实测成片综合响度（LUFS）与真峰值（dBTP）。"""
    path = Path(file_path)
    if not path.is_file():
        return {}
    proc = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-nostats",
            "-i", str(path),
            "-af", "ebur128=peak=true",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
    )
    stderr = proc.stderr or ""
    out: dict[str, float] = {}
    summary_idx = stderr.rfind("Summary:")
    tail = stderr[summary_idx:] if summary_idx != -1 else stderr
    m_i = re.search(r"^\s*I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", tail, re.M)
    if m_i:
        out["integrated_lufs"] = round(float(m_i.group(1)), 2)
    m_tp = re.search(r"^\s*Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", tail, re.M)
    if m_tp:
        out["true_peak_db"] = round(float(m_tp.group(1)), 2)
    return out


async def mix(config: MixConfig) -> Path:
    """执行多轨混音（含 ducking + fade + 两遍 loudnorm），输出合成后的视频文件。"""
    config.output_path.parent.mkdir(parents=True, exist_ok=True)
    params = _resolve_mix_params(config)

    input_args, base_filter = _build_filter_complex(config, loudnorm_filter=None)
    if not base_filter:
        logger.info("No audio tracks, copying video as-is")
        cmd = ["ffmpeg", "-y", *input_args, "-c", "copy", str(config.output_path)]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg copy failed: {stderr.decode('utf-8', errors='replace')[-500:]}")
        return config.output_path

    filter_str = base_filter
    if params["loudnorm_enabled"]:
        # Two-pass loudnorm: pass 1 analyzes actual integrated loudness so pass 2 lands tightly on -14 LUFS
        pass1_ln = (
            f"loudnorm=I={params['target_lufs']}:TP={params['target_tp_db']}"
            f":LRA={params['target_lra']}:print_format=json"
        )
        p1_inputs, p1_filter = _build_filter_complex(config, loudnorm_filter=pass1_ln)
        p1_cmd = [
            "ffmpeg", "-y",
            *p1_inputs,
            "-filter_complex", p1_filter,
            "-map", "[aout]",
            "-f", "null", "-",
        ]
        p1 = await asyncio.create_subprocess_exec(
            *p1_cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        _, p1_stderr = await p1.communicate()
        if p1.returncode == 0:
            stats = _parse_loudnorm_stats(p1_stderr.decode("utf-8", errors="replace"))
            if stats:
                pass2_ln = (
                    f"loudnorm=I={params['target_lufs']}:TP={params['target_tp_db']}"
                    f":LRA={params['target_lra']}"
                    f":measured_I={stats['input_i']}:measured_TP={stats['input_tp']}"
                    f":measured_LRA={stats['input_lra']}:measured_thresh={stats['input_thresh']}"
                    f":offset={stats.get('target_offset', 0.0)}:linear=true"
                )
                input_args, filter_str = _build_filter_complex(config, loudnorm_filter=pass2_ln)

    cmd = [
        "ffmpeg", "-y",
        *input_args,
        "-filter_complex", filter_str,
        "-map", "0:v",
        "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
        "-shortest",
        str(config.output_path),
    ]

    logger.info("FFmpeg mix cmd: %s", " ".join(cmd))

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()

    if proc.returncode != 0:
        error_msg = stderr.decode("utf-8", errors="replace")[-500:]
        raise RuntimeError(f"FFmpeg mix failed (code {proc.returncode}): {error_msg}")

    logger.info("Mix done: %s", config.output_path)
    return config.output_path


async def mix_simple(
    video_path: Path | str,
    output_path: Path | str,
    voiceover_path: Path | str | None = None,
    bgm_path: Path | str | None = None,
    bgm_volume: float = 0.3,
    sfx_items: list[SFXItem] | None = None,
    keep_original_audio: bool = False,
    original_volume: float = 0.35,
) -> Path:
    """简化接口：一步完成混音（含 ducking + fade + loudnorm）。

    keep_original_audio=True 时保留视频自带音轨（视频模型生成的环境声/音效），
    以 original_volume 混在旁白和 BGM 下面，并同样被人声压低。
    """
    video_path = Path(video_path)
    output_path = Path(output_path)

    vo_track = None
    if voiceover_path:
        vo_track = AudioTrack(file_path=Path(voiceover_path), volume=1.0, label="voiceover")

    bgm_track = None
    if bgm_path:
        bgm_track = AudioTrack(
            file_path=Path(bgm_path), volume=bgm_volume, loop=True, label="bgm",
        )

    sfx_tracks: list[AudioTrack] = []
    if sfx_items:
        for item in sfx_items:
            if item.file_path and item.file_path.exists():
                sfx_tracks.append(AudioTrack(
                    file_path=item.file_path,
                    volume=0.65,
                    delay_ms=int(item.timestamp_sec * 1000),
                    duration_sec=item.duration_sec,
                    label=item.category,
                ))

    config = MixConfig(
        video_path=video_path,
        output_path=output_path,
        voiceover=vo_track,
        bgm=bgm_track,
        sfx_tracks=sfx_tracks,
        keep_original_audio=keep_original_audio,
        original_volume=original_volume,
    )

    return await mix(config)


def get_audio_info(file_path: Path | str) -> dict:
    """获取音频文件基本信息"""
    file_path = Path(file_path)
    result = subprocess.run(
        [
            "ffprobe", "-v", "quiet",
            "-show_entries", "format=duration,bit_rate:stream=codec_name,sample_rate,channels",
            "-of", "json",
            str(file_path),
        ],
        capture_output=True, text=True,
    )
    try:
        return json.loads(result.stdout)
    except Exception:
        return {}
