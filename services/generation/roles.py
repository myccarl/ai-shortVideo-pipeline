"""The project's lead character as a versioned input, next to products (subjects.py).

A storyboard freezes the paths of the character's portraits, and those files are never
rewritten: a new portrait in the library is a new file. So the version of a storyboard's
character is a digest of the images it points at, and comparing it with the library's
current images says whether shots were made with an older look. No model calls here.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from layers.L2_creative import character_manager as char_mgr
from services.generation import subjects


def _digest(main: str | None, refs: list[str]) -> str:
    hashes = []
    for path in [main, *refs]:
        try:
            hashes.append(subjects._image_hash(Path(path)) if path else "")
        except OSError:
            hashes.append("")
    return hashlib.sha256(json.dumps(hashes).encode()).hexdigest()[:16] if any(hashes) else ""


def version(review: dict[str, Any]) -> str:
    """The look this storyboard shoots with now; '' without a character or a portrait."""
    if not review.get("character_key"):
        return ""
    return _digest(review.get("character_ref_path"), review.get("ref_image_paths") or [])


async def latest(review: dict[str, Any] | None) -> dict[str, Any] | None:
    """The same character as it is in the library now.

    None when there is nothing to compare with: no character, one designed for this video
    only, a deleted one, or one without portraits. The frozen images stay usable then.
    """
    key = (review or {}).get("character_key")
    if not key:
        return None
    from layers.L3_visual.providers import registry
    from services.characters import assets, store

    await store.refresh_if_stale()
    profile = char_mgr.get_character(key)
    if profile is None or profile.key != key or profile.deleted or not store.visible_profile(profile):
        return None
    main = profile.best_ref_path()
    provider = review.get("video_provider") or registry.default_provider_name()
    refs = await assets.select_ref_images(profile, registry.get_capabilities(provider).max_ref_images)
    main = str(main) if main else None
    digest = _digest(main, refs)
    if not digest:
        return None
    return {"title": profile.display_name, "description": (profile.description or "").strip(),
            "version": digest, "ref_path": main, "ref_image_paths": refs}


def changed(review: dict[str, Any], now: dict[str, Any] | None) -> bool:
    return bool(now) and now["version"] != version(review)


async def refresh(review: dict[str, Any]) -> bool:
    """Shoot with the library's current portraits from here on. Finished takes are kept."""
    now = await latest(review)
    if not changed(review, now):
        return False
    review.update(character_ref_path=now["ref_path"], ref_image_paths=now["ref_image_paths"],
                  character_name=now["title"], character_description=now["description"])
    for clip in review.get("enriched_clips") or []:
        clip.pop("frame_pick", None)  # opening images picked earlier show the old look
    return True


def image_path(review: dict[str, Any]) -> str | None:
    """The portrait to show for the look in use."""
    paths = [review.get("character_ref_path"), *(review.get("ref_image_paths") or [])]
    return next((p for p in paths if p and Path(p).is_file()), None)


def public(review: dict[str, Any] | None, now: dict[str, Any] | None) -> dict[str, Any] | None:
    key = (review or {}).get("character_key")
    if not key:
        return None
    profile = char_mgr.get_character(key)
    used = version(review)
    return {
        "key": key,
        "title": review.get("character_name") or (profile.display_name if profile else "") or "本片主角",
        "description": review.get("character_description") or (
            (profile.description or "").strip() if profile else ""),
        # designed for this one video: not in the library, so it cannot be edited there
        "one_off": key.startswith("cast_"),
        "has_image": image_path(review) is not None,
        "version": used,
        "latest_version": now["version"] if now else used,
        "stale": changed(review, now),
    }
