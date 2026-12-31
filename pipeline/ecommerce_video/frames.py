"""本地图像处理：真图主视觉、抠图、场景合成、特写裁切、Ken Burns 兜底。

这些步骤全部在本地完成、零 API 成本，且保证商品像素来自真实商品图。
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

log = logging.getLogger(__name__)

W, H = 1080, 1920
FPS = 30

_FLOOD_MARK = (255, 0, 255)


SUBTITLE_TOP = 1560     # 字幕从这里往下；特写的商品底边不越过它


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


def _product_box(im: Image.Image) -> tuple[float, float, float, float] | None:
    """干净背景的商品图：返回商品外框（占整图的比例）。背景杂乱或商品贴边时返回 None。

    每一行的背景色由左右两边的像素推算，所以带渐变、有桌面分界线的棚拍图也能识别。
    """
    a = np.asarray(im.resize((240, 240), Image.BILINEAR).filter(ImageFilter.GaussianBlur(1)), dtype=np.float32)
    left, right = a[:, :4].mean(axis=1), a[:, -4:].mean(axis=1)
    if max(np.abs(np.diff(left, axis=0)).max(), np.abs(np.diff(right, axis=0)).max()) > 14:
        return None
    if np.abs(left - right).max() > 40:
        return None
    t = np.linspace(0, 1, 240, dtype=np.float32)[None, :, None]
    backdrop = left[:, None] * (1 - t) + right[:, None] * t
    diff = np.abs(a - backdrop).max(axis=2) > 12
    mask = Image.fromarray(diff.astype(np.uint8) * 255).filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    box = mask.getbbox()
    if not box or min(box[0], box[1], 240 - box[2], 240 - box[3]) < 3:
        return None
    if (box[2] - box[0]) * (box[3] - box[1]) < 240 * 240 * 0.03:
        return None
    return box[0] / 240, box[1] / 240, box[2] / 240, box[3] / 240


def _place(im: Image.Image, scale: float, ox: int, oy: int, feather: int = 90) -> Image.Image:
    """照片按 scale 放到竖版画布的 (ox, oy)；没盖到的地方由照片边缘的颜色柔和延伸，看不出接缝。"""
    im = im.resize((max(round(im.width * scale), 1), max(round(im.height * scale), 1)), Image.LANCZOS)
    a = np.asarray(im)
    xs, ys = np.arange(W) - ox, np.arange(H) - oy
    photo = Image.fromarray(a[np.clip(ys, 0, im.height - 1)][:, np.clip(xs, 0, im.width - 1)])

    def ramp(pos: np.ndarray, size: int, full: int) -> np.ndarray:
        r = np.ones(full, dtype=np.float32)
        if pos[0] < 0:
            r = np.minimum(r, np.clip(pos / feather, 0, 1))
        if pos[-1] > size - 1:
            r = np.minimum(r, np.clip((size - 1 - pos) / feather, 0, 1))
        return r

    alpha = ramp(ys, im.height, H)[:, None] * ramp(xs, im.width, W)[None, :]
    if alpha.min() >= 1:
        return photo
    mask = Image.fromarray((alpha * 255).astype(np.uint8))
    return Image.composite(photo, photo.filter(ImageFilter.GaussianBlur(45)), mask)


def _vertical(src: str | Path, out: str | Path, *, width: float, height: float, center_y: float,
              photo_height: float) -> str:
    im = _open_rgb(src)
    box = _product_box(im)
    if box:
        x1, y1, x2, y2 = box
        # 照片左右最多各裁掉一成，外框识别偏小时也不至于切到商品
        scale = min(W * width / ((x2 - x1) * im.width), H * height / ((y2 - y1) * im.height), W * 1.25 / im.width)
        ox = W / 2 - (x1 + x2) / 2 * im.width * scale
        oy = H * center_y - (y1 + y2) / 2 * im.height * scale
        if im.width * scale >= W:
            ox = min(max(ox, W - im.width * scale), 0)
        if im.height * scale >= H and photo_height >= 1:
            oy = min(max(oy, H - im.height * scale), 0)
    else:  # 分不清商品在哪：整张照片都保留，不裁
        scale = min(W / im.width, H * photo_height / im.height)
        ox = (W - im.width * scale) / 2
        oy = max(H * center_y - im.height * scale / 2, 0)
        oy = min(oy, max(H - im.height * scale, 0))
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    _place(im, scale, round(ox), round(oy)).save(out, quality=95)
    return str(out)


def make_hero_frame(src: str | Path, out: str | Path) -> str:
    """主视觉：商品照片铺满竖版 9:16，商品完整、居中、尽量大。"""
    return _vertical(src, out, width=0.84, height=0.70, center_y=0.47, photo_height=1.0)


def make_cta_frame(src: str | Path, out: str | Path) -> str:
    """下单卡：商品上移缩小，给价格标签和引导按钮留出下半屏（电商流程的价格标签从约 1130 开始）。"""
    return _vertical(src, out, width=0.72, height=0.42, center_y=0.34, photo_height=0.48)


def make_detail_frame(src: str | Path, out: str | Path, crop_ratio: float = 0.6,
                      product_box: list[float] | None = None) -> str:
    """放大商品，用于材质/做工特写。认得出商品时底边停在字幕上方，字幕不压包装上的字；认不出就取中心区域。

    product_box 是识图给出的商品范围，背景有渐变、程序自己认不出时用它。
    """
    im = _open_rgb(src)
    box = _product_box(im)
    if not box and product_box and 0.05 < (product_box[2] - product_box[0]) * (product_box[3] - product_box[1]) < 0.9:
        box = tuple(product_box)
    if box:
        x1, y1, x2, y2 = box
        scale = W * 0.88 / ((x2 - x1) * im.width)
        height = (y2 - y1) * im.height * scale
        top = min(SUBTITLE_TOP - height, (SUBTITLE_TOP - height) / 2)   # 矮的商品居中，高的只裁顶部
        ox, oy = W / 2 - (x1 + x2) / 2 * im.width * scale, top - y1 * im.height * scale
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        _place(im, scale, round(ox), round(oy)).save(out, quality=95)
        return str(out)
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
        log.warning("[电商] rembg 抠图失败，回退白底去除: %s", e)

    im = _open_rgb(src)
    if border_whiteness(im) < 0.9:
        log.info("[电商] %s 非白底图且无 rembg，跳过抠图", Path(src).name)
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
