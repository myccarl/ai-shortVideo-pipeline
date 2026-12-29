"""Read-only projections of the file libraries. Never fall back to the current user."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from config.settings import get_settings
from services.ecom import library, web_jobs
from services.generation import materials, subjects


BRAND_FIELDS = ("name", "color", "slogan", "logo_position", "logo_scale", "logo_opacity", "end_card", "end_card_sec")


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _content(folder: Path, name: str, pictures=None) -> str:
    path = folder / name
    if not name or path.name != name or path.is_symlink() or not path.is_file() or not path.stat().st_size:
        raise ValueError("unavailable media")
    with path.open("rb") as stream:
        if pictures is None:
            return hashlib.file_digest(stream, "sha256").hexdigest()
        data = stream.read(web_jobs.MAX_IMAGE_BYTES + 1)
        if not data or len(data) > web_jobs.MAX_IMAGE_BYTES:
            raise ValueError("invalid picture size")
        pictures.append(data)
        return hashlib.sha256(data).hexdigest()


def _source(folder, metadata, workspace_id, pictures=None, *, evidence=False):
    path = folder / metadata
    if folder.is_symlink() or path.is_symlink() or not path.is_file():
        return
    data = library._read(path)
    if not isinstance(data, dict) or data.get("id") != folder.name or data.get("deleted"):
        return
    # Legacy unowned items need an explicit claim. Never attach by name.
    if data.get("workspace_id") != workspace_id:
        return
    if metadata == "kit.json":
        kind = "brand"
        files = [data["logo"]] if data.get("logo") else []
        keys = BRAND_FIELDS
    else:
        kind = "product" if metadata == "product.json" else {"place": "scene", "prop": "prop"}[data["kind"]]
        files = data["images"]
        if not isinstance(files, list) or not files:
            return
        keys = ("title", "appearance")
    facts = {key: data.get(key) for key in keys}
    if pictures is not None and len(files) > web_jobs.MAX_IMAGES:
        raise ValueError("invalid picture count")
    facts["media"] = [_content(folder, name, pictures) for name in files]
    name = data[keys[0]]
    if isinstance(name, str) and name and len(name) <= 100:
        version = digest(facts) if kind == "brand" else subjects._version(data, facts["media"])
        return {"kind": kind, "id": folder.name, "name": name, "digest": version,
                **({"evidence": facts} if evidence else {})}


_LIBRARIES = (
    ("products", "product.json", library.PRODUCT_ID_RE),
    ("brand_kits", "kit.json", library.KIT_ID_RE),
    ("materials", "material.json", materials.ID_RE),
)


def pictures(workspace_id: str, grant: dict) -> list[bytes]:
    """Return only the exact ordered bytes that match this grant's approved visual version."""
    key = grant["source_id"]
    for subdir, metadata, pattern in _LIBRARIES:
        if not pattern.fullmatch(key):
            continue
        root = Path(get_settings().output_dir) / subdir
        if root.is_symlink():
            break
        blobs = []
        try:
            item = _source(root / key, metadata, workspace_id, blobs)
        except (KeyError, OSError, TypeError, ValueError):
            break
        if item and item["kind"] == grant["kind"] and item["digest"] == grant["source_digest"]:
            return blobs
    return []


def sources(workspace_id: str, only: set[str] | None = None, *, evidence=False) -> dict:
    """Project immutable identifiers and hashes only. No images or local paths."""
    result = {}
    for subdir, metadata, pattern in _LIBRARIES:
        root = Path(get_settings().output_dir) / subdir
        if root.is_symlink() or not root.is_dir():
            continue
        try:
            folders = sorted(root.iterdir()) if only is None else [root / key for key in only if pattern.fullmatch(key)]
        except OSError:
            continue
        for folder in folders:
            if not pattern.fullmatch(folder.name):
                continue
            try:
                item = _source(folder, metadata, workspace_id, evidence=evidence)
            except (KeyError, OSError, TypeError, ValueError):
                continue  # Missing or changing assets never qualify as valid references.
            if item:
                result[item["id"]] = item
    return result
