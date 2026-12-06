"""本地图像处理：真图主视觉、抠图、场景合成、特写裁切、Ken Burns 兜底。

这些步骤全部在本地完成、零 API 成本，且保证商品像素来自真实商品图。
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

log = logging.getLogger(__name__)

W, H = 1080, 1920
FPS = 30

_FLOOD_MARK = (255, 0, 255)


def _open_rgb(path: str | Path) -> Image.Image:
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        rgba = im.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return im.convert("RGB")


def _fit(im: Image.Image, max_w: int, max_h: int) -> Image.Image:
    im = im.copy()
    im.thumbnail((max_w, max_h), Image.LANCZOS)
    scale = min(max_w / im.width, max_h / im.height)
    if scale > 1:  # 小图放大，保证主体足够大
        im = im.resize((int(im.width * scale), int(im.height * scale)), Image.LANCZOS)
    return im


def make_hero_frame(src: str | Path, out: str | Path, product_ratio: float = 0.82,
                    max_height_ratio: float = 0.62, center_y_ratio: float = 0.44) -> str:
    """商品原图居中 + 同图高斯模糊铺满背景（竖版 9:16）。"""
    im = _open_rgb(src)
    bg = ImageOps.fit(im, (W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new("RGB", (W, H), (20, 20, 20)), 0.25)
    fg = _fit(im, int(W * product_ratio), int(H * max_height_ratio))
    bg.paste(fg, ((W - fg.width) // 2, int(H * center_y_ratio - fg.height / 2)))
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    bg.save(out, quality=95)
    return str(out)


def make_cta_frame(src: str | Path, out: str | Path) -> str:
    """下单卡：商品上移缩小，给价格标签和引导按钮留出下半屏。"""
    return make_hero_frame(src, out, product_ratio=0.72, max_height_ratio=0.42, center_y_ratio=0.38)


def make_detail_frame(src: str | Path, out: str | Path, crop_ratio: float = 0.6) -> str:
    """取商品图中心区域放大，铺满竖版画面，用于材质/做工特写。"""
    im = _open_rgb(src)
    cw, ch = int(im.width * crop_ratio), int(im.height * crop_ratio)
    left, top = (im.width - cw) // 2, (im.height - ch) // 2
    crop = im.crop((left, top, left + cw, top + ch))
    framed = ImageOps.fit(crop, (W, H), Image.LANCZOS)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    framed.save(out, quality=95)
    return str(out)


def border_whiteness(im: Image.Image, thresh: int = 235) -> float:
    """图片四边像素中接近纯白的比例，用于判断是否白底图。"""
    rgb = im.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    pts = [(x, 0) for x in range(0, w, 4)] + [(x, h - 1) for x in range(0, w, 4)]
    pts += [(0, y) for y in range(0, h, 4)] + [(w - 1, y) for y in range(0, h, 4)]
    white = sum(1 for p in pts if min(px[p]) >= thresh)
    return white / max(len(pts), 1)


def cutout(src: str | Path, out: str | Path) -> str | None:
    """抠出商品主体（RGBA PNG）。优先 rembg；否则仅对白底图做洪水填充去底。

    返回 None 表示无法可靠抠图（非白底且未安装 rembg），调用方应改用参考图生成模式。
    """
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    try:
        from rembg import remove  # type: ignore

        with open(src, "rb") as f:
            data = remove(f.read())
        Path(out).write_bytes(data)
        return str(out)
    except ImportError:
        pass
    except Exception as e:
        log.warning("[带货] rembg 抠图失败，回退白底去除: %s", e)

    im = _open_rgb(src)
    if border_whiteness(im) < 0.9:
        log.info("[带货] %s 非白底图且无 rembg，跳过抠图", Path(src).name)
        return None

    filled = im.copy()
    w, h = filled.size
    for corner in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        if filled.getpixel(corner) != _FLOOD_MARK:
            ImageDraw.floodfill(filled, corner, _FLOOD_MARK, thresh=40)
    diff = ImageChops.difference(filled, Image.new("RGB", filled.size, _FLOOD_MARK)).convert("L")
    # 先腐蚀 1~2px 去掉白边光晕，再轻微羽化
    alpha = diff.point(lambda v: 0 if v == 0 else 255).filter(ImageFilter.MinFilter(5))
    alpha = alpha.filter(ImageFilter.GaussianBlur(1.2))
    bbox = alpha.getbbox()
    if not bbox:
        return None
    rgba = im.convert("RGBA")
    rgba.putalpha(alpha)
    rgba.crop(bbox).save(out)
    return str(out)


def composite_on_scene(cutout_path: str | Path, scene_path: str | Path, out: str | Path,
                       width_ratio: float = 0.62) -> str:
    """把抠好的商品贴到 AI 场景图下半部中央，加柔和接触阴影。"""
    scene = ImageOps.fit(_open_rgb(scene_path), (W, H), Image.LANCZOS)
    prod = Image.open(cutout_path).convert("RGBA")
    prod = _fit(prod, int(W * width_ratio), int(H * 0.45))
    x = (W - prod.width) // 2
    y = int(H * 0.66 - prod.height)

    shadow = Image.new("L", (W, H), 0)
    sw, sh = int(prod.width * 0.9), max(int(prod.height * 0.08), 20)
    ImageDraw.Draw(shadow).ellipse(
        ((W - sw) // 2, y + prod.height - sh // 2, (W + sw) // 2, y + prod.height + sh // 2), fill=150,
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(25))
    scene = Image.composite(Image.new("RGB", (W, H), (0, 0, 0)), scene, shadow)
    scene.paste(prod, (x, y), prod)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    scene.save(out, quality=95)
    return str(out)


_KB_EXPR = {
    "push_in": ("min(zoom+0.0010,1.12)", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
    "pull_out": ("if(eq(on,0),1.12,max(zoom-0.0010,1.0))", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
    "pan_left": ("1.10", "(iw-iw/zoom)*(1-on/{n})", "ih/2-(ih/zoom/2)"),
    "pan_right": ("1.10", "(iw-iw/zoom)*on/{n}", "ih/2-(ih/zoom/2)"),
    "static": ("1.0", "0", "0"),
}


def ken_burns(frame: str | Path, out: str | Path, duration_sec: float, move: str = "push_in") -> str:
    """静帧 → 缓慢运镜视频（无 API 成本的兜底）。"""
    n = max(int(duration_sec * FPS), 1)
    z, x, y = _KB_EXPR.get(move, _KB_EXPR["push_in"])
    vf = (
        f"scale={W * 2}:{H * 2},"
        f"zoompan=z='{z}':x='{x.format(n=n)}':y='{y.format(n=n)}':d={n}:s={W}x{H}:fps={FPS},"
        "format=yuv420p"
    )
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(frame),
         "-vf", vf, "-t", f"{duration_sec:.3f}", "-r", str(FPS), "-an", "-c:v", "libx264", str(out)],
        check=True,
    )
    return str(out)
