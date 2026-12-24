"""Full-resolution finals from draft takes: which shots can have one, and for how much."""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from layers.L3_visual.providers import registry
from services.generation import graph


def in_use(clip: dict[str, Any]) -> dict[str, Any]:
    n = graph.current(clip)
    return next((v for v in clip.get("versions") or [] if int(v.get("n") or 0) == n), {})


def is_draft(take: dict[str, Any]) -> bool:
    return (take.get("inputs") or {}).get("tier") == "draft"


def reason(clip: dict[str, Any], take: dict[str, Any]) -> str:
    """Why this draft cannot be made into a final ("" = it can)."""
    inputs = take.get("inputs") or {}
    if any(v.get("draft_of") == take.get("n") for v in clip.get("versions") or []):
        return "made"  # never pay twice for the same picture
    if not is_draft(take) or not inputs.get("draft_task_id"):
        return "unavailable"
    if float(inputs.get("draft_expires_at") or 0) <= time.time():
        return "expired"
    try:
        return "" if registry.get_capabilities(inputs.get("provider")).drafts else "unavailable"
    except KeyError:
        return "unavailable"


def plan(
    review: dict[str, Any], latest: dict[str, str], character: str | None, recompose_cny: float,
    only: list[int] | None = None,
) -> dict[str, Any]:
    """Every shot whose take in use is a draft, plus making the film again with the finals."""
    projection = graph.build(review, latest, character)
    changed = graph.stale(projection)
    items: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for i, clip in enumerate(review.get("enriched_clips") or []):
        take = in_use(clip)
        if not is_draft(take):
            continue
        # A shot waiting for a retake would only have its outdated picture made sharper.
        why = reason(clip, take) or ("changed" if changed.get(f"shot:{i}") else "")
        if why:
            skipped.append({"index": i, "reason": why})
            continue
        inputs = take["inputs"]
        items.append({"kind": "finish", "index": i, "version": take["n"], "reasons": [],
                      "selected": only is None or i in only,
                      "cost_cny": round(registry.estimate_cost(inputs["provider"], inputs["duration_sec"], "final"), 2)})
    chosen = [i for i in items if i["selected"]]
    if chosen:
        chosen.append({"kind": "recompose", "reasons": ["final"], "cost_cny": recompose_cny})
    signature = json.dumps([chosen, projection.nodes], sort_keys=True).encode()
    return {
        "shots": items,
        "items": chosen,
        "skipped": skipped,
        "total_cny": round(sum(i["cost_cny"] for i in chosen), 2),
        "plan_id": hashlib.sha256(signature).hexdigest(),
    }
