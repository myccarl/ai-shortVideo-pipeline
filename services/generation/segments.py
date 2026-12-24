"""Re-shooting a few seconds inside one take: which part can be replaced, by which model, for how much."""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from layers.L3_visual import clip_splice
from layers.L3_visual.providers import registry
from services.generation import finals, graph

# A shorter remainder is not worth keeping: that is re-shooting the whole shot.
MIN_KEPT_SEC = 0.5
# A window this close to the end runs to the end.
SNAP_SEC = 0.25
# Takes the same credentials as the Kling models that cannot end on a given picture.
MIDDLE_HELPER = "kling3"


class Unavailable(ValueError):
    """The part cannot be re-shot; the message says why."""


def take_of(clip: dict[str, Any], version: int | None) -> dict[str, Any]:
    n = version or graph.current(clip)
    take = next((v for v in clip.get("versions") or [] if int(v.get("n") or 0) == n), None)
    if not take or not os.path.isfile(str(take.get("path") or "")):
        raise Unavailable("没有这一版视频")
    if take.get("blind"):
        raise Unavailable("盲选结束后才能重拍片段")
    if finals.is_draft(take):
        raise Unavailable("这一版是样片，先出正片再重拍片段")
    return take


def _provider(take: dict[str, Any], fallback: str) -> str:
    name = (take.get("inputs") or {}).get("provider") or fallback
    try:
        registry.get_capabilities(name)
        return name
    except KeyError:
        return fallback


def shooter(provider: str, to_end: bool) -> str:
    """The model that shoots the part ("" = none can). A part inside the shot has to end on a given
    picture; the models that cannot do that leave it to one that can."""
    if to_end or registry.get_capabilities(provider).end_frame:
        return provider
    if provider.startswith("kling") and registry.is_available(MIDDLE_HELPER):
        return MIDDLE_HELPER
    return ""


def _lengths(provider: str, duration: float) -> list[int]:
    if not provider:
        return []
    return [d for d in sorted(registry.get_capabilities(provider).durations) if d <= duration - MIN_KEPT_SEC]


def plan(clip: dict[str, Any], fallback: str, version: int | None = None,
         start: float | None = None, length: int | None = None) -> dict[str, Any]:
    """Quote for one window. Without ``start`` / ``length``: the shortest part up to the end."""
    take = take_of(clip, version)
    try:
        fps, total = clip_splice.frame_rate(take["path"])
    except Exception as exc:  # noqa: BLE001 - unreadable file
        raise Unavailable("这一版视频读不出来") from exc
    duration = total / fps
    own = _provider(take, fallback)
    tail, middle = _lengths(own, duration), _lengths(shooter(own, False), duration)
    if not tail and not middle:
        shortest = min(registry.get_capabilities(own).durations)
        raise Unavailable(f"这个镜头太短：模型一次最少拍 {shortest} 秒，直接重拍整个镜头更合适")
    length = length or min(tail + middle)
    latest = duration - length
    start = latest if start is None else max(0.0, float(start))
    to_end = start >= latest - SNAP_SEC
    if length not in (tail if to_end else middle):
        raise Unavailable("这个位置拍不了这么长的片段，换个长度或位置")
    provider = shooter(own, to_end)
    count = round(length * fps)
    first = total - count if to_end else round(start * fps)
    # A full-resolution final needs a part just as sharp.
    tier = "final" if (take.get("inputs") or {}).get("tier") == "final" else ""
    caps = registry.get_capabilities(provider)
    result = {
        "version": int(take["n"]),
        "duration_sec": round(duration, 3),
        "start_sec": round(first / fps, 3),
        "end_sec": round((first + count) / fps, 3),
        "length_sec": length,
        "to_end": to_end,
        # what can be picked: parts that run to the end, and parts anywhere inside the shot
        "tail_lengths": tail,
        "middle_lengths": middle,
        "provider": provider,
        "provider_label": caps.label,
        "other_model": provider != own,
        "cost_cny": round(registry.estimate_cost(provider, length, tier), 2),
    }
    signature = json.dumps([result, tier, len(clip["versions"]), clip.get("clip_no")], sort_keys=True).encode()
    return {**result, "plan_id": hashlib.sha256(signature).hexdigest(),
            "frames": [first, first + count], "tier": tier}


def note(quote: dict[str, Any], change: str) -> str:
    return f"重拍 {quote['start_sec']:.1f}–{quote['end_sec']:.1f} 秒：{change}"
