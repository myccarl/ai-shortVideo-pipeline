"""Round 2 Step 4: character asset library (multi-angle reference images).

Source of truth is the ``character_assets`` table. ``config/characters.yaml``
``ref_images`` are imported on first use (source="yaml") and remain the fallback
whenever the database is unreachable, so generation never blocks on it.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select

import db.connection as db_connection
from config.settings import get_settings
from db.models import CharacterAsset

log = logging.getLogger(__name__)

DB_TIMEOUT_SEC = 3.0
VIEWS = ("front", "three_quarter", "side", "half_body", "full_body", "back", "expression")
VIEW_LABELS = {
    "front": "正面",
    "three_quarter": "3/4 侧",
    "side": "侧面",
    "half_body": "半身",
    "full_body": "全身",
    "back": "背面",
    "expression": "表情",
}
ALLOWED_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024


def _yaml_dir() -> Path:
    return Path(get_settings().characters_config_path).resolve().parent


def upload_dir(character_key: str) -> Path:
    safe = "".join(ch for ch in character_key if ch.isalnum() or ch in "-_") or "unknown"
    d = (Path(get_settings().output_dir) / "character_assets" / safe).resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def resolve_path(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (_yaml_dir() / p)


def _view_rank(view: str) -> int:
    try:
        return VIEWS.index(view)
    except ValueError:
        return len(VIEWS)


def order_for_shot(assets: list[dict[str, Any]], max_n: int) -> list[dict[str, Any]]:
    """Front first, then 3/4, side, body shots; one per view before repeating a view."""
    enabled = [a for a in assets if a.get("enabled", True) and resolve_path(a["path"]).is_file()]
    enabled.sort(key=lambda a: (_view_rank(a.get("view", "")), str(a.get("created_at") or "")))
    picked: list[dict[str, Any]] = []
    seen: set[str] = set()
    for a in enabled:  # first pass: distinct views
        if a.get("view") not in seen:
            picked.append(a)
            seen.add(a.get("view", ""))
    for a in enabled:  # second pass: fill with remaining images
        if a not in picked:
            picked.append(a)
    return picked[: max(0, max_n)]


def _to_dict(row: CharacterAsset) -> dict[str, Any]:
    return {
        "id": row.id,
        "character_key": row.character_key,
        "view": row.view,
        "view_label": VIEW_LABELS.get(row.view, row.view),
        "path": row.path,
        "source": row.source,
        "enabled": bool(row.enabled),
        "provider_element_ids": dict(row.provider_element_ids or {}),
        "note": row.note or "",
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "exists": resolve_path(row.path).is_file(),
    }


def yaml_assets(character: Any) -> list[dict[str, Any]]:
    out = []
    for view, rel in (getattr(character, "ref_images", None) or {}).items():
        out.append({
            "id": f"yaml:{view}",
            "character_key": character.key,
            "view": view if view in VIEWS else "front",
            "path": str(rel),
            "source": "yaml",
            "enabled": True,
        })
    return out


async def _with_db(fn):
    factory = db_connection.get_session_factory()

    async def run():
        async with factory() as sess:
            return await fn(sess)

    return await asyncio.wait_for(run(), timeout=DB_TIMEOUT_SEC)


async def sync_from_yaml(character: Any) -> int:
    """Insert characters.yaml ref_images that are not in the table yet. Returns rows added."""
    if not getattr(character, "builtin", True):
        return 0  # user-created characters keep their images in the table only
    items = yaml_assets(character)
    if not items:
        return 0

    async def fn(sess):
        existing = set(
            (await sess.execute(
                select(CharacterAsset.path).where(CharacterAsset.character_key == character.key)
            )).scalars()
        )
        added = 0
        for it in items:
            if it["path"] in existing:
                continue
            sess.add(CharacterAsset(
                character_key=character.key, view=it["view"], path=it["path"], source="yaml", enabled=True,
            ))
            added += 1
        if added:
            await sess.commit()
        return added

    return await _with_db(fn)


async def list_assets(character_key: str) -> list[dict[str, Any]]:
    async def fn(sess):
        rows = (await sess.execute(
            select(CharacterAsset).where(CharacterAsset.character_key == character_key)
        )).scalars().all()
        return [_to_dict(r) for r in rows]

    items = await _with_db(fn)
    items.sort(key=lambda a: (_view_rank(a["view"]), a["created_at"] or ""))
    return items


async def get_asset(asset_id: str) -> dict[str, Any] | None:
    async def fn(sess):
        row = await sess.get(CharacterAsset, asset_id)
        return _to_dict(row) if row else None

    return await _with_db(fn)


async def add_asset(
    character_key: str, *, view: str, path: str, source: str = "upload", note: str = ""
) -> dict[str, Any]:
    if view not in VIEWS:
        raise ValueError(f"未知视角：{view}（可选：{', '.join(VIEWS)}）")

    async def fn(sess):
        row = CharacterAsset(
            character_key=character_key, view=view, path=path, source=source, enabled=True, note=note,
        )
        sess.add(row)
        await sess.commit()
        await sess.refresh(row)
        return _to_dict(row)

    return await _with_db(fn)


async def save_upload(character_key: str, view: str, filename: str, data: bytes) -> dict[str, Any]:
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise ValueError(f"只支持 {', '.join(sorted(ALLOWED_EXTS))} 图片")
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("图片为空或超过 15MB")
    target = upload_dir(character_key) / f"{view}_{uuid.uuid4().hex[:8]}{ext}"
    target.write_bytes(data)
    return await add_asset(character_key, view=view, path=str(target), source="upload")


async def register_generated(character_key: str, view: str, src_path: str) -> dict[str, Any]:
    src = Path(src_path)
    target = upload_dir(character_key) / f"{view}_gen_{uuid.uuid4().hex[:8]}{src.suffix or '.png'}"
    shutil.copy2(src, target)
    return await add_asset(character_key, view=view, path=str(target), source="generated")


async def update_asset(asset_id: str, *, enabled: bool | None = None, view: str | None = None) -> dict[str, Any] | None:
    if view is not None and view not in VIEWS:
        raise ValueError(f"未知视角：{view}")

    async def fn(sess):
        row = await sess.get(CharacterAsset, asset_id)
        if not row:
            return None
        if enabled is not None:
            row.enabled = bool(enabled)
        if view is not None:
            row.view = view
        await sess.commit()
        await sess.refresh(row)
        return _to_dict(row)

    return await _with_db(fn)


async def remember_element_id(asset_id: str, provider: str, element_id: str) -> None:
    """Cache a provider-side subject id so the element is not re-created next time."""

    async def fn(sess):
        row = await sess.get(CharacterAsset, asset_id)
        if row:
            ids = dict(row.provider_element_ids or {})
            ids[provider] = element_id
            row.provider_element_ids = ids
            await sess.commit()

    await _with_db(fn)


async def select_ref_images(character: Any, max_n: int) -> list[str]:
    """Absolute paths of up to ``max_n`` enabled reference images, best views first."""
    if max_n <= 0 or not character:
        return []
    try:
        await sync_from_yaml(character)
        assets = await list_assets(character.key)
    except Exception as exc:  # noqa: BLE001 - DB is optional here
        log.warning("[角色资产] 数据库不可用，改用 characters.yaml 参考图：%s", exc)
        assets = yaml_assets(character)
    return [str(resolve_path(a["path"])) for a in order_for_shot(assets, max_n)]
