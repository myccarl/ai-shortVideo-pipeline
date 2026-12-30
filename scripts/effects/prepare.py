"""Pictures for the effect previews: crops the sample pictures and cuts the portraits out of their
plain backdrops. Usage: prepare.py <out folder>, then render.mjs. Local and free."""
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps
from scipy import ndimage

ROOT = Path(__file__).resolve().parents[2]
REFS, MEDIA = ROOT / "config" / "character_refs", ROOT / "scripts" / "demo" / "media"
SIZE = (720, 960)


def cut_out(im: Image.Image) -> tuple[Image.Image, Image.Image]:
    """(mask of the person, backdrop without them): the backdrop is a smooth surface fitted to the edges."""
    a = np.asarray(im, float) / 255
    h, w, _ = a.shape
    y, x = np.mgrid[0:h, 0:w]
    u, v = x / w - 0.5, y / h - 0.5
    terms = np.stack([np.ones_like(u), u, v, u * v, u * u, v * v, u ** 3, v ** 3], -1)
    edge = ((y < h * 0.05) & (np.abs(u) > 0.3)) | (((x < w * 0.06) | (x > w * 0.94)) & (y < h * 0.5))
    for _ in range(9):
        fit = np.linalg.lstsq(terms[edge], a[edge], rcond=None)[0]
        back = terms @ fit
        away = np.sqrt(((a - back) ** 2).sum(-1))
        edge = ndimage.binary_dilation(edge, iterations=30) & (away < 0.09)
    clear = ndimage.binary_opening(away < 0.12, iterations=5)
    labels, _ = ndimage.label(clear)
    borders = np.unique(np.r_[labels[0], labels[:, 0], labels[:, -1]])
    outside = np.isin(labels, borders[borders > 0])
    person = ndimage.binary_fill_holes(ndimage.binary_opening(~outside, iterations=2))
    labels, n = ndimage.label(person)
    if n > 1:
        person = labels == 1 + np.argmax(ndimage.sum(person, labels, range(1, n + 1)))
    soft = np.clip((away - 0.05) / 0.13, 0, 1)  # keeps loose hair at the rim
    core = ndimage.binary_erosion(person, iterations=9)
    ring = ndimage.binary_dilation(person, iterations=5)
    mask = np.where(core, 1, np.where(ring, soft, 0))
    mask = Image.fromarray((mask * 255).astype("uint8")).filter(ImageFilter.GaussianBlur(1.1))
    return mask, Image.fromarray((np.clip(back, 0, 1) * 255).astype("uint8"))


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    for who in ("chen_xing", "lin_yue", "su_wan", "ye_cheng"):
        for side in ("front", "side"):
            im = ImageOps.fit(Image.open(REFS / f"{who}_{side}.png").convert("RGB"), SIZE, centering=(0.5, 0))
            mask, _ = cut_out(im)
            im.putalpha(mask)
            im.save(out / f"{who}_{side}.png")
    crops = {"close-up": 0.35, "cup": 0.75, "kettle": 0.95, "lake": 0.5, "linwan": 0.2, "linzhiqiu": 0.2,
             "night-phone": 0.45, "pour": 0.6, "terrace": 0.75, "window": 0.6,
             "cat": 0.75, "lighthouse": 0.35, "market": 0.4, "perfume": 0.6, "ramen": 0.45, "tea": 0.4, "train": 0.4}
    for name, at in crops.items():
        im = ImageOps.fit(Image.open(MEDIA / f"{name}.jpg").convert("RGB"), SIZE, Image.Resampling.LANCZOS, centering=(0.5, at))
        im.putalpha(255)
        im.save(out / f"{name}.png")
    (out / "list.json").write_text(json.dumps(sorted(p.stem for p in out.glob("*.png"))))


if __name__ == "__main__":
    main()
