"""素材体检：识别图里的角标 / 贴纸 / 文字并抹掉，定位商品与部位，小图放大、裁竖屏。

为什么需要：电商图常把品牌角标、「加绒加厚」之类的促销贴纸直接印在图上。
这些图直接喂给 AI 生成，会把贴纸和乱码文字一起复刻出来（可灵官方文档也明确提醒）。

坐标约定：分析结果里的框都是 0~1 的相对坐标 [x1, y1, x2, y2]，与图片分辨率无关。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps
from scipy.ndimage import binary_dilation, gaussian_filter

from core.parsers import parse_json_object
from integrations.llm_client import call_glm4v

log = logging.getLogger(__name__)

W, H = 1080, 1920
IMAGE_KINDS = ("white_bg", "flat_lay", "worn", "lifestyle", "detail", "poster")
# 服装常用部位（剧本里 part 字段只能用这些）
GARMENT_PARTS = ("waist", "pocket", "hem", "logo", "fabric", "collar", "cuff", "zipper", "shoes")

_ANALYZE_PROMPT = """\
这是一张电商商品图。请只输出 JSON，坐标全部用 0~1 的相对值 [x1,y1,x2,y2]（左上为原点）：
{
  "kind": "white_bg | flat_lay | worn | lifestyle | detail | poster 之一（worn=模特穿着；poster=大量文字的海报图）",
  "product": "图中主推商品是什么（≤12字）",
  "product_box": [x1,y1,x2,y2]  主推商品的范围（服装就框住这件衣物，不含无关的人体部位和道具）,
  "overlays": [[x1,y1,x2,y2], ...]  后期叠加在图上的元素：品牌角标、水印、促销贴纸、文字标签、价格牌；商品本身印的 logo 不算,
  "parts": {"waist": [..], "pocket": [..], "hem": [..], "logo": [..], "fabric": [..], ...}  能看清的商品部位，看不到的不要写,
  "notes": "60 字内客观描述：颜色、材质质感、版型、场景"
}"""


@dataclass
class ImageAnalysis:
    kind: str = "lifestyle"
    product: str = ""
    product_box: list[float] = field(default_factory=lambda: [0.0, 0.0, 1.0, 1.0])
    overlays: list[list[float]] = field(default_factory=list)
    parts: dict[str, list[float]] = field(default_factory=dict)
    notes: str = ""
    manual_overlays: list[list[float]] = field(default_factory=list)

    @property
    def all_overlays(self) -> list[list[float]]:
        return [*self.overlays, *self.manual_overlays]

    def to_dict(self) -> dict:
        return asdict(self)


def _box(v) -> list[float] | None:
    try:
        x1, y1, x2, y2 = (float(t) for t in v)
    except (TypeError, ValueError):
        return None
    # 兼容模型偶尔给出 0~1000 的坐标
    if max(x1, y1, x2, y2) > 1.5:
        x1, y1, x2, y2 = (t / 1000 for t in (x1, y1, x2, y2))
    x1, x2 = sorted((max(0.0, min(1.0, x1)), max(0.0, min(1.0, x2))))
    y1, y2 = sorted((max(0.0, min(1.0, y1)), max(0.0, min(1.0, y2))))
    if x2 - x1 < 0.01 or y2 - y1 < 0.01:
        return None
    return [round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)]


def parse_analysis(raw: str) -> ImageAnalysis:
    data = parse_json_object(raw) or {}
    kind = str(data.get("kind") or "lifestyle").strip()
    parts = {}
    for k, v in (data.get("parts") or {}).items():
        b = _box(v)
        if b and str(k) in GARMENT_PARTS:
            parts[str(k)] = b
    return ImageAnalysis(
        kind=kind if kind in IMAGE_KINDS else "lifestyle",
        product=str(data.get("product") or "")[:20],
        product_box=_box(data.get("product_box")) or [0.0, 0.0, 1.0, 1.0],
        overlays=[b for b in (_box(o) for o in (data.get("overlays") or [])) if b],
        parts=parts,
        notes=str(data.get("notes") or "")[:120],
    )


async def analyze_image(path: str) -> ImageAnalysis:
    """视觉模型体检一张图。失败不阻断：返回「整图即商品、无叠加物」的保守结果。"""
    try:
        raw = await asyncio.to_thread(call_glm4v, path, _ANALYZE_PROMPT)
    except Exception as e:  # noqa: BLE001
        log.warning("[电商] 素材体检失败 %s: %s", path, e)
        return ImageAnalysis()
    return parse_analysis(raw)


def _px(box: list[float], w: int, h: int) -> tuple[int, int, int, int]:
    return int(box[0] * w), int(box[1] * h), int(round(box[2] * w)), int(round(box[3] * h))


def remove_overlays(src: str | Path, boxes: list[list[float]], out: str | Path, pad: float = 0.012) -> str:
    """把叠加元素抹掉：用周围像素做多尺度归一化卷积填充，再叠一点颗粒，避免出现一块糊斑。

    适合背景本身是虚化/纹理的电商实拍图；对压在商品主体上的大面积贴纸效果有限（会在报告里提示）。
    """
    im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    if not boxes:
        im.save(out, quality=95)
        return str(out)
    arr = np.asarray(im).astype(np.float64)
    h, w = arr.shape[:2]
    mask = np.zeros((h, w), dtype=bool)
    for b in boxes:
        x1, y1, x2, y2 = _px([b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad], w, h)
        mask[max(0, y1):min(h, y2), max(0, x1):min(w, x2)] = True
    mask = binary_dilation(mask, iterations=2)

    valid = (~mask).astype(np.float64)
    filled = arr.copy()
    # 由大到小的半径：先用大范围平均把洞填满，再用小半径恢复局部色彩
    for sigma in (48, 24, 12, 6):
        num = np.stack([gaussian_filter(arr[..., c] * valid, sigma) for c in range(3)], axis=-1)
        den = gaussian_filter(valid, sigma)[..., None]
        est = num / np.maximum(den, 1e-6)
        ok = den[..., 0] > 0.02
        sel = mask & ok
        filled[sel] = est[sel]
    # 纹理：从洞旁边（左侧优先，不够就右侧）借一块同尺寸区域的高频细节叠上去，避免填出一块平滑的灰斑
    detail = arr - np.stack([gaussian_filter(arr[..., c], 6) for c in range(3)], axis=-1)
    for b in boxes:
        x1, y1, x2, y2 = _px([b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad], w, h)
        x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
        bw = x2 - x1
        for sx in (x1 - bw, x2):  # 左邻 / 右邻
            if 0 <= sx and sx + bw <= w and not mask[y1:y2, sx:sx + bw].any():
                region = mask[y1:y2, x1:x2]
                patch = detail[y1:y2, sx:sx + bw]
                filled[y1:y2, x1:x2][region] += patch[region]
                break
        else:
            rng = np.random.default_rng(0)
            sel = mask[y1:y2, x1:x2]
            filled[y1:y2, x1:x2][sel] += rng.normal(0, 3.0, size=(int(sel.sum()), 3))
    # 边缘羽化
    soft = gaussian_filter(mask.astype(np.float64), 2.0)[..., None]
    result = arr * (1 - soft) + filled * soft
    Image.fromarray(np.clip(result, 0, 255).astype(np.uint8)).save(out, quality=95)
    return str(out)


def upscale_for_video(im: Image.Image, min_side: int = 1280) -> Image.Image:
    """小图高质量放大 + 轻锐化（770px 的电商图直接拉到竖屏会很糊）。"""
    s = min(im.size)
    if s >= min_side:
        return im
    k = min_side / s
    big = im.resize((int(im.width * k), int(im.height * k)), Image.LANCZOS)
    return big.filter(ImageFilter.UnsharpMask(radius=2, percent=80, threshold=2))


def crop_around(im: Image.Image, box: list[float], aspect: float = W / H, pad: float = 0.06) -> Image.Image:
    """以 box 为中心裁出指定比例的最大可用区域（box 放不下时以 box 中心为准）。"""
    w, h = im.size
    x1, y1, x2, y2 = _px(box, w, h)
    bw, bh = (x2 - x1) * (1 + 2 * pad), (y2 - y1) * (1 + 2 * pad)
    # 至少包住 box，并满足比例
    cw = max(bw, bh * aspect)
    ch = cw / aspect
    if ch > h:
        ch, cw = h, h * aspect
    if cw > w:
        cw, ch = w, w / aspect
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    left = int(max(0, min(w - cw, cx - cw / 2)))
    top = int(max(0, min(h - ch, cy - ch / 2)))
    return im.crop((left, top, left + int(cw), top + int(ch)))


def vertical_frame(src: str | Path, box: list[float], out: str | Path) -> str:
    """9:16 竖屏满版画面：以商品为中心裁切，放大到 1080x1920。原图比例不够竖时，上下用同图虚化补齐。"""
    im = upscale_for_video(ImageOps.exif_transpose(Image.open(src)).convert("RGB"))
    crop = crop_around(im, box)
    if crop.width / crop.height > W / H * 1.02:  # 仍然偏宽：补虚化背景
        bg = ImageOps.fit(crop, (W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(36))
        fg = crop.copy()
        fg.thumbnail((W, H), Image.LANCZOS)
        bg.paste(fg, ((W - fg.width) // 2, (H - fg.height) // 2))
        frame = bg
    else:
        frame = ImageOps.fit(crop, (W, H), Image.LANCZOS)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    frame.save(out, quality=95)
    return str(out)


def part_frame(src: str | Path, part_box: list[float], out: str | Path, zoom_pad: float = 0.35) -> str:
    """部位特写：围绕部位框外扩后裁 9:16，放大铺满。"""
    x1, y1, x2, y2 = part_box
    bw, bh = x2 - x1, y2 - y1
    grown = [x1 - bw * zoom_pad, y1 - bh * zoom_pad, x2 + bw * zoom_pad, y2 + bh * zoom_pad]
    return vertical_frame(src, [max(0.0, grown[0]), max(0.0, grown[1]), min(1.0, grown[2]), min(1.0, grown[3])], out)


def product_crop(src: str | Path, box: list[float], out: str | Path) -> str:
    """只保留商品区域（给 AI 生成当参考图，减少无关元素）。"""
    im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    x1, y1, x2, y2 = _px(box, *im.size)
    crop = upscale_for_video(im.crop((x1, y1, x2, y2)), min_side=640)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    crop.save(out, quality=95)
    return str(out)
