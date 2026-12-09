"""Local fake pipeline mode (WEB_FAKE_PIPELINE=1) for zero-cost browser & E2E verification.

Replaces external paid APIs (LLM / Kling / TTS / VL-critic) with deterministic local fakes
while running the REAL post-production pipeline end-to-end:
- real ``concat_with_transitions`` (xfade + acrossfade)
- real licensed BGM + SFX lookup from ``assets/*/manifest.json``
- real ``mixer.mix_simple`` (BGM fade in/out + sidechaincompress ducking + 2-pass loudnorm)
- real ``av_sync`` check & loudness measurement
- real ``burn_captions_from_word_timestamps`` synced with synthesized speech-like TTS
- real ``first_frame_strategy`` (visible ``FRESH`` / ``CHAIN`` badge burned onto each clip)

NEVER enable in production; startup logs a prominent WARNING when active.
"""
from __future__ import annotations

import array
import asyncio
import hashlib
import json
import logging
import math
import os
import shutil
import subprocess
import tempfile
import wave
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
import layers.L4_audio.sfx as sfx_mod
import layers.L4_audio.voiceover as voiceover_mod
import layers.L5_postprod.av_sync as av_sync_mod
import layers.L5_postprod.captions as captions_mod
import layers.L5_postprod.cover as cover_mod
import layers.L5_postprod.editor as editor_mod
import layers.L7_optimization.critic_engine as critic_mod
import layers.L7_optimization.quality_gate as quality_mod
from layers.L2_creative.hook_engine import HookResult, HookVariant
from layers.L2_creative.prompt_director.anchors import StoryAnchors
from layers.L2_creative.rhythm_engine import AttentionPoint, RhythmPlan
from layers.L3_visual.providers.base import VideoResult
from layers.L4_audio.bgm import BGMMatch
from layers.L4_audio.sfx import SFXItem, SFXPlan
from layers.L4_audio.voiceover import TTSResult, WordTimestamp
from layers.L7_optimization.critic_engine import VLCriticScore
from layers.L7_optimization.quality_gate import QualityScore

log = logging.getLogger(__name__)

_INSTALLED = False
_ORIGINALS: list[tuple[Any, str, Any]] = []

# High-contrast distinct clip backdrops so transitions (xfade) are unmistakable
_PALETTE = [
    "0x1d4ed8",  # royal blue
    "0x0f766e",  # deep teal
    "0x7c2d12",  # warm terracotta
    "0x581c87",  # deep purple
    "0x3f6212",  # olive green
]

_STRONG_PUNCT = set("。！？!?")
_SOFT_PUNCT = set("，、；：,;")
_ALL_PUNCT = _STRONG_PUNCT | _SOFT_PUNCT | set("“”\"'‘’（）()《》【】[]·—…")


def is_fake_pipeline_enabled() -> bool:
    return os.environ.get("WEB_FAKE_PIPELINE", "").strip().lower() in ("1", "true", "yes", "on")


def _patch(module: Any, attr: str, replacement: Any) -> None:
    _ORIGINALS.append((module, attr, getattr(module, attr)))
    setattr(module, attr, replacement)


def _ffmpeg_bin() -> str | None:
    return shutil.which("ffmpeg")


def _detect_font_path() -> str | None:
    for candidate in (
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/msyh.ttc",
    ):
        if os.path.isfile(candidate):
            return candidate
    return None


def _render_clip_badge_png(
    output_png: str,
    *,
    width: int = 540,
    height: int = 960,
    clip_title: str,
    first_frame_source: str,
    scene_hint: str = "",
) -> bool:
    """Render a crisp upper-safe-zone RGBA badge overlay using Pillow (works without drawtext)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return False

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    font_path = _detect_font_path()
    if font_path:
        font_title = ImageFont.truetype(font_path, 38)
        font_badge = ImageFont.truetype(font_path, 22)
        font_sub = ImageFont.truetype(font_path, 18)
    else:
        font_title = ImageFont.load_default()
        font_badge = ImageFont.load_default()
        font_sub = ImageFont.load_default()

    # Upper-center card (y=130..370) leaves bottom subtitle safe zone (y=640..840) completely clear
    card_left, card_top, card_right, card_bottom = 36, 130, width - 36, 370
    draw.rounded_rectangle(
        [card_left, card_top, card_right, card_bottom],
        radius=20,
        fill=(15, 23, 42, 205),
        outline=(148, 163, 184, 150),
        width=2,
    )

    # Line 1: Clip number & duration
    tbox = draw.textbbox((0, 0), clip_title, font=font_title)
    tw = tbox[2] - tbox[0]
    draw.text(((width - tw) // 2, card_top + 28), clip_title, font=font_title, fill=(248, 250, 252, 255))

    # Line 2: First-frame strategy pill (FRESH vs CHAIN)
    is_chain = first_frame_source.lower() == "chain"
    pill_text = "首帧: CHAIN · 沿用尾帧" if is_chain else "首帧: FRESH · 文生图"
    pill_fill = (217, 119, 6, 235) if is_chain else (5, 150, 105, 235)
    pbox = draw.textbbox((0, 0), pill_text, font=font_badge)
    pw, ph = pbox[2] - pbox[0], pbox[3] - pbox[1]
    px = (width - pw) // 2
    py = card_top + 102
    draw.rounded_rectangle(
        [px - 18, py - 10, px + pw + 18, py + ph + 10],
        radius=16,
        fill=pill_fill,
    )
    draw.text((px, py), pill_text, font=font_badge, fill=(255, 255, 255, 255))

    # Line 3: Scene hint
    clean_scene = (scene_hint or "").strip()
    if len(clean_scene) > 22:
        clean_scene = clean_scene[:21] + "…"
    if clean_scene:
        sbox = draw.textbbox((0, 0), clean_scene, font=font_sub)
        sw = sbox[2] - sbox[0]
        draw.text(((width - sw) // 2, card_top + 174), clean_scene, font=font_sub, fill=(203, 213, 225, 240))

    canvas.save(output_png, "PNG")
    return True


def _synthesize_color_video(
    output_path: str,
    *,
    duration_sec: int,
    label: str,
    color_hex: str,
    first_frame_source: str = "fresh",
    scene_hint: str = "",
) -> None:
    """Create a real playable 9:16 H.264/AAC MP4 with visible clip & first-frame strategy badge."""
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        Path(output_path).write_bytes(b"\x00\x00\x00\x18ftypmp42fake-mp4-data" * 32)
        return

    dur = max(1, min(15, int(duration_sec or 5)))
    with tempfile.TemporaryDirectory() as td:
        badge_png = os.path.join(td, "badge.png")
        has_badge = _render_clip_badge_png(
            badge_png,
            clip_title=label,
            first_frame_source=first_frame_source,
            scene_hint=scene_hint,
        )
        encode_args = [
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "96k",
            "-ar", "44100",
            "-ac", "2",
            "-shortest",
            "-movflags", "+faststart",
            output_path,
        ]
        if has_badge:
            cmd = [
                ffmpeg, "-y",
                "-f", "lavfi", "-i", f"color=c={color_hex}:s=540x960:r=24:d={dur}",
                "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={dur}",
                "-i", badge_png,
                "-filter_complex", "[0:v][2:v]overlay=0:0:format=auto[v]",
                "-map", "[v]",
                "-map", "1:a",
                *encode_args,
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if res.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
                return

        # Fallback: plain color video with silent audio track
        cmd_plain = [
            ffmpeg, "-y",
            "-f", "lavfi", "-i", f"color=c={color_hex}:s=540x960:r=24:d={dur}",
            "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={dur}",
            "-map", "0:v",
            "-map", "1:a",
            *encode_args,
        ]
        res2 = subprocess.run(cmd_plain, capture_output=True, text=True, timeout=30)
        if res2.returncode != 0:
            raise RuntimeError(f"fake ffmpeg video synthesis failed: {res2.stderr[-200:]}")


def _synthesize_image(
    output_path: str,
    *,
    color_hex: str,
    label: str = "COVER",
    first_frame_source: str = "fresh",
    scene_hint: str = "",
) -> None:
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    try:
        from PIL import Image

        rgb_int = int(color_hex.replace("0x", ""), 16)
        bg_rgb = ((rgb_int >> 16) & 255, (rgb_int >> 8) & 255, rgb_int & 255)
        base = Image.new("RGBA", (540, 960), (*bg_rgb, 255))
        with tempfile.TemporaryDirectory() as td:
            badge_png = os.path.join(td, "badge.png")
            if _render_clip_badge_png(
                badge_png,
                clip_title=label,
                first_frame_source=first_frame_source,
                scene_hint=scene_hint,
            ):
                overlay = Image.open(badge_png).convert("RGBA")
                base = Image.alpha_composite(base, overlay)
        out_ext = Path(output_path).suffix.lower()
        if out_ext in (".jpg", ".jpeg"):
            base.convert("RGB").save(output_path, "JPEG", quality=88)
        else:
            base.convert("RGB").save(output_path, "PNG")
        return
    except Exception:
        pass

    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        Path(output_path).write_bytes(b"\xff\xd8\xff\xe0fake-jpg-data")
        return
    cmd_plain = [
        ffmpeg, "-y",
        "-f", "lavfi", "-i", f"color=c={color_hex}:s=540x960:d=0.1",
        "-frames:v", "1",
        output_path,
    ]
    subprocess.run(cmd_plain, capture_output=True, text=True, timeout=15, check=True)


def _synthesize_speech_like_tts(
    text: str,
    output_path: str,
    *,
    target_duration_sec: float | None = None,
) -> tuple[int, list[WordTimestamp]]:
    """Synthesize speech-like per-character audio with silence pauses + exact word timestamps.

    Each spoken character becomes a pitched harmonic burst with smooth attack/release envelope,
    while punctuation & lead-in/out become pure silence so BGM ducking (sidechaincompress) is
    clearly audible and captions stay synced within a few milliseconds.
    """
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    clean_text = captions_mod.to_simplified_zh(str(text or "").strip())
    if not clean_text:
        clean_text = "这是一段示例解说旁白。"

    # Build tokens: spoken char (plus immediately attached trailing punctuation) + pause units
    tokens: list[dict[str, Any]] = []
    for ch in clean_text:
        if ch.isspace():
            if tokens:
                tokens[-1]["pause_units"] = max(tokens[-1]["pause_units"], 0.4)
            continue
        if ch in _ALL_PUNCT:
            if tokens:
                tokens[-1]["word"] += ch
                if ch in _STRONG_PUNCT:
                    tokens[-1]["pause_units"] = max(tokens[-1]["pause_units"], 2.8)
                elif ch in _SOFT_PUNCT:
                    tokens[-1]["pause_units"] = max(tokens[-1]["pause_units"], 1.5)
            continue
        tokens.append({"word": ch, "speak_units": 1.0, "pause_units": 0.16})

    if not tokens:
        tokens = [{"word": "旁", "speak_units": 1.0, "pause_units": 0.2}]

    lead_in_sec = 0.45
    tail_out_sec = 0.45
    total_units = sum(t["speak_units"] + t["pause_units"] for t in tokens)

    if target_duration_sec and target_duration_sec > 1.8:
        usable = max(1.0, float(target_duration_sec) - lead_in_sec - tail_out_sec - 0.08)
        unit_sec = max(0.08, min(0.36, usable / max(total_units, 1e-6)))
    else:
        unit_sec = 0.22

    sample_rate = 44100
    samples = array.array("h")

    def _append_silence(sec: float) -> None:
        n = max(0, int(round(sec * sample_rate)))
        if n > 0:
            samples.extend([0] * (n * 2))

    def _append_syllable(ch: str, sec: float) -> None:
        n = max(1, int(round(sec * sample_rate)))
        # Deterministic pleasant formant-like pitch per character (185..275 Hz)
        digest = hashlib.md5(ch.encode("utf-8")).digest()
        base_f0 = 185.0 + (digest[0] % 90)
        end_f0 = base_f0 * (0.94 + (digest[1] % 13) * 0.01)
        attack = max(1, int(n * 0.12))
        release = max(1, int(n * 0.18))
        two_pi = 2.0 * math.pi
        phase = 0.0
        amp_scale = 0.48 * 32767.0
        for i in range(n):
            frac = i / n
            f0 = base_f0 + (end_f0 - base_f0) * frac
            phase += two_pi * f0 / sample_rate
            if i < attack:
                env = 0.5 * (1.0 - math.cos(math.pi * i / attack))
            elif i > n - release:
                rem = max(0, n - i)
                env = 0.5 * (1.0 - math.cos(math.pi * rem / release))
            else:
                env = 1.0
            # Multi-harmonic speech-like timbre (fundamental + 2nd + 3rd + subtle 4th formant)
            wave_val = (
                0.56 * math.sin(phase)
                + 0.26 * math.sin(2.0 * phase + 0.3)
                + 0.13 * math.sin(3.0 * phase + 0.7)
                + 0.05 * math.sin(4.0 * phase)
            )
            pcm = int(max(-32767, min(32767, wave_val * env * amp_scale)))
            samples.append(pcm)
            samples.append(pcm)

    _append_silence(lead_in_sec)
    cursor_sec = lead_in_sec
    word_timestamps: list[WordTimestamp] = []

    for tok in tokens:
        speak_sec = tok["speak_units"] * unit_sec
        pause_sec = tok["pause_units"] * unit_sec
        start_ms = int(round(cursor_sec * 1000))
        _append_syllable(tok["word"][0], speak_sec)
        cursor_sec += speak_sec
        end_ms = int(round(cursor_sec * 1000))
        word_timestamps.append(WordTimestamp(word=tok["word"], start_ms=start_ms, end_ms=end_ms))
        _append_silence(pause_sec)
        cursor_sec += pause_sec

    # Pad tail so total duration matches target cleanly (letting BGM swell back before fade-out)
    remaining_tail = tail_out_sec
    if target_duration_sec and target_duration_sec > cursor_sec + 0.15:
        remaining_tail = min(1.2, float(target_duration_sec) - cursor_sec - 0.05)
    _append_silence(max(0.25, remaining_tail))
    total_ms = int(round((len(samples) / 2.0 / sample_rate) * 1000.0))

    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        Path(output_path).write_bytes(b"ID3fake-mp3-data")
        return total_ms, word_timestamps

    with tempfile.TemporaryDirectory() as td:
        wav_path = os.path.join(td, "tts.wav")
        with wave.open(wav_path, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(samples.tobytes())

        res = subprocess.run(
            [
                ffmpeg, "-y",
                "-i", wav_path,
                "-c:a", "libmp3lame",
                "-b:a", "128k",
                output_path,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res.returncode != 0 or not os.path.isfile(output_path):
            raise RuntimeError(f"fake TTS mp3 encode failed: {res.stderr[-200:]}")

    return total_ms, word_timestamps


def _extract_theme_from_review(review: str) -> str:
    raw = str(review or "").strip()
    if "：" in raw:
        return raw.split("：")[-1].strip()[:40] or "模拟主题"
    return raw[:40] or "模拟主题"


def install_fake_pipeline(*, force: bool = False) -> bool:
    """Install local fakes for paid external APIs while running real post-production."""
    global _INSTALLED
    if _INSTALLED:
        return True
    if not force and not is_fake_pipeline_enabled():
        return False

    log.warning(
        "\n========================================================================\n"
        "[WEB_FAKE_PIPELINE=1] 假管线模式已启用！LLM/可灵/TTS 为本地模拟，"
        "但转场、BGM/SFX 混音、ducking、loudnorm 与字幕均走真实后期管线。严禁在生产环境开启！\n"
        "========================================================================"
    )

    async def _fake_script(theme: str, style, *args, **kwargs) -> str:
        return f"解说稿草稿（{style.display_name}）：{theme}"

    def _fake_review(scripts: str, style) -> str:
        return f"审核通过解说稿：{scripts}"

    async def _fake_evaluate(review: str) -> dict[str, Any]:
        topic = _extract_theme_from_review(review)
        short_topic = topic[:10]
        return {
            "plans": [
                {
                    "script_index": 1,
                    "angle": f"{topic}·快节奏核心拆解",
                    "total_duration_sec": 10,
                    "quality": "standard",
                    "quality_reason": "标准短视频解说节奏（跨场景切换）",
                    "clips": [
                        {
                            "clip_no": 1,
                            "duration_sec": 5,
                            "scene_id": "city_night",
                            "location": "城市霓虹天台",
                            "scene_summary": f"开场镜头：城市霓虹聚焦「{short_topic}」核心悬念",
                            "narration_segment": f"三秒看懂，{short_topic}为何突然火出圈。",
                            "reason": "强钩子开场",
                        },
                        {
                            "clip_no": 2,
                            "duration_sec": 5,
                            "scene_id": "studio_desk",
                            "location": "创作者工作室",
                            "scene_summary": f"收尾镜头：工作室创作者演示「{short_topic}」落地效果",
                            "narration_segment": "掌握这个思路，普通人也能快速上手。",
                            "reason": "明确行动结论",
                        },
                    ],
                },
                {
                    "script_index": 2,
                    "angle": f"{topic}·深度趋势洞察（换场景+同场景连镜）",
                    "total_duration_sec": 15,
                    "quality": "standard",
                    "quality_reason": "三段式结构：第 2 段换场景 fresh，第 3 段同场景 chain 尾帧",
                    "clips": [
                        {
                            "clip_no": 1,
                            "duration_sec": 5,
                            "scene_id": "data_room",
                            "location": "数据大屏演播室",
                            "scene_summary": "数据大屏演播室特写，展示行业关键拐点",
                            "narration_segment": f"很多人以为，{short_topic}只是短期风口。",
                            "reason": "制造反差",
                        },
                        {
                            "clip_no": 2,
                            "duration_sec": 5,
                            "scene_id": "studio_desk",
                            "location": "创作者工作台",
                            "scene_summary": "切换到创作者工作台近景，拆解日常流程变化",
                            "narration_segment": "但真正的变化，已经发生在底层流程里。",
                            "reason": "换场景展开（fresh）",
                        },
                        {
                            "clip_no": 3,
                            "duration_sec": 5,
                            "scene_id": "studio_desk",
                            "location": "创作者工作台",
                            "scene_summary": "创作者工作台延续镜头缓缓拉远，定格成果",
                            "narration_segment": "越早建立工作流，越能拿到先发红利。",
                            "reason": "同场景承接尾帧（chain）",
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
                "captions": [s["narration_segment"][:14] for s in shots],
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
        cue_t = max(1.0, min(float(total_sec or 10.0) - 1.5, 4.7))
        return RhythmPlan(
            total_duration_sec=float(total_sec or 10.0),
            attention_points=[
                AttentionPoint(cue_t, "sfx", 4, "转场划过音效", ""),
                AttentionPoint(max(0.8, cue_t - 2.0), "cut", 3, "镜头切换", ""),
            ],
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
        ff_source = "chain" if first_frame_path else "fresh"
        label = f"CLIP #{idx} ({duration_sec}s)"
        if "user revision:" in image_prompt:
            label = f"CLIP #{idx} REGEN ({duration_sec}s)"
        scene_hint = image_prompt.split(":", 1)[1].split(",", 1)[0].strip() if ":" in image_prompt else image_prompt[:22]

        await asyncio.to_thread(
            _synthesize_color_video,
            output_path,
            duration_sec=int(duration_sec or 5),
            label=label,
            color_hex=color,
            first_frame_source=ff_source,
            scene_hint=scene_hint,
        )
        first_frame_out = os.path.join(os.path.dirname(output_path), f"clip_{idx:02d}_first_frame.png")
        if not os.path.isfile(first_frame_out):
            await asyncio.to_thread(
                _synthesize_image,
                first_frame_out,
                color_hex=color,
                label=label,
                first_frame_source=ff_source,
                scene_hint=scene_hint,
            )
        return VideoResult(
            url="",
            local_path=output_path,
            duration_sec=float(duration_sec or 5),
            model="fake-ffmpeg-v1",
            first_frame_source=ff_source,
        )

    async def _fake_tts(text: str, output_path: str, voice: str = "narrator_male", **kwargs) -> TTSResult:
        # Pace synthesized voiceover to match the concatenated video duration in output_dir if present
        target_dur: float | None = None
        sibling_final = Path(output_path).parent / "final.mp4"
        if sibling_final.is_file():
            probed = av_sync_mod.probe_video_duration(sibling_final)
            if probed > 1.5:
                target_dur = probed
        duration_ms, word_ts = await asyncio.to_thread(
            _synthesize_speech_like_tts,
            text,
            output_path,
            target_duration_sec=target_dur,
        )
        return TTSResult(
            audio_path=Path(output_path),
            duration_ms=duration_ms,
            voice_type=voice,
            text=text,
            word_timestamps=word_ts,
            timestamp_source="tts",
        )

    async def _fake_sfx(scene: str, video_duration_sec: float = 10) -> SFXPlan:
        dur = max(3.0, float(video_duration_sec or 10.0))
        items: list[SFXItem] = []
        whoosh = sfx_mod._resolve_sfx_file("whoosh")
        if whoosh:
            items.append(
                SFXItem(
                    category="whoosh",
                    name="开场转场音",
                    timestamp_sec=0.35,
                    duration_sec=1.0,
                    file_path=whoosh,
                )
            )
        impact = sfx_mod._resolve_sfx_file("impact")
        if impact and dur >= 6.0:
            items.append(
                SFXItem(
                    category="impact",
                    name="重点强调音",
                    timestamp_sec=round(min(dur - 1.5, dur * 0.55), 2),
                    duration_sec=1.0,
                    file_path=impact,
                )
            )
        return SFXPlan(scene_desc=scene, items=items)

    async def _fake_bgm(script_text: str) -> BGMMatch:
        bgm_file, is_fb = bgm_mod._pick_bgm_file_with_status("cyberpunk")
        return BGMMatch(
            mood="cyberpunk",
            mood_name="赛博/科技",
            file_path=bgm_file,
            confidence=0.95,
            reason="假管线本地授权配乐匹配",
            volume_ratio=0.35,
            is_fallback=is_fb,
        )

    async def _fake_cover(video_path: str, output_path: str, title: str = "", frame_sec: float = 1.0) -> str:
        await asyncio.to_thread(
            _synthesize_image,
            output_path,
            color_hex="0x312e81",
            label="FINAL COVER",
            first_frame_source="fresh",
            scene_hint=title[:22],
        )
        return output_path

    async def _fake_compress(input_path: str, output_path: str, preset: str = "douyin") -> str:
        # Preserve already-encoded H.264 + -14 LUFS loudnorm audio cleanly without slow re-encode
        shutil.copyfile(input_path, output_path)
        return output_path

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
    _patch(voiceover_mod, "synthesize_with_fallback", _fake_tts)
    _patch(voiceover_mod, "whisper_fallback_timestamps", lambda *a, **k: asyncio.sleep(0, result=[]))
    _patch(sfx_mod, "analyze_scene_sfx", _fake_sfx)
    _patch(bgm_mod, "analyze_mood", _fake_bgm)
    _patch(cover_mod, "generate_cover", _fake_cover)
    _patch(editor_mod, "compress", _fake_compress)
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
