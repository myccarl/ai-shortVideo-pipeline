"""Pure projection of the selected takes and their recorded dependencies."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Kind = Literal["subject", "chain", "final"]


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
            return "用的是旧商品图"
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


def composition(review: dict) -> dict[str, int]:
    # String keys survive a JSON round trip without changing identity.
    return {
        str(c.get("clip_no") or i + 1): version
        for i, c in enumerate(review.get("enriched_clips") or [])
        if (version := current(c))
    }


def build(review: dict[str, Any], latest_subjects: dict[str, str]) -> Graph:
    g = Graph()
    for item in review.get("subjects") or []:
        pid = item["id"]
        g.nodes[f"subject:{pid}"] = latest_subjects.get(pid)
    composed = review.get("composed_from")
    if composed is not None or "final_stale" in review:
        g.nodes["final"] = review.get("final_version")
        g.legacy_final_stale = composed is None and bool(review.get("final_stale"))
    for i, clip in enumerate(review.get("enriched_clips") or []):
        key = f"shot:{i}"
        n = current(clip)
        g.nodes[key] = n or None
        number = int(clip.get("clip_no") or i + 1)
        g.clip_numbers[key] = number
        take = next((v for v in clip.get("versions") or [] if int(v.get("n") or 0) == n), {})
        if i and clip.get("current_version") and take.get("first_frame_source") == "chain":
            g.edges.append(Edge(f"shot:{i - 1}", key, "chain", int(take.get("chained_from") or 0) or None))
        used = take.get("subject_versions") or {}
        for pid in clip.get("subject_refs", used) or []:
            source = f"subject:{pid}"
            g.nodes[source] = latest_subjects.get(pid)
            g.edges.append(Edge(source, key, "subject", used.get(pid)))
        if "final" in g.nodes:
            recorded = composed.get(str(number), composed.get(number)) if composed else None
            g.edges.append(Edge(key, "final", "final", int(recorded or 0) or None))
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
