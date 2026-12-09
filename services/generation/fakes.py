"""Local fake pipeline mode (WEB_FAKE_PIPELINE=1) for zero-cost browser & E2E verification.

Replaces external LLM / Kling / TTS / BGM calls with deterministic local fakes and
uses ffmpeg to synthesize real, browser-playable MP4 clips, PNG frames, and JPG covers.
NEVER enable in production; startup logs a prominent WARNING when active.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import core.dreaming_scheduler as dreaming_scheduler
import layers.L2_creative.chains as chains_mod
import layers.L2_creative.character_manager as char_mgr
import layers.L2_creative.hook_engine as hook_mod
import layers.L2_creative.prompt_director.anchors as anchors_mod
import layers.L2_creative.rhythm_engine as rhythm_mod
import layers.L3_visual.image_to_video as i2v_mod
import layers.L4_audio.bgm as bgm_mod
import layers.L4_audio.mixer as mixer_mod
import layers.L4_audio.sfx as sfx_mod
import layers.L4_audio.voiceover as voiceover_mod
import layers.L5_postprod.av_sync as av_sync_mod
import layers.L5_postprod.cover as cover_mod
import layers.L5_postprod.editor as editor_mod
import layers.L5_postprod.rhythm_editor as rhythm_editor_mod
import layers.L7_optimization.critic_engine as critic_mod
import layers.L7_optimization.quality_gate as quality_mod
from layers.L2_creative.hook_engine import HookResult, HookVariant
from layers.L2_creative.prompt_director.anchors import StoryAnchors
from layers.L2_creative.rhythm_engine import AttentionPoint, RhythmPlan
from layers.L3_visual.providers.base import VideoResult
from layers.L4_audio.bgm import BGMMatch
from layers.L4_audio.sfx import SFXPlan
from layers.L5_postprod.av_sync import AvSyncReport
from layers.L5_postprod.rhythm_editor import RhythmEditResult
from layers.L7_optimization.critic_engine import VLCriticScore
from layers.L7_optimization.quality_gate import QualityScore

log = logging.getLogger(__name__)

_INSTALLED = False
_ORIGINALS: list[tuple[Any, str, Any]] = []

_PALETTE = [
    "0x1e293b",  # slate-800
    "0x1e3a5f",  # deep blue
    "0x312e81",  # indigo-900
    "0x134e4a",  # teal-900
]


@dataclass
class _FakeTTSResult:
    audio_path: Path
    duration_ms: int


def is_fake_pipeline_enabled() -> bool:
    return os.environ.get("WEB_FAKE_PIPELINE", "").strip().lower() in ("1", "true", "yes", "on")


def _patch(module: Any, attr: str, replacement: Any) -> None:
    _ORIGINALS.append((module, attr, getattr(module, attr)))
    setattr(module, attr, replacement)


def _ffmpeg_bin() -> str | None:
    return shutil.which("ffmpeg")


def _synthesize_color_video(
    output_path: str,
    *,
    duration_sec: int,
    label: str,
    color_hex: str,
) -> None:
    """Create a real playable 9:16 H.264/AAC MP4 using ffmpeg (solid color + optional text)."""
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        Path(output_path).write_bytes(b"\x00\x00\x00\x18ftypmp42fake-mp4-data" * 32)
        return

    dur = max(1, min(15, int(duration_sec or 5)))
    safe_label = (
        label.replace("\\", "")
        .replace(":", " ")
        .replace("'", "")
        .replace("%", "")
        .strip()[:40]
    )

    # Try drawtext first; fall back to pure color video if drawtext/font is unavailable
    vf_with_text = (
        f"drawtext=text='{safe_label}':fontcolor=white:fontsize=36:"
        "x=(w-text_w)/2:y=(h-text_h)/2"
    )
    base_args = [
        ffmpeg,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color_hex}:s=540x960:r=24:d={dur}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=44100:duration={dur}",
    ]
    encode_args = [
        "-af",
        "volume=0.02",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "64k",
        "-shortest",
        "-movflags",
        "+faststart",
        output_path,
    ]
    res = subprocess.run(
        base_args + ["-vf", vf_with_text] + encode_args,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if res.returncode != 0 or not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
        res2 = subprocess.run(
            base_args + encode_args,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res2.returncode != 0:
            raise RuntimeError(f"fake ffmpeg video synthesis failed: {res2.stderr[-200:]}")


def _synthesize_image(output_path: str, *, color_hex: str, label: str = "COVER") -> None:
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        Path(output_path).write_bytes(b"\xff\xd8\xff\xe0fake-jpg-data")
        return
    safe_label = label.replace(":", " ").replace("'", "").replace("%", "").strip()[:30]
    cmd_text = [
        ffmpeg,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color_hex}:s=540x960:d=0.1",
        "-vf",
        f"drawtext=text='{safe_label}':fontcolor=white:fontsize=42:x=(w-text_w)/2:y=(h-text_h)/2",
        "-frames:v",
        "1",
        output_path,
    ]
    res = subprocess.run(cmd_text, capture_output=True, text=True, timeout=15)
    if res.returncode != 0 or not os.path.isfile(output_path):
        cmd_plain = [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color_hex}:s=540x960:d=0.1",
            "-frames:v",
            "1",
            output_path,
        ]
        subprocess.run(cmd_plain, capture_output=True, text=True, timeout=15, check=True)


def _synthesize_audio(output_path: str, *, duration_sec: int = 10) -> None:
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        Path(output_path).write_bytes(b"ID3fake-mp3-data")
        return
    dur = max(1, min(60, int(duration_sec or 10)))
    cmd = [
        ffmpeg,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"anullsrc=r=44100:cl=stereo:d={dur}",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "64k",
        output_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if res.returncode != 0:
        Path(output_path).write_bytes(b"ID3fake-mp3-data")


def _concat_videos(clip_paths: list[str], output_path: str) -> str:
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    if len(clip_paths) == 1:
        shutil.copyfile(clip_paths[0], output_path)
        return output_path
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        shutil.copyfile(clip_paths[0], output_path)
        return output_path

    list_file = os.path.join(os.path.dirname(output_path), "concat_list.txt")
    with open(list_file, "w", encoding="utf-8") as f:
        for p in clip_paths:
            escaped = os.path.abspath(p).replace("'", "'\\''")
            f.write(f"file '{escaped}'\n")
    cmd = [
        ffmpeg,
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        list_file,
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        output_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0 or not os.path.isfile(output_path):
        shutil.copyfile(clip_paths[0], output_path)
    return output_path


def _extract_theme_from_review(review: str) -> str:
    raw = str(review or "").strip()
    if "：" in raw:
        return raw.split("：")[-1].strip()[:40] or "模拟主题"
    return raw[:40] or "模拟主题"


def install_fake_pipeline(*, force: bool = False) -> bool:
    """Install local fake implementations across LLM / Kling / TTS / postprod modules."""
    global _INSTALLED
    if _INSTALLED:
        return True
    if not force and not is_fake_pipeline_enabled():
        return False

    log.warning(
        "\n========================================================================\n"
        "[WEB_FAKE_PIPELINE=1] 假管线模式已启用！LLM/可灵/TTS/BGM 均为本地模拟，"
        "视频与封面由 ffmpeg 现场合成。严禁在生产环境开启！\n"
        "========================================================================"
    )

    async def _fake_script(theme: str, style, *args, **kwargs) -> str:
        return f"解说稿草稿（{style.display_name}）：{theme}"

    def _fake_review(scripts: str, style) -> str:
        return f"审核通过解说稿：{scripts}"

    async def _fake_evaluate(review: str) -> dict[str, Any]:
        topic = _extract_theme_from_review(review)
        return {
            "plans": [
                {
                    "script_index": 1,
                    "angle": f"{topic}·快节奏核心拆解",
                    "total_duration_sec": 10,
                    "quality": "standard",
                    "quality_reason": "标准短视频解说节奏",
                    "clips": [
                        {
                            "clip_no": 1,
                            "duration_sec": 5,
                            "scene_summary": f"开场镜头：城市霓虹聚焦「{topic}」核心悬念",
                            "narration_segment": f"3秒看懂{topic}为什么突然火出圈。",
                            "reason": "强钩子开场",
                        },
                        {
                            "clip_no": 2,
                            "duration_sec": 5,
                            "scene_summary": f"收尾镜头：工作室创作者演示「{topic}」落地效果",
                            "narration_segment": "掌握这个思路，普通人也能快速上手。",
                            "reason": "明确行动结论",
                        },
                    ],
                },
                {
                    "script_index": 2,
                    "angle": f"{topic}·深度趋势洞察",
                    "total_duration_sec": 15,
                    "quality": "standard",
                    "quality_reason": "三段式结构适合知识与观点类内容",
                    "clips": [
                        {
                            "clip_no": 1,
                            "duration_sec": 5,
                            "scene_summary": "数据大屏特写展示行业拐点",
                            "narration_segment": f"很多人以为{topic}只是短期风口。",
                            "reason": "制造反差",
                        },
                        {
                            "clip_no": 2,
                            "duration_sec": 5,
                            "scene_summary": "实验室与日常工作台交替切镜",
                            "narration_segment": "但真正的变化已经发生在底层流程里。",
                            "reason": "中段展开",
                        },
                        {
                            "clip_no": 3,
                            "duration_sec": 5,
                            "scene_summary": "日出城市全景缓慢拉远",
                            "narration_segment": "越早建立工作流，越能拿到先发红利。",
                            "reason": "价值升华",
                        },
                    ],
                },
            ]
        }

    async def _fake_visual(selected: str, style, character=None, plan_clips=None) -> str:
        clips = list(plan_clips or [])
        if not clips:
            clips = [
                {"clip_no": 1, "scene_summary": "night skyline with soft indigo neon reflections", "narration_segment": "核心拆解"},
                {"clip_no": 2, "scene_summary": "creator desk in moody studio with warm rim lighting", "narration_segment": "实操落地"},
            ]
        cam_cycle = [
            {"type": "push_in", "config": {"horizontal": 0, "vertical": 0, "zoom": 5}},
            {"type": "pan_right", "config": {"horizontal": 4, "vertical": 0, "zoom": 0}},
            {"type": "pull_out", "config": {"horizontal": 0, "vertical": 0, "zoom": -4}},
        ]
        shots = []
        for idx, c in enumerate(clips, start=1):
            c_no = int(c.get("clip_no") or idx)
            scene = str(c.get("scene_summary") or f"scene {c_no}")
            narr = str(c.get("narration_segment") or f"镜头{c_no}")
            shots.append(
                {
                    "shot_no": c_no,
                    "image_prompt": f"cinematic shot {c_no}: {scene}, soft rim lighting, vertical 9:16 editorial",
                    "kling_prompt": f"smooth camera movement across shot {c_no}: {scene}",
                    "camera_control": cam_cycle[(c_no - 1) % len(cam_cycle)],
                    "narration_segment": narr,
                }
            )
        return json.dumps(
            {
                "shots": shots,
                "captions": [s["narration_segment"][:12] for s in shots],
                "tags": ["AI工作台", "短视频", "效率工具"],
            },
            ensure_ascii=False,
        )

    def _fake_operation(scripts_text: str) -> str:
        topic = _extract_theme_from_review(scripts_text)
        return json.dumps(
            [
                {"title": f"{topic}：3秒看懂核心逻辑", "tags": ["AI工作台", "短视频", "干货分享"]},
                {"title": f"{topic}深度拆解：普通人怎么抓住机会", "tags": ["趋势洞察", "短视频", "效率"]},
            ],
            ensure_ascii=False,
        )

    async def _fake_hooks(narration: str, style_name: str, n: int = 3) -> HookResult:
        return HookResult(
            variants=[
                HookVariant("data", "数据冲击型", "3秒看懂这个新趋势背后的核心逻辑", "强开场"),
                HookVariant("suspense", "悬念型", "为什么90%的人还没注意到这个变化？", "引发好奇"),
            ],
            recommended="data",
        )

    async def _fake_rhythm(narration: str, total_sec: float, style_name: str) -> RhythmPlan:
        return RhythmPlan(
            total_duration_sec=total_sec,
            attention_points=[AttentionPoint(3.0, "cut", 4, "镜头切换", "")],
            density_score=2.2,
        )

    async def _fake_anchors(*args, **kwargs) -> StoryAnchors:
        return StoryAnchors()

    async def _fake_generate_clip(
        *,
        image_prompt: str,
        kling_prompt: str,
        output_path: str,
        style,
        duration_sec: int = 5,
        quality: str = "standard",
        character_ref_path: str | None = None,
        first_frame_path: str | None = None,
        camera_control: dict | None = None,
        storyboard_id: str | None = None,
        clip_no: int | None = None,
    ) -> VideoResult:
        idx = max(1, int(clip_no or 1))
        color = _PALETTE[(idx - 1) % len(_PALETTE)]
        label = f"CLIP {idx} ({duration_sec}s)"
        if "user revision:" in image_prompt:
            label = f"CLIP {idx} REGEN ({duration_sec}s)"
        await asyncio.to_thread(
            _synthesize_color_video,
            output_path,
            duration_sec=int(duration_sec or 5),
            label=label,
            color_hex=color,
        )
        first_frame_out = os.path.join(os.path.dirname(output_path), f"clip_{idx:02d}_first_frame.png")
        if not os.path.isfile(first_frame_out):
            await asyncio.to_thread(
                _synthesize_image,
                first_frame_out,
                color_hex=color,
                label=label,
            )
        return VideoResult(
            url="",
            local_path=output_path,
            duration_sec=float(duration_sec or 5),
            model="fake-ffmpeg-v1",
        )

    def _fake_extract_last_frame(video_path: str, output_path: str) -> str:
        _synthesize_image(output_path, color_hex=_PALETTE[0], label="TAIL")
        return output_path

    async def _fake_tts(text: str, output_path: str, voice: str = "narrator_male", **kwargs):
        dur_sec = max(5, min(30, round(len(text) / 6.0) or 10))
        await asyncio.to_thread(_synthesize_audio, output_path, duration_sec=dur_sec)
        return _FakeTTSResult(audio_path=Path(output_path), duration_ms=dur_sec * 1000)

    async def _fake_sfx(scene: str, video_duration_sec: float = 10) -> SFXPlan:
        return SFXPlan(scene_desc=scene, items=[])

    async def _fake_bgm(script_text: str) -> BGMMatch:
        return BGMMatch(
            mood="cyberpunk",
            mood_name="赛博/科技",
            file_path=None,
            confidence=0.9,
            reason="假管线模拟 BGM",
            volume_ratio=0.25,
        )

    async def _fake_mix(video_path: str, output_path: str, **kwargs) -> str:
        shutil.copyfile(video_path, output_path)
        return output_path

    def _fake_av_sync(video_path, voiceover_path, mixed_path, corrected_output_path) -> AvSyncReport:
        return AvSyncReport(
            video_sec=10.0,
            voiceover_sec=9.9,
            final_sec=10.0,
            drift_sec=-0.1,
            severity="pass",
            correction_applied="none",
        )

    async def _fake_cover(video_path: str, output_path: str, title: str = "", frame_sec: float = 1.0) -> str:
        await asyncio.to_thread(_synthesize_image, output_path, color_hex="0x312e81", label="FINAL COVER")
        return output_path

    async def _fake_compress(input_path: str, output_path: str, preset: str = "douyin") -> str:
        shutil.copyfile(input_path, output_path)
        return output_path

    async def _fake_apply_rhythm(input_path: str, output_path: str, rhythm_plan) -> RhythmEditResult:
        return RhythmEditResult(output_path=input_path, sfx_cues=[])

    async def _fake_quality(**kwargs) -> QualityScore:
        return QualityScore(
            total=88.0,
            passed=True,
            dimensions={"hook_score": 90, "content_score": 88, "structure_score": 86, "visual_score": 88, "viral_score": 88},
            issues=[],
            suggestions=[],
        )

    def _fake_vl_critic(video_path: str, **kwargs) -> VLCriticScore:
        return VLCriticScore(
            total=86.0,
            passed=True,
            dimensions={"visual_realism": 86, "shot_diversity": 86},
            issues=[],
            suggestions=[],
            should_regenerate=False,
            frames_analyzed=6,
        )

    _patch(char_mgr, "resolve_operator_to_character", lambda op, style_name="": None)
    _patch(chains_mod, "lobster_vertical", _fake_script)
    _patch(chains_mod, "lobster_creative", _fake_script)
    _patch(chains_mod, "lobster_reference", _fake_script)
    _patch(chains_mod, "lobster_baogai", _fake_script)
    _patch(chains_mod, "lobster_rewrite", _fake_script)
    _patch(chains_mod, "lobster_review", _fake_review)
    _patch(chains_mod, "lobster_evaluate", _fake_evaluate)
    _patch(chains_mod, "lobster_visual", _fake_visual)
    _patch(chains_mod, "lobster_operation", _fake_operation)
    _patch(hook_mod, "generate_hook_variants", _fake_hooks)
    _patch(rhythm_mod, "annotate_rhythm", _fake_rhythm)
    _patch(anchors_mod, "extract_anchors_from_first_clip", _fake_anchors)
    _patch(i2v_mod, "generate_clip", _fake_generate_clip)
    _patch(i2v_mod, "extract_last_frame", _fake_extract_last_frame)
    _patch(i2v_mod, "concat_clips", _concat_videos)
    _patch(voiceover_mod, "synthesize_with_fallback", _fake_tts)
    _patch(voiceover_mod, "whisper_fallback_timestamps", lambda *a, **k: asyncio.sleep(0, result=[]))
    _patch(sfx_mod, "analyze_scene_sfx", _fake_sfx)
    _patch(bgm_mod, "analyze_mood", _fake_bgm)
    _patch(mixer_mod, "mix_simple", _fake_mix)
    _patch(av_sync_mod, "check_and_correct_av_sync", _fake_av_sync)
    _patch(cover_mod, "generate_cover", _fake_cover)
    _patch(editor_mod, "compress", _fake_compress)
    _patch(rhythm_editor_mod, "apply_rhythm", _fake_apply_rhythm)
    _patch(quality_mod, "score_content", _fake_quality)
    _patch(critic_mod, "score_video_with_vl", _fake_vl_critic)
    _patch(dreaming_scheduler, "append_approved_memory", lambda proposal, path=None: None)

    _INSTALLED = True
    return True


def uninstall_fake_pipeline() -> None:
    """Restore original module attributes (mainly for test isolation)."""
    global _INSTALLED
    while _ORIGINALS:
        module, attr, original = _ORIGINALS.pop()
        setattr(module, attr, original)
    _INSTALLED = False
