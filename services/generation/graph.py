"""Pure projection of the selected takes and their recorded dependencies."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal

from services.generation.materials import is_material

Kind = Literal["subject", "character", "chain", "final", "script", "voice", "captions"]
# Inputs of the final cut besides the shots: made once per composition, from the narration.
SOUNDTRACK: tuple[Kind, ...] = ("voice", "captions")


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    kind: Kind
    used: str | int | None


@dataclass(frozen=True)
class Reason:
    kind: Kind
    subject_id: str | None = None
    clip_no: int | None = None

    @property
    def message(self) -> str:
        if self.kind == "chain":
            return "接不上上一镜"
        if self.kind == "subject":
            return "场景或道具有更新" if is_material(self.subject_id) else "用的是旧商品图"
        if self.kind == "character":
            return "用的是旧定妆照"
        if self.kind == "script":
            return "画面描述改了"
        if self.kind == "voice":
            return "旁白改了，要重新配音"
        if self.kind == "captions":
            return "字幕要更新"
        return f"镜头 {self.clip_no} 有更新" if self.clip_no else "成片要重新合成"


@dataclass
class Graph:
    # Shot IDs use the API's zero-based index. Composition records use clip_no.
    nodes: dict[str, str | int | None] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    clip_numbers: dict[str, int] = field(default_factory=dict)
    legacy_final_stale: bool = False


def current(clip: dict) -> int:
    return int(clip.get("current_version") or len(clip.get("versions") or []))


def ending(clip: dict, n: int | None) -> int | None:
    """The take whose closing picture take ``n`` still has: a final keeps its draft's, and a take with
    only a part inside it re-shot keeps the original's. What follows one follows the other too."""
    take = next((v for v in clip.get("versions") or [] if int(v.get("n") or 0) == n), {})
    return int(take.get("ends_like") or take.get("draft_of") or n or 0) or None


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def script_version(clip: dict) -> str:
    """What the shot is told to show. Re-shoot notes change the prompts, not this."""
    return _digest(str(clip.get("scene_summary") or "").strip())


def used_version(used: dict, subject_id: str, shot: bool) -> str | None:
    """A place or prop linked after the shot was made is not in the picture yet: "" flags it.
    Products cannot be linked late, so a missing record there only means an old take."""
    return used.get(subject_id) or ("" if shot and is_material(subject_id) else None)


def soundtrack(review: dict) -> dict[str, str]:
    """Versions of the narration audio and the subtitles a composition would use now."""
    text = str(review.get("narration_text") or "").strip()
    return {
        "voice": _digest([text, str(review.get("voice_key") or "")]),
        # Composition re-times the subtitles against the audio; their source is the text and the
        # shot lengths, so the timings it writes back must not count as a change.
        "captions": _digest([text, [int(c.get("duration_sec") or 5) for c in review.get("enriched_clips") or []]]),
    }


def composition(review: dict) -> dict[str, int]:
    # String keys survive a JSON round trip without changing identity.
    return {
        str(c.get("clip_no") or i + 1): version
        for i, c in enumerate(review.get("enriched_clips") or [])
        if (version := current(c))
    }


def build(review: dict[str, Any], latest_subjects: dict[str, str], latest_character: str | None = None) -> Graph:
    """``latest_character``: version of the lead's portraits in the library (roles.latest).
    Without it the character is left out, so nothing is ever flagged by guesswork."""
    g = Graph()
    if latest_character:
        g.nodes["character"] = latest_character
    for item in review.get("subjects") or []:
        pid = item["id"]
        g.nodes[f"subject:{pid}"] = latest_subjects.get(pid)
    composed = review.get("composed_from")
    if composed is not None or "final_stale" in review:
        g.nodes["final"] = review.get("final_version")
        g.legacy_final_stale = composed is None and bool(review.get("legacy_final_stale", review.get("final_stale")))
    for i, clip in enumerate(review.get("enriched_clips") or []):
        key = f"shot:{i}"
        n = current(clip)
        g.nodes[key] = n or None
        number = int(clip.get("clip_no") or i + 1)
        g.clip_numbers[key] = number
        take = next((v for v in clip.get("versions") or [] if int(v.get("n") or 0) == n), {})
        if take.get("script"):
            # Takes shot before scripts were recorded have no source, so they are never flagged.
            source = f"script:{i}"
            g.nodes[source] = script_version(clip)
            g.clip_numbers[source] = number
            g.edges.append(Edge(source, key, "script", take["script"]))
        if i and clip.get("current_version") and take.get("first_frame_source") == "chain":
            used_take = int(take.get("chained_from") or 0) or None
            before = review["enriched_clips"][i - 1]
            now_take = current(before) or None
            if used_take and now_take and ending(before, used_take) == ending(before, now_take):
                used_take = now_take
            g.edges.append(Edge(f"shot:{i - 1}", key, "chain", used_take))
        if latest_character and take.get("character_version"):
            g.edges.append(Edge("character", key, "character", take["character_version"]))
        used = take.get("subject_versions") or {}
        for pid in clip.get("subject_refs", used) or []:
            source = f"subject:{pid}"
            g.nodes[source] = latest_subjects.get(pid)
            g.edges.append(Edge(source, key, "subject", used_version(used, pid, bool(take))))
        if "final" in g.nodes:
            recorded = composed.get(str(number), composed.get(number)) if composed else None
            g.edges.append(Edge(key, "final", "final", int(recorded or 0) or None))
    if "final" in g.nodes:
        now = soundtrack(review)
        for kind in SOUNDTRACK:
            if used := review.get(f"composed_{kind}"):
                g.nodes[kind] = now[kind]
                g.edges.append(Edge(kind, "final", kind, used))
    return g


def stale(g: Graph) -> dict[str, list[Reason]]:
    """Only recorded mismatches. An unchanged take still matches an existing cut."""
    result = {"final": [Reason("final")]} if g.legacy_final_stale else {}
    for edge in g.edges:
        actual = g.nodes[edge.source]
        if actual is None or edge.used is None or edge.used == actual:
            continue
        result.setdefault(edge.target, []).append(Reason(
            edge.kind, edge.source.removeprefix("subject:") if edge.kind == "subject" else None,
            g.clip_numbers.get(edge.source),
        ))
    return result


def planned_changes(g: Graph) -> dict[str, list[Reason]]:
    """Forecast automatic selection in shot order, including downstream chained takes."""
    result = stale(g)
    for edge in g.edges:
        if edge.kind == "subject" or edge.used is None or edge.source not in result:
            continue
        reason = Reason(edge.kind, clip_no=g.clip_numbers[edge.source])
        reasons = result.setdefault(edge.target, [])
        if reason not in reasons:
            reasons.append(reason)
    return result
