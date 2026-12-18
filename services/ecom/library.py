"""Merchant library for e-commerce videos: saved products and brand kits.

Stored as files under ``<output_dir>/products/<id>/`` and ``<output_dir>/brand_kits/<id>/``,
like the e-commerce jobs themselves, so the feature works without the database. Deletion is
soft (``deleted: true``): jobs that used a product or kit keep working.

* A **product** keeps its photos and the text a merchant would otherwise retype for every
  video (title, details, price, call to action, category). A finished job can be saved as a
  product; the selling points the pipeline found are kept for reference.
* A **brand kit** is a logo (corner, size, opacity), a brand colour and an optional end card
  (logo + slogan). It is applied to the finished video by ``services/ecom/branding.py``.
"""
from __future__ import annotations

import io
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config.settings import get_settings
from services.accounts.context import current_workspace, owned
from services.ecom import web_jobs
from services.ecom.web_jobs import EcomJobError

PRODUCT_ID_RE = re.compile(r"^p_[0-9a-f]{10}$")
KIT_ID_RE = re.compile(r"^b_[0-9a-f]{10}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
LOGO_POSITIONS = ("top_left", "top_right", "bottom_left", "bottom_right")
LOGO_POSITION_LABELS = {"top_left": "左上", "top_right": "右上", "bottom_left": "左下", "bottom_right": "右下"}
MAX_LOGO_BYTES = 5 * 1024 * 1024
MAX_NAME = 40


class LibraryNotFound(LookupError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _root(kind: str) -> Path:
    path = (Path(get_settings().output_dir) / kind).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _dir(kind: str, item_id: str, pattern: re.Pattern) -> Path:
    if not pattern.match(item_id or ""):
        raise LibraryNotFound(item_id)
    return _root(kind) / item_id


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _clean(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


# ── products ─────────────────────────────────────────────────────────────────


def _product_dir(product_id: str) -> Path:
    return _dir("products", product_id, PRODUCT_ID_RE)


def _product_public(data: dict) -> dict:
    pid = data["id"]
    return {
        **{k: data.get(k, "") for k in ("id", "title", "details", "price", "price_note", "cta", "category")},
        "selling_points": data.get("selling_points", []),
        "appearance": data.get("appearance", ""),
        "source_job_id": data.get("source_job_id") or None,
        "image_count": len(data.get("images", [])),
        "image_urls": [f"/api/v1/web/ecom/products/{pid}/images/{i}" for i in range(len(data.get("images", [])))],
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


def _load_product(product_id: str, *, include_deleted: bool = False) -> dict:
    data = _read(_product_dir(product_id) / "product.json")
    if not data or (data.get("deleted") and not include_deleted) or not owned(data):
        raise LibraryNotFound(product_id)
    return data


def _validate_product(fields: dict, images: list[tuple[str, bytes]]) -> web_jobs.EcomJobSpec:
    """Same rules as a job request, so a saved product can always start a job."""
    return web_jobs.validate_request(
        title=fields.get("title", ""),
        details=fields.get("details", ""),
        images=images,
        price=fields.get("price", ""),
        price_note=fields.get("price_note", ""),
        cta=fields.get("cta", ""),
        category=fields.get("category", ""),
    )


def _store_images(folder: Path, images: list[tuple[str, bytes]]) -> list[str]:
    for old in folder.glob("img*"):
        old.unlink()
    names = []
    for i, (name, data) in enumerate(images):
        target = folder / f"img{i}{Path(name).suffix.lower()}"
        target.write_bytes(data)
        names.append(target.name)
    return names


def create_product(fields: dict, images: list[tuple[str, bytes]], *, extra: dict | None = None) -> dict:
    spec = _validate_product(fields, images)
    pid = "p_" + uuid.uuid4().hex[:10]
    folder = _product_dir(pid)
    folder.mkdir(parents=True)
    data = {
        "id": pid,
        "title": spec.title,
        "details": spec.details,
        "price": spec.price,
        "price_note": spec.price_note,
        "cta": spec.cta,
        "category": spec.category,
        "images": _store_images(folder, images),
        "selling_points": [],
        "appearance": "",
        "source_job_id": None,
        "workspace_id": current_workspace(),
        "deleted": False,
        "created_at": _now(),
        "updated_at": _now(),
        **(extra or {}),
    }
    _write(folder / "product.json", data)
    return _product_public(data)


def update_product(product_id: str, fields: dict, images: list[tuple[str, bytes]] | None = None) -> dict:
    data = _load_product(product_id)
    merged = {k: fields.get(k, data.get(k, "")) for k in ("title", "details", "price", "price_note", "cta", "category")}
    current = images if images else load_product_images(product_id)
    spec = _validate_product(merged, current)
    data.update(
        title=spec.title, details=spec.details, price=spec.price, price_note=spec.price_note,
        cta=spec.cta, category=spec.category, updated_at=_now(),
    )
    if images:
        data["images"] = _store_images(_product_dir(product_id), images)
    _write(_product_dir(product_id) / "product.json", data)
    return _product_public(data)


def delete_product(product_id: str) -> None:
    data = _load_product(product_id)
    data.update(deleted=True, updated_at=_now())
    _write(_product_dir(product_id) / "product.json", data)


def get_product(product_id: str) -> dict:
    return _product_public(_load_product(product_id))


def product_reference(product_id: str) -> tuple[dict, list[str]]:
    """Owned, non-deleted product and its ordered image names (server only)."""
    data = _load_product(product_id)
    return _product_public(data), list(data["images"])


def list_products() -> list[dict]:
    items = []
    for folder in _root("products").iterdir():
        if folder.is_dir() and PRODUCT_ID_RE.match(folder.name):
            data = _read(folder / "product.json")
            if data and not data.get("deleted") and owned(data):
                items.append(_product_public(data))
    items.sort(key=lambda d: d.get("updated_at") or "", reverse=True)
    return items


def product_image_path(product_id: str, index: int) -> Path | None:
    data = _load_product(product_id, include_deleted=True)
    names = data.get("images", [])
    if not 0 <= index < len(names):
        return None
    path = (_product_dir(product_id) / names[index]).resolve()
    return path if path.is_file() and path.parent == _product_dir(product_id).resolve() else None


def load_product_images(product_id: str) -> list[tuple[str, bytes]]:
    data = _load_product(product_id)
    out = []
    for i, name in enumerate(data.get("images", [])):
        path = product_image_path(product_id, i)
        if path is not None:
            out.append((name, path.read_bytes()))
    return out


def save_job_as_product(job_id: str) -> dict:
    """Keep a job's photos and text (plus the selling points it found) as a reusable product."""
    detail = web_jobs.get_job(job_id)
    if detail is None:
        raise LibraryNotFound(job_id)
    images = []
    for i in range(len(detail["image_urls"])):
        path = web_jobs.job_image_path(job_id, i)
        if path is not None:
            images.append((path.name, path.read_bytes()))
    if not images:
        raise EcomJobError("这个作业的商品图已经找不到了，不能存入商品库")
    spec = detail.get("spec") or {}
    profile = web_jobs.job_profile(job_id)
    return create_product(
        {k: spec.get(k, "") for k in ("title", "details", "price", "price_note", "cta", "category")},
        images,
        extra={
            "selling_points": [str(s) for s in profile.get("selling_points", [])][:8],
            "appearance": _clean(profile.get("appearance"), 300),
            "source_job_id": job_id,
        },
    )


# ── brand kits ───────────────────────────────────────────────────────────────


def _kit_dir(kit_id: str) -> Path:
    return _dir("brand_kits", kit_id, KIT_ID_RE)


def _kit_public(data: dict) -> dict:
    kid = data["id"]
    has_logo = bool(data.get("logo")) and (_kit_dir(kid) / data["logo"]).is_file()
    return {
        **{k: data.get(k) for k in (
            "id", "name", "logo_position", "logo_scale", "logo_opacity", "color",
            "slogan", "end_card", "end_card_sec", "is_default", "created_at", "updated_at",
        )},
        "has_logo": has_logo,
        "logo_url": f"/api/v1/web/ecom/brand-kits/{kid}/logo" if has_logo else "",
        "preview_url": f"/api/v1/web/ecom/brand-kits/{kid}/preview",
    }


def _load_kit(kit_id: str, *, include_deleted: bool = False, any_workspace: bool = False) -> dict:
    data = _read(_kit_dir(kit_id) / "kit.json")
    if not data or (data.get("deleted") and not include_deleted) or not (any_workspace or owned(data)):
        raise LibraryNotFound(kit_id)
    return data


def _validate_kit(fields: dict, base: dict | None = None) -> dict:
    base = base or {}

    def pick(key: str, default: Any) -> Any:
        return fields[key] if fields.get(key) is not None else base.get(key, default)

    name = _clean(pick("name", ""), MAX_NAME)
    if not name:
        raise EcomJobError("请填写品牌包名称")
    position = pick("logo_position", "top_right")
    if position not in LOGO_POSITIONS:
        raise EcomJobError("logo 位置只能是左上、右上、左下、右下")
    color = str(pick("color", "#111111"))
    if not COLOR_RE.match(color):
        raise EcomJobError("品牌色要写成 #RRGGBB")
    try:
        scale = float(pick("logo_scale", 0.18))
        opacity = float(pick("logo_opacity", 0.9))
        card_sec = float(pick("end_card_sec", 2.0))
    except (TypeError, ValueError) as exc:
        raise EcomJobError("logo 大小、透明度和片尾时长要是数字") from exc
    if not 0.08 <= scale <= 0.4:
        raise EcomJobError("logo 宽度要在画面宽度的 8%～40% 之间")
    if not 0.2 <= opacity <= 1.0:
        raise EcomJobError("logo 不透明度要在 20%～100% 之间")
    if not 1.0 <= card_sec <= 5.0:
        raise EcomJobError("片尾时长要在 1～5 秒之间")
    return {
        "name": name,
        "logo_position": position,
        "logo_scale": round(scale, 3),
        "logo_opacity": round(opacity, 2),
        "color": color.lower(),
        "slogan": _clean(pick("slogan", ""), 30),
        "end_card": bool(pick("end_card", True)),
        "end_card_sec": round(card_sec, 1),
    }


def _set_only_default(kit_id: str) -> None:
    for folder in _root("brand_kits").iterdir():
        if folder.is_dir() and KIT_ID_RE.match(folder.name) and folder.name != kit_id:
            data = _read(folder / "kit.json")
            if data.get("is_default") and owned(data):
                data["is_default"] = False
                _write(folder / "kit.json", data)


def create_kit(fields: dict) -> dict:
    clean = _validate_kit(fields)
    kid = "b_" + uuid.uuid4().hex[:10]
    folder = _kit_dir(kid)
    folder.mkdir(parents=True)
    first = not list_kits()
    data = {"id": kid, **clean, "logo": "", "is_default": bool(fields.get("is_default")) or first,
            "workspace_id": current_workspace(), "deleted": False, "created_at": _now(), "updated_at": _now()}
    _write(folder / "kit.json", data)
    if data["is_default"]:
        _set_only_default(kid)
    return _kit_public(data)


def update_kit(kit_id: str, fields: dict) -> dict:
    data = _load_kit(kit_id)
    data.update(_validate_kit(fields, data), updated_at=_now())
    if fields.get("is_default"):
        data["is_default"] = True
        _set_only_default(kit_id)
    _write(_kit_dir(kit_id) / "kit.json", data)
    return _kit_public(data)


def delete_kit(kit_id: str) -> None:
    data = _load_kit(kit_id)
    data.update(deleted=True, is_default=False, updated_at=_now())
    _write(_kit_dir(kit_id) / "kit.json", data)


def get_kit(kit_id: str) -> dict:
    return _kit_public(_load_kit(kit_id))


def kit_for_render(kit_id: str) -> dict:
    """Full kit (with the logo file path) for branding a video; deleted kits still render."""
    data = _load_kit(kit_id, include_deleted=True, any_workspace=True)
    logo = _kit_dir(kit_id) / data["logo"] if data.get("logo") else None
    return {**data, "logo_path": str(logo) if logo and logo.is_file() else ""}


def list_kits() -> list[dict]:
    items = []
    for folder in _root("brand_kits").iterdir():
        if folder.is_dir() and KIT_ID_RE.match(folder.name):
            data = _read(folder / "kit.json")
            if data and not data.get("deleted") and owned(data):
                items.append(_kit_public(data))
    items.sort(key=lambda d: (not d.get("is_default"), d.get("created_at") or ""))
    return items


def save_logo(kit_id: str, data: bytes) -> dict:
    """Normalise to an RGBA PNG (also strips anything that is not an image)."""
    from PIL import Image, UnidentifiedImageError

    kit = _load_kit(kit_id)
    if not data or len(data) > MAX_LOGO_BYTES:
        raise EcomJobError("logo 为空或超过 5MB")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise EcomJobError("logo 不是有效的图片（支持 png / jpg / webp，建议透明底 png）") from exc
    if max(img.size) < 32:
        raise EcomJobError("logo 太小，至少 32 像素")
    img = img.convert("RGBA")
    img.thumbnail((1024, 1024))
    name = f"logo_{uuid.uuid4().hex[:6]}.png"
    folder = _kit_dir(kit_id)
    img.save(folder / name)
    if kit.get("logo") and (folder / kit["logo"]).is_file():
        (folder / kit["logo"]).unlink()
    kit.update(logo=name, updated_at=_now())
    _write(folder / "kit.json", kit)
    return _kit_public(kit)


def kit_logo_path(kit_id: str) -> Path | None:
    kit = kit_for_render(kit_id)
    return Path(kit["logo_path"]) if kit["logo_path"] else None



def kit_preview_path(kit_id: str) -> Path:
    return _kit_dir(kit_id) / "preview.png"
