"""动态字幕系统（多风格）

支持多种字幕风格，通过风格模板切换。
- 有真实 word-level 时间戳时：生成 ASS 字幕，精准同步（修复硬伤3）
- 无时间戳时：降级为 drawtext 均分方案
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from layers.L5_postprod.encoding import INTERMEDIATE_VIDEO_ARGS
from layers.L5_postprod.text_normalizer import to_simplified_zh
from functools import lru_cache
from typing import Literal

logger = logging.getLogger(__name__)

# The Apple silicon bundle supplies a readable font even when system fonts are protected.
BUNDLED_CJK = Path(__file__).resolve().parents[2] / "assets/fonts/NotoSansCJKsc-Bold.otf"


def ass_filter(filename: str) -> str:
    spec = f"ass={filename}"
    if BUNDLED_CJK.is_file():
        # Escape the option value, then the filtergraph (the app can be moved).
        path = re.sub(r"([\\':])", r"\\\1", str(BUNDLED_CJK.parent))
        spec += ":fontsdir=" + re.sub(r"([\\'\[\],;])", r"\\\1", path)
    return spec


@lru_cache(maxsize=8)
def _ffmpeg_has_filter(filter_name: str) -> bool:
    """Check once per process whether the installed ffmpeg binary supports a given filter."""
    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        pattern = re.compile(rf"\s{re.escape(filter_name)}\s")
        return bool(pattern.search(proc.stdout or ""))
    except Exception:
        return False


def _detect_pillow_font_path() -> str | None:
    """Find an available Chinese-capable TrueType/TTC font on macOS/Linux/Windows."""
    candidates = [
        str(BUNDLED_CJK),
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _probe_video_dimensions(video_path: Path | str) -> tuple[int, int]:
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-of", "csv=s=x:p=0",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        parts = (proc.stdout or "").strip().split("x")
        if len(parts) == 2:
            w, h = int(parts[0]), int(parts[1])
            if w > 0 and h > 0:
                return w, h
    except Exception:
        pass
    return 1080, 1920


async def _burn_captions_with_pillow_overlay(
    video_path: Path,
    output_path: Path,
    items: list[CaptionItem],
    style: str = "military",
    font_size: int | None = None,
) -> Path:
    """Fallback caption renderer using Pillow RGBA PNGs + ffmpeg overlay (works without libass/freetype)."""
    from PIL import Image, ImageDraw, ImageFont

    width, height = _probe_video_dimensions(video_path)
    params = _STYLE_PARAMS.get(style, _STYLE_PARAMS["military"])
    font_path = _detect_pillow_font_path()
    # Scale font size relative to 1080px reference width so 540x960 and 1080x1920 both look balanced
    scale = width / 1080.0
    base_px = max(32, int(params.get("fontsize", 44)))
    font_px = max(22, int(round((font_size or base_px * 1.35) * scale)))
    stroke_w = max(2, int(round(int(params.get("borderw", 3)) * scale)))

    if font_path:
        font = ImageFont.truetype(font_path, font_px)
    else:
        font = ImageFont.load_default()

    fill_color = str(params.get("fontcolor", "white"))
    stroke_color = str(params.get("bordercolor", "black"))

    with tempfile.TemporaryDirectory() as td:
        input_args: list[str] = ["-i", str(video_path)]
        filter_parts: list[str] = []
        cur_label = "[0:v]"
        img_idx = 1

        # Safe zone: keep subtitles ~16% above bottom edge so mobile UI chrome never covers them
        safe_bottom_y = int(height * 0.80)
        if style == "drama":
            safe_bottom_y = int(height * 0.52)
        elif style == "cute":
            safe_bottom_y = int(height * 0.76)

        for item in items:
            raw_text = to_simplified_zh(str(item.text or "").strip())
            if not raw_text:
                continue
            lines = [ln.strip() for ln in raw_text.replace("\\N", "\n").splitlines() if ln.strip()]
            if not lines:
                continue

            canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            draw = ImageDraw.Draw(canvas)
            line_boxes = [draw.textbbox((0, 0), ln, font=font, stroke_width=stroke_w) for ln in lines]
            line_heights = [max(font_px, b[3] - b[1]) for b in line_boxes]
            line_gap = max(6, int(font_px * 0.28))
            total_h = sum(line_heights) + line_gap * (len(lines) - 1)
            y = max(int(height * 0.12), min(height - total_h - int(height * 0.12), safe_bottom_y - total_h))

            for ln, box, lh in zip(lines, line_boxes, line_heights):
                lw = box[2] - box[0]
                x = max(int(width * 0.06), (width - lw) // 2)
                # Subtle dark pill backdrop for legibility on bright/high-contrast clips
                pad_x, pad_y = max(10, int(14 * scale)), max(4, int(6 * scale))
                draw.rounded_rectangle(
                    [x - pad_x, y - pad_y, x + lw + pad_x, y + lh + pad_y],
                    radius=max(6, int(10 * scale)),
                    fill=(0, 0, 0, 135),
                )
                draw.text(
                    (x, y),
                    ln,
                    font=font,
                    fill=fill_color,
                    stroke_width=stroke_w,
                    stroke_fill=stroke_color,
                )
                y += lh + line_gap

            png_path = os.path.join(td, f"cap_{img_idx:03d}.png")
            canvas.save(png_path, "PNG")
            input_args.extend(["-i", png_path])
            out_label = f"[v{img_idx}]"
            start_s = max(0.0, float(item.start_sec))
            end_s = max(start_s + 0.1, float(item.end_sec))
            filter_parts.append(
                f"{cur_label}[{img_idx}:v]overlay=0:0:enable='between(t,{start_s:.3f},{end_s:.3f})'{out_label}"
            )
            cur_label = out_label
            img_idx += 1

        if not filter_parts:
            subprocess.run(["ffmpeg", "-y", "-i", str(video_path), "-c", "copy", str(output_path)], check=True)
            return output_path

        cmd = [
            "ffmpeg", "-y",
            *input_args,
            "-filter_complex", ";".join(filter_parts),
            "-map", cur_label,
            "-map", "0:a?",
            *INTERMEDIATE_VIDEO_ARGS,
            "-c:a", "copy",
            str(output_path),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"Pillow caption overlay failed: {stderr.decode('utf-8', errors='replace')[-400:]}")
    return output_path

CaptionStyle = Literal[
    "military",   # 军事风：白字粗黑边，底部居中
    "cute",       # 可爱风：粉色圆体，底部偏上
    "drama",      # 戏剧风：大号黄字，阴影，居中
    "danmaku",    # 弹幕风：小字横向滚动
    "minimal",    # 极简风：白字无边，底部
    "cinematic",  # 电影风：上下黑边 + 居中白字
]

FONT_PATHS = {
    "win": "C\\:/Windows/Fonts/msyh.ttc",
    "linux": "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
}


@dataclass
class CaptionItem:
    text: str
    start_sec: float
    end_sec: float


@dataclass
class CaptionConfig:
    items: list[CaptionItem]
    style: CaptionStyle = "military"
    font_path: str = ""
    font_size: int = 0
    position_y: str = ""


# ── 风格参数预设 ──
_STYLE_PARAMS: dict[str, dict] = {
    "military": {
        "fontsize": 42,
        "fontcolor": "white",
        "bordercolor": "black",
        "borderw": 3,
        "shadowx": 0, "shadowy": 0,
        "y_expr": "h-th-80",
        "x_expr": "(w-text_w)/2",
    },
    "cute": {
        "fontsize": 38,
        "fontcolor": "#FFB6C1",
        "bordercolor": "white",
        "borderw": 2,
        "shadowx": 0, "shadowy": 0,
        "y_expr": "h-th-120",
        "x_expr": "(w-text_w)/2",
    },
    "drama": {
        "fontsize": 52,
        "fontcolor": "#FFD700",
        "bordercolor": "black",
        "borderw": 4,
        "shadowx": 3, "shadowy": 3,
        "y_expr": "(h-th)/2",
        "x_expr": "(w-text_w)/2",
    },
    "danmaku": {
        "fontsize": 30,
        "fontcolor": "white",
        "bordercolor": "black",
        "borderw": 1,
        "shadowx": 0, "shadowy": 0,
        "y_expr": "50",
        "x_expr": "w-mod(t*200\\,w+text_w)-text_w",
    },
    "minimal": {
        "fontsize": 36,
        "fontcolor": "white@0.9",
        "bordercolor": "black@0.3",
        "borderw": 1,
        "shadowx": 0, "shadowy": 0,
        "y_expr": "h-th-60",
        "x_expr": "(w-text_w)/2",
    },
    "cinematic": {
        "fontsize": 40,
        "fontcolor": "white",
        "bordercolor": "black@0.0",
        "borderw": 0,
        "shadowx": 2, "shadowy": 2,
        "y_expr": "h-th-40",
        "x_expr": "(w-text_w)/2",
    },
}


def _detect_font() -> str:
    win_font = Path("C:/Windows/Fonts/msyh.ttc")
    if win_font.exists():
        return FONT_PATHS["win"]
    return FONT_PATHS["linux"]


def _escape_text(text: str) -> str:
    """转义 FFmpeg drawtext 特殊字符"""
    return (
        text
        .replace("\n", " ")
        .replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace(":", "\\:")
        .replace("%", "%%")
    )


def _trim_caption_text(text: str, max_chars: int = 16) -> str:
    clean = re.sub(r"\s+", "", to_simplified_zh(str(text or "").strip()))
    if len(clean) <= max_chars:
        return clean
    return clean[:max_chars]


def from_captions_list(
    captions: list[str],
    total_duration_sec: float,
) -> list[CaptionItem]:
    """将字幕列表均分时长，转为 CaptionItem 列表"""
    if not captions:
        return []
    per = total_duration_sec / len(captions)
    return [
        CaptionItem(
            text=cap,
            start_sec=round(i * per, 2),
            end_sec=round((i + 1) * per, 2),
        )
        for i, cap in enumerate(captions)
    ]


def build_drawtext_filters(config: CaptionConfig) -> str:
    """构建 FFmpeg -vf drawtext 滤镜串"""
    if not config.items:
        return ""

    style_key = config.style if config.style in _STYLE_PARAMS else "military"
    params = _STYLE_PARAMS[style_key]
    font = config.font_path or _detect_font()
    fontsize = config.font_size or params["fontsize"]

    filters = []
    for item in config.items:
        safe_text = _escape_text(_trim_caption_text(item.text))
        parts = [
            f"drawtext=text='{safe_text}'",
            f"fontfile={font}",
            f"fontsize={fontsize}",
            f"fontcolor={params['fontcolor']}",
            f"bordercolor={params['bordercolor']}",
            f"borderw={params['borderw']}",
            f"shadowx={params['shadowx']}",
            f"shadowy={params['shadowy']}",
            f"x={params['x_expr']}",
            f"y={config.position_y or params['y_expr']}",
            f"enable='between(t\\,{item.start_sec}\\,{item.end_sec})'",
        ]
        filters.append(":".join(parts))

    return ",".join(filters)


def build_cinematic_filter(width: int, height: int) -> str:
    """电影风额外滤镜：上下黑边"""
    bar_h = int(height * 0.08)
    return (
        f"drawbox=x=0:y=0:w={width}:h={bar_h}:color=black:t=fill,"
        f"drawbox=x=0:y={height - bar_h}:w={width}:h={bar_h}:color=black:t=fill"
    )


async def burn_captions(
    video_path: Path | str,
    output_path: Path | str,
    captions: list[str] | list[CaptionItem],
    style: CaptionStyle = "military",
    total_duration_sec: float | None = None,
    font_path: str = "",
) -> Path:
    """将字幕烧录到视频上

    Args:
        video_path: 输入视频
        output_path: 输出视频
        captions: 字幕文本列表或 CaptionItem 列表
        style: 字幕风格
        total_duration_sec: 视频总时长（当 captions 为 str 列表时必填）
    """
    video_path = Path(video_path)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if not captions:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(video_path), "-c", "copy", str(output_path)],
            check=True,
        )
        return output_path

    if isinstance(captions[0], str):
        if not total_duration_sec:
            result = subprocess.run(
                ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                 "-of", "csv=p=0", str(video_path)],
                capture_output=True, text=True,
            )
            total_duration_sec = float(result.stdout.strip() or "10")
        items = from_captions_list(captions, total_duration_sec)
    else:
        items = captions

    config = CaptionConfig(items=items, style=style, font_path=font_path)
    vf = build_drawtext_filters(config)

    if style == "cinematic":
        bar_filter = build_cinematic_filter(1080, 1920)
        vf = f"{bar_filter},{vf}" if vf else bar_filter

    if not vf:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(video_path), "-c", "copy", str(output_path)],
            check=True,
        )
        return output_path

    if not items:
        subprocess.run(["ffmpeg", "-y", "-i", str(video_path), "-c", "copy", str(output_path)], check=True)
        return output_path

    if not _ffmpeg_has_filter("drawtext"):
        logger.info("ffmpeg drawtext filter unavailable; burning %d captions via Pillow overlay", len(items))
        return await _burn_captions_with_pillow_overlay(video_path, output_path, items, style=style)

    cmd = [
        "ffmpeg", "-y",
        "-i", str(video_path),
        "-vf", vf,
        *INTERMEDIATE_VIDEO_ARGS,
        "-c:a", "copy",
        str(output_path),
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()

    if proc.returncode != 0:
        raise RuntimeError(f"Captions burn failed: {stderr.decode()[-300:]}")

    logger.info("Captions burned: %s [style=%s, %d items]", output_path, style, len(items))
    return output_path


# ── ASS 字幕渲染（基于真实 word-level 时间戳，修复硬伤3）──

_ASS_HEADER = """\
[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},72,&H00FFFFFF,&H000000FF,&H00000000,&HA0000000,-1,0,0,0,100,100,0,0,1,5,1,2,10,10,80,134

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

_FONT_ASS = "Source Han Sans CN"
_FONT_ASS_FALLBACK = "Microsoft YaHei"
_TIMESTAMP_RESCALE_MIN_DIFF_MS = 300
_TIMESTAMP_RESCALE_MIN_RATIO = 0.05


def _ms_to_ass_time(ms: int) -> str:
    """毫秒 → ASS 时间格式 H:MM:SS.cs"""
    cs = (ms % 1000) // 10
    s = (ms // 1000) % 60
    m = (ms // 60000) % 60
    h = ms // 3600000
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _group_words_to_lines(
    word_timestamps: list,
    chars_per_line: int = 12,
    gap_threshold_ms: int = 500,
) -> list[tuple[str, int, int]]:
    """将 word_timestamps 合并成更自然的字幕事件 (text, start_ms, end_ms)。

    先按停顿和句读优先切成字幕事件，再在单个事件内部做最多两行的排版，
    避免一句中文被生硬拆成前后两张字幕卡。
    """
    if not word_timestamps:
        return []

    events: list[tuple[str, int, int]] = []
    buf_words: list = []
    buf_chars = 0
    max_event_chars = max(chars_per_line + 6, chars_per_line * 2 - 2)
    soft_break_punct = "，、：；,;:"
    hard_break_punct = "。！？!?~"

    for wt in word_timestamps:
        word = str(getattr(wt, "word", "") or "")
        if not word:
            continue

        if buf_words:
            gap = wt.start_ms - buf_words[-1].end_ms
            prev_text = "".join(str(getattr(x, "word", "") or "") for x in buf_words)
            prev_tail = prev_text[-1] if prev_text else ""
            force_break = False

            if gap >= gap_threshold_ms:
                force_break = True
            elif prev_tail in hard_break_punct:
                force_break = True
            elif prev_tail in soft_break_punct and buf_chars >= max(6, chars_per_line - 2):
                force_break = True
            elif buf_chars + len(word) > max_event_chars and (
                prev_tail in soft_break_punct or buf_chars >= chars_per_line
            ):
                force_break = True

            if force_break:
                text = _wrap_caption_event_text("".join(str(x.word or "") for x in buf_words), chars_per_line)
                events.append((text, buf_words[0].start_ms, buf_words[-1].end_ms))
                buf_words = []
                buf_chars = 0

        buf_words.append(wt)
        buf_chars += len(word)

    if buf_words:
        text = _wrap_caption_event_text("".join(str(x.word or "") for x in buf_words), chars_per_line)
        events.append((text, buf_words[0].start_ms, buf_words[-1].end_ms))

    return events


def _wrap_caption_event_text(text: str, chars_per_line: int = 12) -> str:
    """Wrap one subtitle event into at most two visual lines."""
    clean = re.sub(r"\s+", "", to_simplified_zh(str(text or "").strip()))
    if len(clean) <= chars_per_line:
        return clean

    max_total = chars_per_line * 2
    if len(clean) > max_total:
        clean = clean[:max_total]

    split = _find_balanced_split(clean, chars_per_line)
    if split <= 0 or split >= len(clean):
        return clean

    first = clean[:split].rstrip("，、：；,.!?！？")
    second = clean[split:].lstrip("，、：；,.!?！？")
    if not first or not second:
        return clean
    return f"{first}\\N{second}"


def _find_balanced_split(text: str, chars_per_line: int) -> int:
    preferred = "，、：；,;:"
    forbidden_end = set("的了呢吗呀啊吧着")
    forbidden_start = set("的了呢吗呀啊吧着就也还又把被并而且但")
    center = min(chars_per_line, max(1, len(text) // 2))
    candidates = []

    for idx, ch in enumerate(text[:-1], start=1):
        score = abs(idx - center)
        if idx > chars_per_line + 2:
            score += 100
        if ch in preferred:
            score -= 4
        prev_ch = text[idx - 1]
        next_ch = text[idx]
        if prev_ch in forbidden_end:
            score += 3
        if next_ch in forbidden_start:
            score += 3
        candidates.append((score, idx))

    if not candidates:
        return min(chars_per_line, len(text))

    best_idx = min(candidates)[1]
    if best_idx <= 0:
        return min(chars_per_line, len(text))
    return best_idx


def _detect_ass_font() -> str:
    if BUNDLED_CJK.is_file():
        return "Noto Sans CJK SC"
    try:
        import subprocess as sp
        result = sp.run(
            ["fc-list", ":lang=zh", "--format=%{family[0]}\n"],
            capture_output=True, text=True, timeout=3,
        )
        if _FONT_ASS in result.stdout:
            return _FONT_ASS
    except Exception:
        pass
    if Path("C:/Windows/Fonts/msyh.ttc").exists():
        return _FONT_ASS_FALLBACK
    return _FONT_ASS_FALLBACK


def _probe_media_duration_ms(media_path: Path | str) -> int:
    """Read the real media duration in milliseconds via ffprobe."""
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if result.returncode != 0:
            return 0
        duration_sec = float((result.stdout or "").strip())
    except Exception as exc:
        logger.warning("probe media duration failed: %s", exc)
        return 0
    if duration_sec <= 0:
        return 0
    return int(duration_sec * 1000)


def _clone_word_timestamp(word_ts, start_ms: int, end_ms: int):
    cls = type(word_ts)
    try:
        return cls(word=word_ts.word, start_ms=start_ms, end_ms=end_ms)
    except Exception:
        clone = cls.__new__(cls)
        clone.word = word_ts.word
        clone.start_ms = start_ms
        clone.end_ms = end_ms
        return clone


def _retime_word_timestamps(
    word_timestamps: list,
    target_duration_ms: int,
    min_diff_ms: int = _TIMESTAMP_RESCALE_MIN_DIFF_MS,
    min_ratio: float = _TIMESTAMP_RESCALE_MIN_RATIO,
) -> list:
    """Rescale timestamps when TTS/ASR time axis drifts from the final media length."""
    if not word_timestamps or target_duration_ms <= 0:
        return word_timestamps

    source_end_ms = int(getattr(word_timestamps[-1], "end_ms", 0) or 0)
    if source_end_ms <= 0:
        return word_timestamps

    diff_ms = abs(target_duration_ms - source_end_ms)
    ratio = diff_ms / max(source_end_ms, 1)
    if diff_ms < min_diff_ms or ratio < min_ratio:
        return word_timestamps

    scale = target_duration_ms / source_end_ms
    retimed = []
    prev_end = 0
    for idx, item in enumerate(word_timestamps):
        start_raw = int(getattr(item, "start_ms", 0) or 0)
        end_raw = int(getattr(item, "end_ms", start_raw) or start_raw)
        new_start = max(0, int(round(start_raw * scale)))
        new_end = max(new_start, int(round(end_raw * scale)))
        if idx == len(word_timestamps) - 1:
            new_end = target_duration_ms
        if new_start < prev_end:
            new_start = prev_end
        if new_end < new_start:
            new_end = new_start
        retimed.append(_clone_word_timestamp(item, new_start, new_end))
        prev_end = new_end

    logger.info(
        "retimed subtitle timestamps: source=%dms target=%dms scale=%.4f words=%d",
        source_end_ms,
        target_duration_ms,
        scale,
        len(word_timestamps),
    )
    return retimed


_ASS_STYLE_COLORS: dict[str, tuple[str, str, int, int]] = {
    # (PrimaryColour BGR, OutlineColour BGR, Fontsize, MarginV in 1920px PlayResY safe zone)
    "military":  ("&H00FFFFFF", "&H00000000", 68, 220),
    "cute":      ("&H00C1B6FF", "&H00FFFFFF", 62, 260),
    "drama":     ("&H0000D7FF", "&H00000000", 76, 860),
    "minimal":   ("&H00FFFFFF", "&H00202020", 60, 220),
    "cinematic": ("&H00FFFFFF", "&H00000000", 62, 240),
    "danmaku":   ("&H00FFFFFF", "&H00000000", 54, 220),
}


def group_words_to_caption_items(
    word_timestamps: list,
    chars_per_line: int = 14,
) -> list[CaptionItem]:
    """Convert word-level timestamps into Simplified-Chinese CaptionItems (≤12–15 chars/line, punctuation-first)."""
    if not word_timestamps:
        return []

    max_line_chars = max(8, min(15, int(chars_per_line)))
    hard_break = set("。！？!?~")
    soft_break = set("，、：；,;:")

    items: list[CaptionItem] = []
    buf: list = []
    buf_len = 0

    def _flush() -> None:
        nonlocal buf, buf_len
        if not buf:
            return
        raw_text = "".join(str(getattr(w, "word", "") or "") for w in buf)
        text = re.sub(r"\s+", "", to_simplified_zh(raw_text)).strip()
        if text:
            start_ms = int(getattr(buf[0], "start_ms", 0) or 0)
            end_ms = int(getattr(buf[-1], "end_ms", start_ms) or start_ms)
            items.append(
                CaptionItem(
                    text=text,
                    start_sec=round(start_ms / 1000.0, 3),
                    end_sec=round(max(end_ms, start_ms + 80) / 1000.0, 3),
                )
            )
        buf = []
        buf_len = 0

    for wt in word_timestamps:
        word = re.sub(r"\s+", "", str(getattr(wt, "word", "") or ""))
        if not word:
            continue
        if buf:
            gap_ms = int(getattr(wt, "start_ms", 0) or 0) - int(getattr(buf[-1], "end_ms", 0) or 0)
            prev_word = str(getattr(buf[-1], "word", "") or "")
            prev_tail = prev_word[-1] if prev_word else ""
            if (
                gap_ms >= 450
                or prev_tail in hard_break
                or (prev_tail in soft_break and buf_len >= max(6, max_line_chars - 5))
                or (buf_len + len(word) > max_line_chars)
            ):
                _flush()
        buf.append(wt)
        buf_len += len(word)

    _flush()
    return items


def build_weighted_caption_items(
    narration: str,
    total_duration_sec: float,
    max_chars_per_line: int = 14,
) -> list[CaptionItem]:
    """Fallback when neither TTS nor Whisper provides timestamps: split by punctuation & weight time by char count."""
    cleaned = re.sub(r"\s+", "", to_simplified_zh(str(narration or "").strip()))
    if not cleaned:
        return []
    total_dur = max(0.5, float(total_duration_sec or 5.0))
    limit = max(8, min(15, int(max_chars_per_line)))
    punct = set("。！？!?；;，,、：:")

    chunks: list[str] = []
    buf = ""
    for ch in cleaned:
        buf += ch
        if ch in punct and len(buf) >= 5:
            piece = buf.strip("，,、：:；; ")
            if piece:
                chunks.append(piece)
            buf = ""
        elif len(buf) >= limit:
            piece = buf.strip("，,、：:；; ")
            if piece:
                chunks.append(piece)
            buf = ""
    if buf.strip():
        chunks.append(buf.strip())

    if not chunks:
        return []

    weights = [max(1, len(re.sub(r"[，。！？；：、,.!?;:\s]", "", c))) for c in chunks]
    total_weight = sum(weights)
    cursor = 0.0
    out: list[CaptionItem] = []
    for idx, (chunk, w) in enumerate(zip(chunks, weights)):
        dur = total_dur * (w / total_weight)
        end = total_dur if idx == len(chunks) - 1 else min(total_dur, cursor + dur)
        out.append(
            CaptionItem(
                text=chunk,
                start_sec=round(cursor, 3),
                end_sec=round(max(end, cursor + 0.1), 3),
            )
        )
        cursor = end
    return out


def build_ass_content(
    word_timestamps: list,
    chars_per_line: int = 14,
    style: str = "military",
    fontsize: int | None = None,
    outline_px: int = 4,
) -> str:
    """从 word-level 时间戳生成 ASS 字幕文件内容（含风格配色与安全区 MarginV）。"""
    font = _detect_ass_font()
    primary, outline, default_size, margin_v = _ASS_STYLE_COLORS.get(
        style, _ASS_STYLE_COLORS["military"]
    )
    fontsize = fontsize or default_size
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font},{fontsize},{primary},&H000000FF,{outline},&HA0000000,"
        f"-1,0,0,0,100,100,0,0,1,{outline_px},1,2,60,60,{margin_v},134\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    items = group_words_to_caption_items(word_timestamps, chars_per_line=chars_per_line)
    events: list[str] = []
    for item in items:
        start_ms = int(round(item.start_sec * 1000))
        end_ms_ext = int(round(item.end_sec * 1000)) + 120
        dialogue_text = r"{\fad(60,60)}" + to_simplified_zh(item.text)
        events.append(
            f"Dialogue: 0,{_ms_to_ass_time(start_ms)},{_ms_to_ass_time(end_ms_ext)},"
            f"Default,,0,0,0,,{dialogue_text}"
        )

    return header + "\n".join(events) + "\n"


async def burn_captions_from_word_timestamps(
    video_path: Path | str,
    output_path: Path | str,
    word_timestamps: list,
    chars_per_line: int = 14,
    style: str = "military",
) -> Path:
    """基于真实 word-level 时间戳烧录字幕（支持 ASS 优先、无 libass 时自动 Pillow overlay 兜底）。"""
    video_path = Path(video_path)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if not word_timestamps:
        logger.warning("burn_captions_from_word_timestamps: 无时间戳，跳过字幕")
        subprocess.run(["ffmpeg", "-y", "-i", str(video_path), "-c", "copy", str(output_path)], check=True)
        return output_path

    probed_duration_ms = _probe_media_duration_ms(video_path)
    timed_words = _retime_word_timestamps(word_timestamps, probed_duration_ms)

    if not _ffmpeg_has_filter("ass"):
        items = group_words_to_caption_items(timed_words, chars_per_line=chars_per_line)
        logger.info("ffmpeg ass filter unavailable; burning %d word-timed captions via Pillow overlay", len(items))
        return await _burn_captions_with_pillow_overlay(video_path, output_path, items, style=style)

    ass_content = build_ass_content(timed_words, chars_per_line=chars_per_line, style=style)

    ass_fd, ass_path = tempfile.mkstemp(suffix=".ass")
    try:
        with os.fdopen(ass_fd, "w", encoding="utf-8") as f:
            f.write(ass_content)

        ass_path_ffmpeg = ass_path.replace("\\", "/").replace(":", "\\:")
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video_path),
            "-vf", ass_filter(f"'{ass_path_ffmpeg}'"),
            *INTERMEDIATE_VIDEO_ARGS,
            "-c:a", "copy",
            str(output_path),
        ]

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()

        if proc.returncode != 0:
            raise RuntimeError(f"ASS subtitle burn failed: {stderr.decode()[-400:]}")

    finally:
        try:
            os.unlink(ass_path)
        except OSError:
            pass

    items_count = len(group_words_to_caption_items(timed_words, chars_per_line=chars_per_line))
    logger.info("ASS captions burned: %s [%d words -> %d lines]", output_path, len(timed_words), items_count)
    return output_path
