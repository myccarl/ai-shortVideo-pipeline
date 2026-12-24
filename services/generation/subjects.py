"""Versioned references for the web storyboard: products, places and props. No model calls here.

Places and props come from materials.py and share everything a product has (frozen images,
versions, staleness). They differ in three ways: only products are scored for likeness, a
change of products never unlinks them, and they yield reference slots to products and the lead.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from config.settings import get_settings
from services.ecom import library
from services.generation import materials

Subject = dict[str, Any]


def _image_hash(path: Path) -> str:
    with path.open("rb") as image:
        return hashlib.file_digest(image, "sha256").hexdigest()


def _version(product: dict, image_hashes: list[str]) -> str:
    # Image order matters: the first photo is the primary reference.
    inputs = [product["title"], product.get("appearance") or "", image_hashes]
    return hashlib.sha256(json.dumps(inputs).encode()).hexdigest()


def _reference(pid: str) -> tuple[dict, list[tuple[Path, str]], str]:
    extra = materials.is_material(pid)
    product, names = (materials.reference if extra else library.product_reference)(pid)
    images = []
    for index, name in enumerate(names):
        source = (materials.image_path if extra else library.product_image_path)(pid, index)
        if source is None or source.name != name:
            raise ValueError("素材图片不可用，请重新上传" if extra else "商品图片不可用，请检查商品库后再试")
        images.append((source, _image_hash(source)))
    return product, images, _version(product, [digest for _, digest in images])


def _snapshot(pid: str, previous: Subject | None = None) -> Subject:
    product, images, version = _reference(pid)
    if previous and previous["version"] == version:
        return previous

    # The library replaces img0.* in place. Freeze the actual bytes as well
    # as the title, so a not-yet-shot clip cannot silently use a new photo.
    folder = (Path(get_settings().output_dir) / "subject_refs" / pid / version).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for source, digest in images:
        target = folder / source.name
        if not target.is_file():
            tmp = folder / uuid.uuid4().hex
            try:
                shutil.copyfile(source, tmp)
                if _image_hash(tmp) != digest:
                    raise ValueError("商品刚刚有更新，请重新同步")
                tmp.replace(target)
            finally:
                tmp.unlink(missing_ok=True)
        paths.append(str(target))
    return {"id": pid, "kind": product.get("kind") or "product", "title": product["title"], "category": product.get("category", ""),
            "appearance": product.get("appearance") or "", "version": version, "image_paths": paths}


def snapshots(ids: list[str]) -> list[Subject]:
    try:
        return [_snapshot(pid) for pid in dict.fromkeys(ids)]
    except library.LibraryNotFound:
        raise ValueError("商品不存在或不在当前工作区") from None


def latest_versions(items: list[Subject]) -> dict[str, str]:
    latest = {}
    for item in items:
        pid = item["id"]
        try:
            _, _, latest[pid] = _reference(pid)
        except (library.LibraryNotFound, FileNotFoundError, ValueError):
            pass  # A deleted product or missing photo leaves the saved snapshot usable.
    return latest


def public(items: list[Subject], latest: dict[str, str]) -> list[Subject]:
    result = []
    for item in items:
        version = latest.get(item["id"], item["version"])
        row = {k: item[k] for k in ("id", "kind", "title", "appearance", "version")}
        result.append({**row, "latest_version": version, "stale": version != item["version"]})
    return result


def refresh(review: dict, ids: list[str] | None = None) -> None:
    """Refresh all subjects explicitly, or just those used by a retake."""
    items = review.get("subjects") or []
    if not items:
        return
    updated = []
    for item in items:
        if ids is None or item["id"] in ids:
            try:
                item = _snapshot(item["id"], item)
            except library.LibraryNotFound:
                pass
        updated.append(item)
    replace(review, updated)


def replace(review: dict, items: list[Subject]) -> None:
    old = versions(review.get("subjects") or [])
    new = versions(items)
    goods_changed = {i for i in old if not materials.is_material(i)} != {
        i for i in new if not materials.is_material(i)}
    for clip in review.get("enriched_clips") or []:
        refs = clip.get("subject_refs") or []
        if old.keys() != new.keys():
            goods = default_refs(products(items)) if goods_changed else [
                r for r in refs if not materials.is_material(r)]
            clip["subject_refs"] = goods + [r for r in refs if materials.is_material(r) and r in new]
        if refs != clip.get("subject_refs", []) or any(old.get(pid) != new.get(pid) for pid in refs):
            # Keep paid options in the gallery, but don't implicitly re-use an old opening image.
            clip.pop("frame_pick", None)
    review["subjects"] = items


def products(items: list[Subject]) -> list[Subject]:
    return [s for s in items if not materials.is_material(s["id"])]


def _extras(items: list[Subject]) -> list[Subject]:
    return [s for s in items if materials.is_material(s["id"])]


def default_refs(items: list[Subject], text: str = "") -> list[str]:
    """A lone product or place is in every shot; otherwise places and props go where the text names them."""
    goods = products(items)
    places = [s for s in items if s["kind"] == "place"]
    return ([goods[0]["id"]] if len(goods) == 1 else []) + [
        s["id"] for s in _extras(items) if (places == [s]) or s["title"] in text]


def link(review: dict, subject_id: str, shots: list[int] | None = None) -> None:
    """Choose which shots show a place or prop. ``None`` connects the sensible ones."""
    item = next(s for s in review["subjects"] if s["id"] == subject_id)
    clips = review.get("enriched_clips") or []
    if shots is not None and any(not 0 <= i < len(clips) for i in shots):
        raise ValueError("镜头不存在")
    for i, clip in enumerate(clips):
        refs = list(clip.get("subject_refs") or [])
        if shots is None:
            peers = [s for s in review["subjects"] if s["kind"] == item["kind"]]
            wanted = subject_id in default_refs(peers, str(clip.get("scene_summary") or ""))
        else:
            wanted = i in shots
        if wanted == (subject_id in refs):
            continue
        clip["subject_refs"] = [*refs, subject_id] if wanted else [r for r in refs if r != subject_id]
        clip.pop("frame_pick", None)  # the opening image picked earlier shows the old set


def resolve_refs(
    items: list[Subject], refs: list[str] | None, visual: str | None, current: list[str] | None = None,
) -> list[str] | None:
    """An explicit selection, even [], wins. Only interpret @names on visual edits.

    Naming products replaces the shot's products; naming a place or prop adds it.
    """
    if refs is not None:
        if set(refs) - {s["id"] for s in items}:
            raise ValueError("镜头只能引用这个项目带上的商品和素材")
        return list(dict.fromkeys(refs))
    if not visual or "@" not in visual or not items:
        return None
    titles = {s["title"]: s["id"] for s in items}
    pattern = "@(" + "|".join(re.escape(t) for t in sorted(titles, key=len, reverse=True)) + ")"
    matches = re.findall(pattern, visual)
    if any(sum(s["title"] == t for s in items) > 1 for t in matches):
        raise ValueError("项目里有同名商品或素材，请直接勾选")
    named = [titles[t] for t in matches]
    if not named:
        return None
    kept = current or []
    goods = [r for r in named if not materials.is_material(r)] or [r for r in kept if not materials.is_material(r)]
    return list(dict.fromkeys(goods + [r for r in [*kept, *named] if materials.is_material(r)]))


def selected(review: dict, clip: dict) -> list[Subject]:
    by_id = {s["id"]: s for s in review.get("subjects") or []}
    return [by_id[pid] for pid in clip.get("subject_refs") or [] if pid in by_id]


def versions(items: list[Subject]) -> dict[str, str]:
    return {s["id"]: s["version"] for s in items}


def video_refs(items: list[Subject], characters: list[str], limit: int) -> list[str]:
    if not items:
        return list(characters)
    # Give each product a main image before filling spare slots with other views.
    def by_turns(group: list[Subject]) -> list[str]:
        images = [s["image_paths"] for s in group]
        return [g[i] for i in range(max(map(len, images), default=0)) for g in images if i < len(g)]

    goods, extras = products(items), _extras(items)
    if not extras:
        return (by_turns(goods) + characters)[:max(0, limit)]
    # The product and the lead must stay recognisable, so each keeps a slot ahead of the set.
    main = [s["image_paths"][0] for s in goods if s["image_paths"]] + characters[:1]
    main += [s["image_paths"][0] for s in extras if s["image_paths"]]
    return list(dict.fromkeys(main + by_turns(goods) + characters + by_turns(extras)))[:max(0, limit)]


def frame_ref(items: list[Subject], review: dict, enabled: bool) -> str | None:
    character = review.get("character_ref_path")
    if character or review.get("ref_image_paths") or not enabled:
        return character
    return next((s["image_paths"][0] for s in products(items) + _extras(items) if s["image_paths"]), character)


def prompt(base: str, items: list[Subject]) -> str:
    parts = [base] if base else []
    for kind, label in (("product", "商品："), ("place", "场景："), ("prop", "道具：")):
        group = [s for s in items if s.get("kind", "product") == kind]
        if group:
            # Split the allowance fairly so a long first description cannot hide the others.
            budget = (120 - len(label) - len(group)) // len(group)
            parts.append(label + "；".join(f"{s['title']} {s['appearance']}".strip()[:budget] for s in group))
    return "，".join(parts)
