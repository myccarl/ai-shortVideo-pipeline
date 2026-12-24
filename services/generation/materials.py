"""Places and props: the workspace's reusable pictures that a shot can be told to show.

Stored as files under ``<output_dir>/materials/<id>/`` like the product library. A project
freezes the version it uses (see subjects.py), so replacing a picture here marks the shots
made with the old one instead of changing them. Deletion is soft: projects keep working.
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path

from services.accounts.context import current_workspace, owned
from services.ecom import library, web_jobs

ID_RE = re.compile(r"^m_[0-9a-f]{10}$")
KINDS = ("place", "prop")
MAX_IMAGES = 3
MAX_TITLE = 40
MAX_APPEARANCE = 200


class MaterialError(ValueError):
    pass


def is_material(subject_id: str) -> bool:
    return str(subject_id or "").startswith("m_")


def _folder(material_id: str) -> Path:
    return library._dir("materials", material_id, ID_RE)


def _load(material_id: str, *, include_deleted: bool = False) -> dict:
    data = library._read(_folder(material_id) / "material.json")
    if not data or (data.get("deleted") and not include_deleted) or not owned(data):
        raise library.LibraryNotFound(material_id)
    return data


def _public(data: dict) -> dict:
    return {**{k: data[k] for k in ("id", "kind", "title", "appearance", "created_at", "updated_at")},
            "image_count": len(data["images"])}


def _text(title: str, appearance: str) -> tuple[str, str]:
    title = library._clean(title, MAX_TITLE)
    if not title:
        raise MaterialError("请填写素材名称")
    return title, library._clean(appearance, MAX_APPEARANCE)


def _check_images(images: list[tuple[str, bytes]]) -> None:
    if not images:
        raise MaterialError("至少上传一张图片")
    if len(images) > MAX_IMAGES:
        raise MaterialError(f"最多 {MAX_IMAGES} 张图片")
    for name, data in images:
        if Path(name).suffix.lower() not in web_jobs.IMAGE_EXTS or not web_jobs._looks_like_image(data[:16]):
            raise MaterialError(f"{name}：不是有效的图片文件")
        if len(data) > web_jobs.MAX_IMAGE_BYTES:
            raise MaterialError(f"{name}：图片超过 10MB")


def create(kind: str, title: str, appearance: str, images: list[tuple[str, bytes]]) -> dict:
    if kind not in KINDS:
        raise MaterialError("素材类型不正确")
    title, appearance = _text(title, appearance)
    _check_images(images)
    material_id = "m_" + uuid.uuid4().hex[:10]
    folder = _folder(material_id)
    folder.mkdir(parents=True)
    now = library._now()
    data = {
        "id": material_id, "kind": kind, "title": title, "appearance": appearance,
        "images": library._store_images(folder, images), "workspace_id": current_workspace(),
        "deleted": False, "created_at": now, "updated_at": now,
    }
    library._write(folder / "material.json", data)
    return _public(data)


def update(material_id: str, title: str | None, appearance: str | None, images: list[tuple[str, bytes]]) -> dict:
    data = _load(material_id)
    title, appearance = _text(
        data["title"] if title is None else title, data["appearance"] if appearance is None else appearance)
    if images:
        _check_images(images)
        data["images"] = library._store_images(_folder(material_id), images)
    data.update(title=title, appearance=appearance, updated_at=library._now())
    library._write(_folder(material_id) / "material.json", data)
    return _public(data)


def delete(material_id: str) -> None:
    data = _load(material_id)
    data.update(deleted=True, updated_at=library._now())
    library._write(_folder(material_id) / "material.json", data)


def get(material_id: str) -> dict:
    return _public(_load(material_id))


def listing() -> list[dict]:
    items = []
    for folder in library._root("materials").iterdir():
        if folder.is_dir() and ID_RE.match(folder.name):
            data = library._read(folder / "material.json")
            if data and not data.get("deleted") and owned(data):
                items.append(_public(data))
    return sorted(items, key=lambda d: d["updated_at"], reverse=True)


def image_path(material_id: str, index: int) -> Path | None:
    data = _load(material_id, include_deleted=True)
    if not 0 <= index < len(data["images"]):
        return None
    path = _folder(material_id) / data["images"][index]
    return path if path.is_file() else None


def reference(material_id: str) -> tuple[dict, list[str]]:
    """Record and ordered image names. Deleted ones still count: projects may be using them."""
    data = _load(material_id, include_deleted=True)
    return data, list(data["images"])
