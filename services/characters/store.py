"""User-created characters.

The four characters in ``config/characters.yaml`` are read-only examples; everything a
customer creates lives in the ``characters`` table. The pipeline reads characters
synchronously through ``layers/L2_creative/character_manager`` (prompt building, schema
validation and so on), so this module loads the table into that module's in-memory cache:
after every write here, and via :func:`refresh_if_stale` at the async entry points of a run
(which also covers the ARQ worker, a separate process).

Real people: a character with ``kind="real_person"`` can be edited and given photos, but it
is not published to the pipeline (cannot be picked for a project, no turnaround generation)
until a consent record exists. Deep-synthesis rules require the person's separate consent
before their face is generated or edited.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

import db.connection as db_connection
from db.models import Character, CharacterAsset
from layers.L2_creative import character_manager as char_mgr
from services.accounts.context import DEFAULT_WORKSPACE, current_workspace
from services.characters import assets as char_assets

log = logging.getLogger(__name__)

DB_TIMEOUT_SEC = 3.0
KINDS = ("fictional", "real_person")
KIND_LABELS = {"fictional": "虚构角色", "real_person": "真人"}
KEY_RE = re.compile(r"^c_[0-9a-f]{10}$")
MAX_NAME = 32
MAX_TEXT = 500
MAX_TAGS = 1000
MAX_FIELD = 200
MAX_PROPS = 10
CONSENT_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".pdf"}
MAX_CONSENT_BYTES = 15 * 1024 * 1024

# characters.yaml sections a user can edit, and their fields
PROFILE_FIELDS: dict[str, tuple[str, ...]] = {
    "identity": ("age", "profession", "personality"),
    "appearance": ("hair", "face", "body"),
    "wardrobe": ("casual", "formal", "winter"),
    "voice": ("tts_id", "pace", "emotion"),
}

_last_refresh = 0.0
_refresh_lock = asyncio.Lock()


class CharacterError(ValueError):
    """Bad input or a forbidden operation; the API maps it to 400."""


class CharacterNotFound(LookupError):
    pass


# ── helpers ──────────────────────────────────────────────────────────────────


def _now() -> datetime:
    return datetime.now(timezone.utc)


def new_key() -> str:
    return "c_" + uuid.uuid4().hex[:10]


def is_custom_key(key: str) -> bool:
    return bool(KEY_RE.match(key or ""))


async def _with_db(fn):
    factory = db_connection.get_session_factory()

    async def run():
        async with factory() as sess:
            return await fn(sess)

    return await asyncio.wait_for(run(), timeout=DB_TIMEOUT_SEC)


def _clean_text(value: Any, limit: int, label: str) -> str:
    text = " ".join(str(value or "").split()) if limit <= MAX_FIELD else str(value or "").strip()
    if len(text) > limit:
        raise CharacterError(f"{label}最多 {limit} 个字")
    return text


def normalize_profile(raw: dict | None) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {}
    for section, fields in PROFILE_FIELDS.items():
        sec = raw.get(section) if isinstance(raw.get(section), dict) else {}
        out[section] = {f: _clean_text(sec.get(f), MAX_FIELD, f"{section}.{f}") for f in fields}
    items = (raw.get("props") or {}).get("items") if isinstance(raw.get("props"), dict) else []
    items = [_clean_text(x, MAX_FIELD, "道具") for x in (items or []) if str(x or "").strip()]
    if len(items) > MAX_PROPS:
        raise CharacterError(f"道具最多 {MAX_PROPS} 个")
    out["props"] = {"items": items}
    return out


def validate_input(data: dict, *, partial: bool = False) -> dict:
    """Return the cleaned subset of ``data`` that may be written. Raises CharacterError."""
    out: dict[str, Any] = {}
    if "display_name" in data or not partial:
        name = _clean_text(data.get("display_name"), MAX_NAME, "角色名")
        if not name:
            raise CharacterError("请填写角色名")
        out["display_name"] = name
    if "visual_tags" in data or not partial:
        tags = _clean_text(data.get("visual_tags"), MAX_TAGS, "外貌提示词")
        if not tags:
            raise CharacterError("请填写外貌提示词（生成画面时用来描述这个角色的长相和穿着）")
        out["visual_tags"] = " ".join(tags.split())
    if "description" in data or not partial:
        out["description"] = _clean_text(data.get("description"), MAX_TEXT, "简介")
    if "kind" in data or not partial:
        kind = str(data.get("kind") or "fictional")
        if kind not in KINDS:
            raise CharacterError(f"角色类型只能是：{' / '.join(KIND_LABELS.values())}")
        out["kind"] = kind
    if "profile" in data or not partial:
        out["profile"] = normalize_profile(data.get("profile"))
    if "compatible_styles" in data or not partial:
        styles = data.get("compatible_styles") or []
        if not isinstance(styles, list):
            raise CharacterError("适用风格格式不对")
        out["compatible_styles"] = [str(s)[:64] for s in styles][:20]
    return out


def _row_dict(row: Character) -> dict[str, Any]:
    return {
        "key": row.key,
        "display_name": row.display_name,
        "description": row.description or "",
        "visual_tags": row.visual_tags or "",
        "profile": normalize_profile(row.profile),
        "compatible_styles": list(row.compatible_styles or []),
        "kind": row.kind or "fictional",
        "consent": dict(row.consent) if row.consent else None,
        "source_key": row.source_key,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "deleted": row.deleted_at is not None,
        "workspace_id": row.workspace_id or DEFAULT_WORKSPACE,
    }


def _own(row: Character) -> bool:
    return (row.workspace_id or DEFAULT_WORKSPACE) == current_workspace()


def usable(item: dict) -> bool:
    """A real person may only be used once their consent is on record."""
    return item.get("kind") != "real_person" or bool(item.get("consent"))


def preset_dict(c: char_mgr.CharacterProfile) -> dict[str, Any]:
    """An example character from characters.yaml in the same shape as a stored one."""
    return {
        "key": c.key,
        "display_name": c.display_name,
        "description": (c.description or "").strip(),
        "visual_tags": c.visual_tags or "",
        "profile": normalize_profile({
            "identity": vars(c.identity),
            "appearance": vars(c.appearance),
            "wardrobe": vars(c.wardrobe),
            "voice": vars(c.voice),
            "props": {"items": list(c.props.items)},
        }),
        "compatible_styles": list(c.compatible_styles or []),
        "kind": "fictional",
        "consent": None,
        "source_key": None,
        "created_at": None,
        "updated_at": None,
        "deleted": False,
    }


def to_profile(item: dict, assets: list[dict]) -> char_mgr.CharacterProfile:
    """Build the pipeline's CharacterProfile; reference images come from enabled assets."""
    refs: dict[str, str] = {}
    for a in char_assets.order_for_shot(assets, len(assets)):
        refs.setdefault(a["view"], str(char_assets.resolve_path(a["path"])))
    p = item.get("profile") or {}
    return char_mgr.CharacterProfile(
        key=item["key"],
        display_name=item["display_name"],
        description=item.get("description", ""),
        visual_tags=item.get("visual_tags", ""),
        ref_images=refs,
        compatible_styles=list(item.get("compatible_styles") or []),
        identity=char_mgr._load_identity(p.get("identity", {})),
        appearance=char_mgr._load_appearance(p.get("appearance", {})),
        wardrobe=char_mgr._load_wardrobe(p.get("wardrobe", {})),
        props=char_mgr._load_props(p.get("props", {})),
        voice=char_mgr._load_voice(p.get("voice", {})),
        builtin=False,
        kind=item.get("kind", "fictional"),
        deleted=bool(item.get("deleted")),
        workspace_id=item.get("workspace_id") or DEFAULT_WORKSPACE,
    )


def visible_profile(c: char_mgr.CharacterProfile) -> bool:
    """Examples are shared; a user-created character only shows in its own workspace."""
    return c.builtin or (c.workspace_id or DEFAULT_WORKSPACE) == current_workspace()


# ── reads ────────────────────────────────────────────────────────────────────


async def list_custom(include_deleted: bool = False, *, all_workspaces: bool = False) -> list[dict[str, Any]]:
    """The current workspace's characters (every workspace's for publishing to the pipeline)."""

    async def fn(sess):
        stmt = select(Character)
        if not all_workspaces:
            stmt = stmt.where(Character.workspace_id == current_workspace())
        if not include_deleted:
            stmt = stmt.where(Character.deleted_at.is_(None))
        rows = (await sess.execute(stmt)).scalars().all()
        return [_row_dict(r) for r in rows]

    items = await _with_db(fn)
    items.sort(key=lambda d: d["created_at"] or "")
    return items


async def get_custom(key: str, *, include_deleted: bool = False) -> dict[str, Any] | None:
    if not is_custom_key(key):
        return None

    async def fn(sess):
        row = await sess.get(Character, key)
        if row is None or (row.deleted_at is not None and not include_deleted):
            return None
        if (row.workspace_id or DEFAULT_WORKSPACE) != current_workspace():
            return None
        return _row_dict(row)

    return await _with_db(fn)


async def get_any(key: str) -> dict[str, Any] | None:
    """A live character, example or user-created (real people included, consent or not)."""
    if is_custom_key(key):
        return await get_custom(key)
    preset = char_mgr.get_character(key)
    if preset is not None and preset.builtin:
        return {**preset_dict(preset), "builtin": True}
    return None


async def profile_for(key: str) -> char_mgr.CharacterProfile | None:
    """CharacterProfile for a live character, whether or not it is published to the pipeline."""
    item = await get_custom(key)
    if item is None:
        preset = char_mgr.get_character(key)
        return preset if preset is not None and preset.builtin else None
    return to_profile(item, [a for a in await char_assets.list_assets(key) if a.get("enabled", True)])


async def _assert_unique_name(name: str, *, exclude_key: str = "") -> None:
    taken = {c.display_name for c in char_mgr.list_characters() if c.builtin}
    taken |= {c["display_name"] for c in await list_custom() if c["key"] != exclude_key}
    if name in taken:
        raise CharacterError(f"已经有叫「{name}」的角色了，换个名字吧")


# ── writes ───────────────────────────────────────────────────────────────────


async def create(data: dict, *, source_key: str | None = None) -> dict[str, Any]:
    clean = validate_input(data)
    await _assert_unique_name(clean["display_name"])
    key = new_key()

    async def fn(sess):
        row = Character(key=key, source_key=source_key, workspace_id=current_workspace(), **clean)
        sess.add(row)
        await sess.commit()
        await sess.refresh(row)
        return _row_dict(row)

    item = await _with_db(fn)
    await refresh()
    return item


async def update(key: str, data: dict) -> dict[str, Any]:
    if not is_custom_key(key):
        raise CharacterError("示例角色不能修改，请先复制一份再改")
    clean = validate_input(data, partial=True)
    if "display_name" in clean:
        await _assert_unique_name(clean["display_name"], exclude_key=key)

    async def fn(sess):
        row = await sess.get(Character, key)
        if row is None or row.deleted_at is not None or not _own(row):
            return None
        if clean.get("kind") and clean["kind"] != row.kind:
            # switching between fictional and real person invalidates any consent on record
            row.consent = None
        for k, v in clean.items():
            setattr(row, k, v)
        row.updated_at = _now()
        await sess.commit()
        await sess.refresh(row)
        return _row_dict(row)

    item = await _with_db(fn)
    if item is None:
        raise CharacterNotFound(key)
    await refresh()
    return item


async def copy(key: str) -> dict[str, Any]:
    """Duplicate an example or user character, reference images included. Consent is not copied."""
    src = await get_any(key)
    if src is None:
        raise CharacterNotFound(key)
    base = f"{src['display_name']}（副本）"
    names = {c.display_name for c in char_mgr.list_characters() if c.builtin}
    names |= {c["display_name"] for c in await list_custom()}
    name, n = base[:MAX_NAME], 2
    while name in names:
        name, n = f"{src['display_name']}（副本{n}）"[:MAX_NAME], n + 1
    item = await create(
        {
            "display_name": name,
            "description": src["description"],
            "visual_tags": src["visual_tags"] or name,
            "kind": src["kind"],
            "profile": src["profile"],
            "compatible_styles": src["compatible_styles"],
        },
        source_key=src["key"],
    )
    preset = None if is_custom_key(key) else char_mgr.get_character(key)
    if preset is not None:
        await char_assets.sync_from_yaml(preset)
    for a in await char_assets.list_assets(key):
        if a.get("enabled", True):
            path = str(char_assets.resolve_path(a["path"]))
            await char_assets.add_asset(item["key"], view=a["view"], path=path, source=a.get("source") or "upload")
    await refresh()
    return item


async def soft_delete(key: str) -> None:
    if not is_custom_key(key):
        raise CharacterError("示例角色不能删除")

    async def fn(sess):
        row = await sess.get(Character, key)
        if row is None or row.deleted_at is not None or not _own(row):
            return False
        row.deleted_at = _now()
        await sess.commit()
        return True

    if not await _with_db(fn):
        raise CharacterNotFound(key)
    await refresh()


async def record_consent(key: str, *, signer: str, scope: str, confirmed: bool,
                         filename: str, data: bytes) -> dict[str, Any]:
    """Store the signed authorization for a real person and publish the character."""
    item = await get_custom(key)
    if item is None:
        raise CharacterNotFound(key)
    if item["kind"] != "real_person":
        raise CharacterError("只有真人角色需要授权")
    if not confirmed:
        raise CharacterError("请确认已取得本人的单独书面同意")
    signer = _clean_text(signer, MAX_NAME, "授权人姓名")
    scope = _clean_text(scope, MAX_TEXT, "授权范围")
    if not signer or not scope:
        raise CharacterError("请填写授权人姓名和授权范围")
    ext = Path(filename or "").suffix.lower()
    if ext not in CONSENT_EXTS:
        raise CharacterError("授权文件只支持 pdf / jpg / png / webp")
    if not data or len(data) > MAX_CONSENT_BYTES:
        raise CharacterError("授权文件为空或超过 15MB")
    folder = char_assets.upload_dir(key) / "consent"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"consent_{uuid.uuid4().hex[:8]}{ext}"
    target.write_bytes(data)
    consent = {
        "signer": signer,
        "scope": scope,
        "file": str(target),
        "filename": Path(filename).name[:200],
        "confirmed_at": _now().isoformat(),
    }

    async def fn(sess):
        row = await sess.get(Character, key)
        if row is None or not _own(row):
            raise CharacterNotFound(key)
        row.consent = consent
        row.updated_at = _now()
        await sess.commit()
        await sess.refresh(row)
        return _row_dict(row)

    out = await _with_db(fn)
    await refresh()
    return out


# ── publishing to the pipeline ───────────────────────────────────────────────


async def refresh() -> int:
    """Load usable user characters (deleted ones too, for old projects) into character_manager."""
    global _last_refresh
    async with _refresh_lock:
        items = [i for i in await list_custom(include_deleted=True, all_workspaces=True) if usable(i)]
        keys = [i["key"] for i in items]

        async def fn(sess):
            if not keys:
                return []
            rows = (await sess.execute(
                select(CharacterAsset).where(CharacterAsset.character_key.in_(keys))
            )).scalars().all()
            return [char_assets._to_dict(r) for r in rows]

        assets = await _with_db(fn)
        by_key: dict[str, list[dict]] = {}
        for a in assets:
            if a.get("enabled", True):
                by_key.setdefault(a["character_key"], []).append(a)
        char_mgr.set_custom_characters([to_profile(i, by_key.get(i["key"], [])) for i in items])
        _last_refresh = time.monotonic()
        return len(items)


async def refresh_if_stale(ttl_sec: float = 10.0) -> None:
    """Cheap guard for async entry points; never raises (the examples still work without a DB)."""
    if time.monotonic() - _last_refresh < ttl_sec:
        return
    try:
        await refresh()
    except Exception as exc:  # noqa: BLE001
        log.warning("[角色] 读取自建角色失败，只能用示例角色：%s", exc)
