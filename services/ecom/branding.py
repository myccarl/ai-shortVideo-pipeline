"""Apply a brand kit to a finished e-commerce video: logo watermark + optional end card.

Runs after ``pipeline/ecommerce_video`` has produced ``final.mp4`` and never touches it: the
branded copy is written next to it (``final_branded.mp4`` / ``cover_branded.jpg``), so the
pipeline's resume logic and the original stay as they were, and re-branding is free (local
ffmpeg only, no model calls).
"""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw

log = logging.getLogger(__name__)

MARGIN = 0.04  # of the frame width


def _hex(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _font(size: int):
    from pipeline.ecommerce_video.assemble import _font as pipeline_font

    return pipeline_font(size)


def probe(video: str) -> dict:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", video],
        capture_output=True, text=True, check=True,
    )
    info = json.loads(proc.stdout)
    v = next(s for s in info["streams"] if s.get("codec_type") == "video")
    num, den = (v.get("r_frame_rate") or "30/1").split("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 30.0
    return {
        "width": int(v["width"]),
        "height": int(v["height"]),
        "fps": round(fps, 3) if 1 <= fps <= 120 else 30.0,
        "has_audio": any(s.get("codec_type") == "audio" for s in info["streams"]),
    }


def logo_layer(kit: dict, width: int) -> Image.Image | None:
    """The logo scaled to the kit's share of the frame width, with its opacity applied."""
    if not kit.get("logo_path"):
        return None
    logo = Image.open(kit["logo_path"]).convert("RGBA")
    w = max(16, int(width * float(kit.get("logo_scale", 0.18))))
    h = max(1, int(logo.height * w / logo.width))
    logo = logo.resize((w, h), Image.LANCZOS)
    opacity = float(kit.get("logo_opacity", 0.9))
    if opacity < 1:
        alpha = logo.getchannel("A").point(lambda a: int(a * opacity))
        logo.putalpha(alpha)
    return logo


def logo_xy(kit: dict, frame: tuple[int, int], logo: tuple[int, int]) -> tuple[int, int]:
    (W, H), (w, h) = frame, logo
    m = int(W * MARGIN)
    pos = kit.get("logo_position", "top_right")
    x = m if pos.endswith("left") else W - w - m
    # keep clear of the platform's top bar / bottom caption area
    y = int(H * 0.06) if pos.startswith("top") else H - h - int(H * 0.16)
    return x, y


def render_end_card(kit: dict, size: tuple[int, int], out: Path) -> str:
    W, H = size
    card = Image.new("RGB", (W, H), _hex(kit.get("color") or "#111111"))
    draw = ImageDraw.Draw(card)
    r, g, b = _hex(kit.get("color") or "#111111")
    ink = (20, 20, 20) if (0.299 * r + 0.587 * g + 0.114 * b) > 160 else (255, 255, 255)
    cy = H // 2
    if kit.get("logo_path"):
        logo = Image.open(kit["logo_path"]).convert("RGBA")
        w = int(W * 0.42)
        h = int(logo.height * w / logo.width)
        if h > H * 0.3:
            h = int(H * 0.3)
            w = int(logo.width * h / logo.height)
        logo = logo.resize((w, h), Image.LANCZOS)
        card.paste(logo, ((W - w) // 2, cy - h // 2 - int(H * 0.04)), logo)
        cy = cy + h // 2 + int(H * 0.04)
    text = kit.get("slogan") or (kit.get("name") if not kit.get("logo_path") else "")
    if text:
        font = _font(max(24, W // 16))
        left, top, right, _bottom = draw.textbbox((0, 0), text, font=font)
        draw.text(((W - (right - left)) // 2 - left, cy + int(H * 0.02) - top), text, font=font, fill=ink)
    card.save(out)
    return str(out)


def brand_cover(cover: str, kit: dict, out: Path) -> str:
    img = Image.open(cover).convert("RGBA")
    logo = logo_layer(kit, img.width)
    if logo is not None:
        img.alpha_composite(logo, logo_xy(kit, img.size, logo.size))
    img.convert("RGB").save(out, quality=92)
    return str(out)


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg 失败：{proc.stderr[-400:]}")


def brand_video(video: str, kit: dict, out: Path, *, logo_file: Path | None = None, end_file: Path | None = None) -> str:
    """Logo over the whole video, then the end card (with silence if the video has sound)."""
    info = probe(video)
    W, H, fps, has_audio = info["width"], info["height"], info["fps"], info["has_audio"]
    logo = Image.open(logo_file).convert("RGBA") if logo_file else logo_layer(kit, W)
    if logo is None and not kit.get("end_card"):
        raise ValueError("品牌包里没有 logo 也没开片尾，没什么可套用的")
    work = out.parent / "brand"
    work.mkdir(parents=True, exist_ok=True)

    inputs: list[str] = ["-i", video]
    norm = f"fps={fps},setsar=1,format=yuv420p"
    if logo is not None:
        logo_png = work / "logo_layer.png"
        logo.save(logo_png)
        x, y = logo_xy(kit, (W, H), logo.size)
        inputs += ["-i", str(logo_png)]
        filters = [f"[0:v][1:v]overlay={x}:{y}:format=auto,{norm}[mv]"]
    else:
        filters = [f"[0:v]{norm}[mv]"]

    if kit.get("end_card"):
        sec = f"{float(kit.get('end_card_sec', 2.0)):.2f}"
        card_png = str(end_file) if end_file else render_end_card(kit, (W, H), work / "end_card.png")
        card_idx = inputs.count("-i")
        inputs += ["-loop", "1", "-framerate", f"{fps}", "-t", sec, "-i", card_png]
        filters.append(f"[{card_idx}:v]scale={W}:{H},{norm}[card]")
        if has_audio:
            silence_idx = card_idx + 1
            inputs += ["-f", "lavfi", "-t", sec, "-i", "anullsrc=r=44100:cl=stereo"]
            filters.append("[0:a]aresample=44100,aformat=channel_layouts=stereo[a0]")
            filters.append(f"[mv][a0][card][{silence_idx}:a]concat=n=2:v=1:a=1[vout][aout]")
            maps = ["-map", "[vout]", "-map", "[aout]"]
        else:
            filters.append("[mv][card]concat=n=2:v=1:a=0[vout]")
            maps = ["-map", "[vout]"]
    else:
        maps = ["-map", "[mv]"] + (["-map", "0:a"] if has_audio else [])

    cmd = ["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(filters), *maps,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
           "-movflags", "+faststart"]
    if has_audio:
        cmd += ["-c:a", "aac", "-b:a", "160k"]
    cmd.append(str(out))
    _run(cmd)
    log.info("[品牌包] %s → %s", Path(video).name, out.name)
    return str(out)


def render_preview(kit: dict, out: Path, size: tuple[int, int] = (540, 960)) -> str:
    """A still for the brand-kit page: grey frame with the logo where it will sit + the end card."""
    W, H = size
    frame = Image.new("RGBA", (W, H), (200, 204, 210, 255))
    draw = ImageDraw.Draw(frame)
    font = _font(28)
    left, top, right, bottom = draw.textbbox((0, 0), "成片画面", font=font)
    draw.text(((W - (right - left)) // 2 - left, (H - (bottom - top)) // 2 - top), "成片画面", font=font, fill=(110, 110, 120))
    logo = logo_layer(kit, W)
    if logo is not None:
        frame.alpha_composite(logo, logo_xy(kit, (W, H), logo.size))
    card_path = out.with_name(out.stem + "_card.png")
    render_end_card(kit, (W, H), card_path)
    sheet = Image.new("RGB", (W * 2 + 24, H), (255, 255, 255))
    sheet.paste(frame.convert("RGB"), (0, 0))
    if kit.get("end_card"):
        sheet.paste(Image.open(card_path), (W + 24, 0))
    else:
        ImageDraw.Draw(sheet).text((W + 24 + W // 2 - 60, H // 2), "（不加片尾）", font=_font(26), fill=(150, 150, 150))
    card_path.unlink(missing_ok=True)
    sheet.save(out)
    return str(out)
