"""Opening images made from the shots themselves: a still from any take, and edits of an image.

Both end up next to the shot's other opening images (``frame_options``) and are used the same
way. A still is free; an edit is one image. The image it was made from is always kept.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime
from typing import Any

from config.settings import get_settings
from layers.L3_visual import image_to_video as i2v_mod
from layers.L3_visual.providers.image_backends import get_image_backend
from services.generation import frame_review, roles, subjects

EDIT_RULE = (
    "Edit the reference image. Keep its composition, framing, people, products, lighting and every "
    "other detail exactly as they are. Change only this: "
)


def editor_ready() -> bool:
    """Whether the chosen image model really works from the source image.

    Several models ignore a reference image: they would charge for an unrelated picture.
    """
    cfg = get_settings()
    backend = get_image_backend(cfg.visual_image_provider)
    return backend is not None and backend.edits(cfg)


def find(clip: dict[str, Any], n: int) -> dict[str, Any] | None:
    return next((o for o in clip.get("frame_options") or []
                 if int(o.get("n") or 0) == int(n) and os.path.isfile(str(o.get("path") or ""))), None)


def _next(review: dict[str, Any], index: int) -> tuple[int, str]:
    clip = review["enriched_clips"][index]
    n = max((int(o.get("n") or 0) for o in clip.get("frame_options") or []), default=0) + 1
    while True:  # a failed batch keeps its numbers, and may have left files behind
        path = os.path.join(review["output_dir"], f"clip_{int(clip.get('clip_no') or index + 1):02d}_frame_v{n}.png")
        if not os.path.exists(path):
            return n, path
        n += 1


def _append(review: dict[str, Any], index: int, record: dict[str, Any]) -> dict[str, Any]:
    clip = review["enriched_clips"][index]
    record = {"score": None, "artifact": False, "note": "", "cost_cny": 0.0, **record,
              "created_at": datetime.now().isoformat(timespec="seconds")}
    clip["frame_options"] = [*(clip.get("frame_options") or []), record]
    return record


async def grab(review: dict[str, Any], index: int, source: int, version: int, time_sec: float) -> dict[str, Any]:
    """Keep the picture at ``time_sec`` of a take of shot ``source`` for shot ``index``. Free."""
    clips = review["enriched_clips"]
    take = next((v for v in clips[source].get("versions") or [] if int(v.get("n") or 0) == int(version)), None)
    if not take or not os.path.isfile(str(take.get("path") or "")):
        raise LookupError(f"第 {source + 1} 段没有 v{version}")
    n, path = _next(review, index)
    at = await asyncio.to_thread(i2v_mod.extract_frame, take["path"], float(time_sec), path)
    return _append(review, index, {"n": n, "path": path, "origin": {
        "type": "grab", "shot": source, "version": int(version), "time": round(at, 2)}})


async def draw(review: dict[str, Any], index: int, n: int, note: str, aspect_ratio: str) -> dict[str, Any]:
    """Paid: one edited copy of option ``n``. Returns the record, not yet added to the shot."""
    option = find(review["enriched_clips"][index], n)
    if not option:
        raise LookupError(f"第 {index + 1} 段没有第 {n} 张首帧")
    number, path = _next(review, index)
    result = await i2v_mod.generate_image(
        prompt=EDIT_RULE + note, output_path=path, aspect_ratio=aspect_ratio, character_ref_path=option["path"],
    )
    if not os.path.isfile(path):
        raise RuntimeError("改图没有返回图片")
    record = {"n": number, "path": path, "note": note, "origin": {"type": "edit", "from": int(n)}}
    if str(getattr(result, "model", "")).startswith("fake"):
        record["simulated"] = True
    return record


def keep(review: dict[str, Any], index: int, record: dict[str, Any], cost_cny: float) -> dict[str, Any]:
    review["spent_cny"] = round(float(review.get("spent_cny") or 0) + cost_cny, 4)
    return _append(review, index, {**record, "cost_cny": cost_cny})


def used_pick(take: dict[str, Any]) -> int:
    """Number of the opening image a take was made from (0 = not a picked one)."""
    label = str((take.get("inputs") or {}).get("first_frame") or "")
    return int(label.removeprefix("picked:#")) if label.startswith("picked:#") else 0


async def check_usable(review: dict[str, Any], clip: dict[str, Any]) -> None:
    """A retake takes the newest goods and character pictures first, which drops the picked image."""
    latest = subjects.latest_versions(subjects.selected(review, clip))
    if frame_review.outdated(review, clip, latest) or roles.changed(review, await roles.latest(review)):
        raise ValueError("商品、角色或素材的图有更新，请先同步到项目，再选这张首帧")
