"""后期合成：贴纸/价格/引导叠加 → 按口播时长对齐镜头 → 拼接 → 人声 + BGM 闪避 → 字幕 → 封面。

贴纸用 PIL 渲染成透明 PNG 再叠加，避免 drawtext 在 Windows/Linux 上的字体路径与转义问题，
也让「文字只在后期出现、不让 AI 画字」这条原则得到保证。
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from layers.L4_audio.voiceover import WordTimestamp
from layers.L5_postprod.captions import _ms_to_ass_time, build_ass_content
from pipeline.ecommerce_video.guidance import Mode
from pipeline.ecommerce_video.frames import FPS, H, W
from pipeline.ecommerce_video.models import ProductInput, ProductScript, Shot
from pipeline.ecommerce_video.receipt import digest, overlay_copy, price_label
from pipeline.ecommerce_video.subtitles import (
    FONT_PX, GLYPH_RATIO, OUTLINE_PX, TAIL_MS, Line, font_px, hold_until_next, split_lines,
)

log = logging.getLogger(__name__)

SHOT_GAP_SEC = 0.2      # 镜头间口播留白
TAIL_HOLD_SEC = 1.0     # 结尾下单卡多停留
BGM_VOLUME = 0.22

_FONT_CANDIDATES = [
    # macOS（电商新管线补上，原管线只有 Windows/Linux 路径）
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
]


def _font(size: int) -> ImageFont.FreeTypeFont:
    for p in _FONT_CANDIDATES:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    log.warning("[电商] 未找到中文字体，贴纸可能显示为方块")
    return ImageFont.load_default()


def _ffmpeg_has_ass() -> bool:
    from layers.L5_postprod.captions import _ffmpeg_has_filter

    return bool(_ffmpeg_has_filter("ass"))


def _run(cmd: list[str], cwd: Path | None = None) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg 失败: {' '.join(cmd[:6])}... {proc.stderr[-600:]}")


# ── 贴纸 ───────────────────────────────────────────────────────────
def _pill(draw: ImageDraw.ImageDraw, text: str, cy: int, size: int, fill, color, pad=(44, 22)) -> None:
    font = _font(size)
    l, t, r, b = draw.textbbox((0, 0), text, font=font)
    tw, th = r - l, b - t
    x0 = (W - tw) // 2 - pad[0]
    y0 = cy - th // 2 - pad[1]
    draw.rounded_rectangle((x0, y0, x0 + tw + pad[0] * 2, y0 + th + pad[1] * 2), radius=(th + pad[1] * 2) // 2, fill=fill)
    draw.text(((W - tw) // 2 - l, cy - th // 2 - t), text, font=font, fill=color)


def _title(draw: ImageDraw.ImageDraw, text: str, cy: int, size: int) -> None:
    font = _font(size)
    l, t, r, b = draw.textbbox((0, 0), text, font=font, stroke_width=8)
    x = (W - (r - l)) // 2 - l
    draw.text((x, cy - (b - t) // 2 - t), text, font=font, fill=(255, 230, 0),
              stroke_width=8, stroke_fill=(20, 20, 20))


def render_overlay(shot: Shot, script: ProductScript, product: ProductInput, out: Path, is_first: bool,
                   *, mode: Mode = "commerce", receipt: dict | None = None) -> str:
    labels = overlay_copy(first=is_first, hook_title=script.hook_title if is_first else "", shot_type=shot.type,
                          onscreen_text=shot.onscreen_text, price=product.price,
                          price_note=product.price_note if product.price else "", cta_text=product.cta_text, mode=mode)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if labels["title"]:
        _title(d, labels["title"], 300, 96)
    elif labels["sticker"]:
        _pill(d, labels["sticker"], 300, 64, (255, 45, 85, 235), (255, 255, 255))
    if labels["price"]:
        _pill(d, price_label(labels), 1215, 92, (255, 230, 0, 245), (230, 20, 40), pad=(56, 26))
    if labels["cta"]:
        _pill(d, labels["cta"], 1345, 60, (230, 20, 40, 240), (255, 255, 255))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    if receipt is not None:
        receipt.update(labels)
    return str(out)


# ── 时间轴 ─────────────────────────────────────────────────────────
def plan_timeline(shots: list[Shot]) -> list[tuple[float, float]]:
    """返回每镜 (开始秒, 时长秒)。时长 = 口播 + 留白，最后一镜额外停留。"""
    t = 0.0
    out = []
    for i, s in enumerate(shots):
        dur = max(s.audio_duration_ms / 1000, 1.2) + SHOT_GAP_SEC
        if i == len(shots) - 1:
            dur += TAIL_HOLD_SEC
        out.append((round(t, 3), round(dur, 3)))
        t += dur
    return out


def fit_clip(clip: str, overlay_png: str, dur: float, out: Path) -> str:
    """统一 1080x1920@30fps，按时长裁切（不足则定格补齐），叠加贴纸。"""
    fc = (
        f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},setsar=1,"
        f"tpad=stop_mode=clone:stop_duration={dur:.3f}[b];"
        f"[b][1:v]overlay=0:0,trim=duration={dur:.3f},setpts=PTS-STARTPTS,format=yuv420p[v]"
    )
    _run(["ffmpeg", "-y", "-loglevel", "error", "-i", clip, "-loop", "1", "-i", overlay_png,
          "-filter_complex", fc, "-map", "[v]", "-an", "-t", f"{dur:.3f}",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(FPS), str(out)])
    return str(out)


def concat_video(parts: list[str], out: Path) -> str:
    lst = out.with_suffix(".txt")
    lst.write_text("".join(f"file '{Path(p).resolve().as_posix()}'\n" for p in parts), encoding="utf-8")
    _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)])
    return str(out)


def build_voice_track(shots: list[Shot], timeline: list[tuple[float, float]], total: float, out: Path) -> str:
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    chains = []
    for i, s in enumerate(shots):
        cmd += ["-i", s.audio_path]
        ms = int(timeline[i][0] * 1000)
        chains.append(f"[{i}:a]aresample=44100,adelay={ms}|{ms}[a{i}]")
    mix_in = "".join(f"[a{i}]" for i in range(len(shots)))
    fc = ";".join(chains) + f";{mix_in}amix=inputs={len(shots)}:normalize=0,apad,atrim=0:{total:.3f}[vo]"
    _run(cmd + ["-filter_complex", fc, "-map", "[vo]", "-ac", "2", str(out)])
    return str(out)


def mux_audio(video: str, voice: str, bgm: str | None, total: float, out: Path) -> str:
    if bgm and Path(bgm).is_file():
        fade_st = max(total - 1.5, 0)
        fc = (
            "[1:a]asplit=2[vo][sc];"
            f"[2:a]volume={BGM_VOLUME},afade=t=out:st={fade_st:.2f}:d=1.5[bg];"
            "[bg][sc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=350[duck];"
            "[vo][duck]amix=inputs=2:normalize=0[a]"
        )
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-i", voice,
               "-stream_loop", "-1", "-i", bgm, "-filter_complex", fc, "-map", "0:v", "-map", "[a]"]
    else:
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-i", voice, "-map", "0:v", "-map", "1:a"]
    _run(cmd + ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}", str(out)])
    return str(out)


def subtitle_lines(shots: list[Shot], timeline: list[tuple[float, float]]) -> list[list[Line]]:
    """每镜一组、已平移到全片时间轴的字幕行；一行不会跨镜头。"""
    return [split_lines(s.narration, s.word_timestamps, int(start * 1000)) for s, (start, _) in zip(shots, timeline)]


def build_subtitles(lines: list[Line]) -> str:
    header, events = "", []
    for line in hold_until_next(lines):
        # 一次只交一行，不让通用字幕函数再按字数切；它会给结尾再加 TAIL_MS，这里先减掉
        word = WordTimestamp(word=line.text, start_ms=line.start_ms, end_ms=line.end_ms - TAIL_MS)
        head, _, body = build_ass_content([word], fontsize=FONT_PX, outline_px=OUTLINE_PX).partition("\nDialogue:")
        header = header or head + "\n"
        fields = body.strip("\n").split(",", 9)
        fields[1], fields[2] = _ms_to_ass_time(line.start_ms), _ms_to_ass_time(line.end_ms)
        if font_px(line.text) < FONT_PX:
            fields[9] = f"{{\\fs{font_px(line.text)}}}" + fields[9]
        events.append("Dialogue:" + ",".join(fields))
    return header + "\n".join(events) + "\n" if events else ""


def burn_subtitles(video: str, lines: list[Line], out: Path) -> str:
    content = build_subtitles(lines)
    if not content:
        log.warning("[电商] 无字级时间戳，跳过字幕")
        _run(["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-c", "copy", str(out)])
        return str(out)
    if not _ffmpeg_has_ass():
        # 电商新管线：ffmpeg 没带 libass（如 Homebrew 默认版）时，复用主管线的 Pillow 字幕兜底
        from layers.L5_postprod.captions import CaptionItem, _burn_captions_with_pillow_overlay

        items = [CaptionItem(text=x.text, start_sec=x.start_ms / 1000, end_sec=x.end_ms / 1000)
                 for x in hold_until_next(lines)]
        log.info("[电商] ffmpeg 无 ass 滤镜，改用 Pillow 烧录 %d 行", len(items))
        size = min((font_px(x.text, GLYPH_RATIO) for x in items), default=FONT_PX)
        asyncio.run(_burn_captions_with_pillow_overlay(Path(video), Path(out), items, font_size=round(size * GLYPH_RATIO)))
        return str(out)
    # ass 滤镜对 Windows 盘符路径转义很脆弱：字幕文件写到视频同目录，用相对文件名 + cwd 调用
    ass = Path(video).resolve().parent / "subtitles.ass"
    ass.write_text(content, encoding="utf-8")
    _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(Path(video).resolve()), "-vf", f"ass={ass.name}",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "copy", str(Path(out).resolve())],
         cwd=ass.parent)
    return str(out)


def make_cover(frame: str, overlay_png: str, out: Path) -> str:
    base = Image.open(frame).convert("RGBA").resize((W, H))
    base.alpha_composite(Image.open(overlay_png).convert("RGBA"))
    base.convert("RGB").save(out, quality=92)
    return str(out)


async def assemble(script: ProductScript, product: ProductInput, work_dir: Path, bgm: str | None = None) -> dict:
    return await asyncio.to_thread(_assemble_sync, script, product, work_dir, bgm)


def _assemble_sync(script: ProductScript, product: ProductInput, work_dir: Path, bgm: str | None) -> dict:
    shots = script.shots
    post = work_dir / "post"
    post.mkdir(parents=True, exist_ok=True)
    timeline = plan_timeline(shots)
    total = round(sum(d for _, d in timeline), 3)

    # Bind provenance at composition, not by hashing whatever files happen to
    # remain when a customer later imports the final. Check inputs again at end.
    records = []
    sources = {}

    def remember(path):
        if path not in sources:
            sources[path] = digest(path)
        return sources[path]

    subtitles = subtitle_lines(shots, timeline)
    parts, overlays = [], []
    for i, (s, (_, dur)) in enumerate(zip(shots, timeline)):
        media = {"clip": remember(s.clip_path), "frame": remember(s.frame_path),
                 "audio": remember(s.audio_path)}
        if s.voice_receipt and s.voice_receipt.get("audio_sha256") != media["audio"]:
            raise ValueError(f"镜头 {s.index} 的干声与配音记录不符")
        labels = {}
        ov = render_overlay(s, script, product, post / f"overlay{i:02d}.png", is_first=(i == 0),
                            receipt=labels)
        media["overlay"] = remember(ov)
        overlays.append(ov)
        parts.append(fit_clip(s.clip_path, ov, dur, post / f"part{i:02d}.mp4"))
        media["part"] = remember(parts[-1])
        records.append({
            "index": s.index, "media": media, "labels": labels, "voice": s.voice_receipt,
            "subtitle_text": "".join(x.text for x in subtitles[i]),
            "clip_receipt": s.clip_receipt, "frame_regenerated": s.frame_regenerated,
        })

    silent = concat_video(parts, post / "video_silent.mp4")
    voice = build_voice_track(shots, timeline, total, post / "voice.wav")
    tracks = {"voice_track": remember(voice)}
    if bgm and Path(bgm).is_file():
        tracks["bgm"] = remember(bgm)
    mixed = mux_audio(silent, voice, bgm, total, post / "video_mixed.mp4")
    final = burn_subtitles(mixed, [x for group in subtitles for x in group], work_dir / "final.mp4")
    cover = make_cover(shots[0].frame_path, overlays[0], work_dir / "cover.jpg")
    if (post / "subtitles.ass").is_file() and any(s.word_timestamps for s in shots) and _ffmpeg_has_ass():
        tracks["subtitles"] = remember(post / "subtitles.ass")
    if any(digest(path) != sha for path, sha in sources.items()):
        raise ValueError("合成期间有素材发生变化，请核对后再续跑")
    receipt = {"version": 1, "original_sha256": digest(final), "cover_sha256": digest(cover),
               "tracks": tracks, "shots": records}
    log.info("[电商] 成片: %s (%.1fs)", final, total)
    return {"video": final, "cover": cover, "duration_sec": total,
            "render_evidence": receipt,
            "timeline": [{"shot": s.index, "start": st, "duration": d} for s, (st, d) in zip(shots, timeline)]}
