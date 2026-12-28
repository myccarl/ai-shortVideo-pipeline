"""Write-only shadow of web reviews. Business reads still use ConversationState."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import select, text

import db.connection as connection
from config.settings import get_settings
from db.models import ConversationState, GraphEdge, GraphNode, GraphVersion, WebProject
from services.accounts.context import current_workspace
from services.generation import graph, subjects
from services.generation.project_scope import is_commercial
from services.generation.state import _is_postgresql_session

log = logging.getLogger(__name__)
REVIEW_KEYS = ("pending_visual_clip_review", "prepared_storyboard", "completed_review")


@dataclass
class Snapshot:
    nodes: dict[str, str | None] = field(default_factory=dict)
    versions: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    edges: set[tuple[str, str, str]] = field(default_factory=set)
    clip_numbers: dict[str, int] = field(default_factory=dict)


def review_of(payload: dict) -> dict:
    for key in REVIEW_KEYS:
        if payload.get(key):
            review = payload[key]
            if key == "completed_review":
                return {**review, "last_video_path": payload.get("last_video_path") or review.get("last_video_path")}
            return review
    return {}


def _file_ref(path: str | None, roots: tuple[str, ...]) -> str | None:
    if not path:
        return None
    ref = PurePosixPath(str(path).replace("\\", "/"))
    for root in roots:
        base = PurePosixPath(root.replace("\\", "/"))
        if root and ref.is_relative_to(base):
            ref = ref.relative_to(base)
            break
    if ref.is_absolute() or ":" in str(ref) or ".." in ref.parts or str(ref) == ".":
        return None
    return str(ref)


def _clean(value: Any, root: str) -> Any:
    """Even free-form notes and nested provider metadata can contain local paths."""
    if isinstance(value, dict):
        return {k: _clean(v, root) for k, v in value.items()
                if not str(k).endswith(("_path", "_paths")) and k not in ("path", "paths", "output_dir")}
    if isinstance(value, list):
        return [_clean(v, root) for v in value]
    if isinstance(value, str):
        if root:
            value = value.replace(root, "[output]")
        return re.sub(r"(?<![\w:/])(?:/|[A-Za-z]:[\\/])[^\s]+", "[file]", value)
    return value


def project(
    review: dict, latest_subjects: dict[str, str], *, output_dir: str = "", aliases: tuple[str, ...] = (),
) -> Snapshot:
    """Pure projection. The project keeps its frozen subject; live hashes are overlaid on read."""
    output_dir = str(output_dir)
    snap = Snapshot()
    active = graph.build(review, latest_subjects)
    snap.clip_numbers = active.clip_numbers
    snap.edges = {(e.source, e.target, e.kind) for e in active.edges}
    for key, label in active.nodes.items():
        snap.nodes[key] = str(label) if label is not None else None

    def version(key, label, record, inputs, upstream=None, *, picked=False):
        amount = record.get("cost_cny", record.get("cost"))
        if review.get("commercial_source_id") and record.get("asset_id"):
            # Immutable copies are addressed only by opaque asset IDs, never output paths.
            inputs = {**inputs, "asset_id": record["asset_id"]}
        snap.versions[key, str(label)] = {
            "inputs": _clean(inputs, output_dir),
            "upstream": upstream or {},
            "cost_cny": Decimal(str(amount)).quantize(Decimal("0.0001")) if amount is not None else None,
            "score": record.get("score"),
            "picked": picked,
            "note": _clean(record.get("note") or "", output_dir),
            "file_ref": _file_ref(record.get("path"), (output_dir, *aliases)),
        }

    for item in review.get("subjects") or []:
        key = f"subject:{item['id']}"
        label = item.get("version")
        snap.nodes[key] = label
        if label:
            images = item.get("image_paths") or []
            version(key, label, {"path": images[0] if images else None},
                    {k: item.get(k) or "" for k in ("title", "appearance")})

    picks = {(p.get("clip_no"), p.get("picked")) for p in review.get("frame_picks") or []}
    for i, clip in enumerate(review.get("enriched_clips") or []):
        shot, frame = f"shot:{i}", f"frame:{i}"
        options = clip.get("frame_options") or []
        pick = clip.get("frame_pick")
        if options:
            snap.nodes[frame] = f"#{pick}" if pick else None
            snap.edges.add((frame, shot, "derive"))
        for opt in options:
            n = opt["n"]
            version(frame, f"#{n}", opt, {"artifact": bool(opt.get("artifact"))},
                    picked=n == pick or (snap.clip_numbers[shot], n) in picks)
        for take in clip.get("versions") or []:
            inputs = dict(take.get("inputs") or {})
            source = take.get("first_frame_source")
            inputs.update(first_frame_source=source, chained_from=take.get("chained_from"))
            upstream = {f"subject:{pid}": str(label)
                        for pid, label in (take.get("subject_versions") or {}).items() if label}
            if i and source == "chain" and clip.get("current_version"):
                prev = f"shot:{i - 1}"
                snap.edges.add((prev, shot, "chain"))
                if take.get("chained_from"):
                    upstream[prev] = str(take["chained_from"])
            if str(inputs.get("first_frame", "")).startswith("picked:#"):
                upstream[frame] = inputs["first_frame"].split(":", 1)[1]
            if take.get("script"):
                upstream[f"script:{i}"] = str(take["script"])
            version(shot, take["n"], take, inputs, upstream)
        script = f"script:{i}"
        if script in snap.nodes:
            version(script, snap.nodes[script], {}, {"text": str(clip.get("scene_summary") or "")})

    if "voice" in snap.nodes:
        version("voice", snap.nodes["voice"], {},
                {"text": str(review.get("narration_text") or ""), "voice_key": str(review.get("voice_key") or "")})
    if "captions" in snap.nodes:
        version("captions", snap.nodes["captions"], {}, {"count": len(review.get("timed_captions") or [])})

    if "final" in snap.nodes:
        label = snap.nodes["final"] or "legacy"
        snap.nodes["final"] = label
        used = {e.source: str(e.used) for e in active.edges if e.target == "final" and e.used is not None}
        version("final", label, {"path": review.get("last_video_path"), "asset_id": review.get("final_asset_id")},
                {"legacy_final_stale": active.legacy_final_stale, "final_version": review.get("final_version")}, used)
    return snap


def _snapshot(review: dict, latest: dict[str, str]) -> Snapshot:
    # Products use resolved paths; video/frames may use the configured relative
    # directory or an absolute path through a symlink (e.g. /tmp on macOS).
    root = get_settings().output_dir
    return project(review, latest, output_dir=str(root.resolve()), aliases=(str(root.absolute()), str(root)))


async def _owner(db, project_id: str) -> WebProject:
    owner = await db.get(WebProject, project_id)
    if not owner or owner.workspace_id != current_workspace():
        raise LookupError("项目不存在")
    return owner


async def _review(db, owner: WebProject) -> dict:
    row = await db.get(ConversationState, owner.conversation_id)
    return review_of(row.payload if row else {})


async def _rows(db, owner: WebProject):
    ws, pid = owner.workspace_id, owner.id
    nodes = (await db.execute(select(GraphNode).where(
        GraphNode.project_id == pid, GraphNode.workspace_id == ws
    ))).scalars().all()
    versions = (await db.execute(select(GraphVersion).join(GraphNode, GraphVersion.node_id == GraphNode.id).where(
        GraphNode.project_id == pid, GraphNode.workspace_id == ws, GraphVersion.workspace_id == ws
    ))).scalars().all()
    edges = (await db.execute(select(GraphEdge).where(
        GraphEdge.project_id == pid, GraphEdge.workspace_id == ws
    ))).scalars().all()
    return nodes, versions, edges


async def _write(db, owner: WebProject, snap: Snapshot) -> None:
    nodes, versions, edges = await _rows(db, owner)
    by_key = {node.key: node for node in nodes}
    for node in nodes:
        if node.key not in snap.nodes:
            node.active = False
            node.current_version_id = None
    for key in snap.nodes:
        if key not in by_key:
            node = GraphNode(project_id=owner.id, workspace_id=owner.workspace_id, key=key, kind=key.split(":")[0])
            db.add(node)
            by_key[key] = node
        by_key[key].active = True
        by_key[key].clip_no = snap.clip_numbers.get(key)
    await db.flush()  # allocate node IDs before the two sides of the FK cycle
    by_label = {(v.node_id, v.label): v for v in versions}
    for (key, label), values in snap.versions.items():
        nid = by_key[key].id
        row = by_label.get((nid, label))
        if row is None:
            row = GraphVersion(node_id=nid, workspace_id=owner.workspace_id, label=label)
            by_label[nid, label] = row
            db.add(row)
        for attr, value in values.items():
            setattr(row, attr, value)
    await db.flush()
    for key, label in snap.nodes.items():
        node = by_key[key]
        selected = by_label.get((node.id, label))
        node.current_version_id = selected.id if selected else None
    wanted = {(by_key[src].id, by_key[dst].id, kind) for src, dst, kind in snap.edges}
    for edge in edges:
        identity = (edge.source_node_id, edge.target_node_id, edge.kind)
        if identity in wanted:
            wanted.remove(identity)
        else:
            await db.delete(edge)
    for src, dst, kind in wanted:
        db.add(GraphEdge(project_id=owner.id, workspace_id=owner.workspace_id,
                         source_node_id=src, target_node_id=dst, kind=kind))


async def sync(
    project_id: str, review: dict | None = None, latest_subjects: dict | None = None,
    *, factory=None, committed: dict | None = None,
) -> None:
    """One transaction per project. Queued and backfill writes reread committed state under the lock."""
    factory = factory or connection.get_session_factory()
    async with factory() as db:
        if _is_postgresql_session(db):
            # Never lock the live project or conversation for a shadow write.
            await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": "graph:" + project_id})
        owner = await _owner(db, project_id)
        if is_commercial(owner):
            # A late legacy sync cannot replace the evidence imported with the order.
            review = await _review(db, owner)
            if not review.get("commercial_source_id"):
                raise LookupError("商业稿来源缺失")
            committed = None
        elif review is None:
            review = await _review(db, owner)
        snap = _snapshot(review, latest_subjects or {})
        if committed:
            # A second commit may have replaced the first cut before this task ran.
            # Archive both, but leave the pointers on the latest durable review.
            previous = _snapshot(committed, {})
            if previous != snap:
                await _write(db, owner, previous)
                await db.flush()
        await _write(db, owner, snap)
        await db.commit()


_tasks: dict[asyncio.Task, str] = {}


def enqueue(project_id: str, factory, committed: dict) -> None:
    async def write():
        try:
            async with asyncio.timeout(5):
                await sync(project_id, factory=factory, committed=committed)
        except Exception as exc:
            # Do not log bound SQL parameters (prompts, file references).
            log.warning("graph sync failed project=%s error=%s", project_id, type(exc).__name__)

    task = asyncio.create_task(write())
    _tasks[task] = project_id
    task.add_done_callback(_tasks.pop)


async def drain(project_id: str | None = None) -> None:
    """Wait for commits already scheduled in this loop without cancelling them on client disconnect."""
    pending = [task for task, pid in _tasks.items()
               if task.get_loop() is asyncio.get_running_loop() and (project_id is None or pid == project_id)]
    if pending:
        await asyncio.gather(*(asyncio.shield(task) for task in pending))


def _read_snapshot(rows) -> Snapshot:
    nodes, versions, edges = rows
    keys = {n.id: n.key for n in nodes}
    labels = {(v.node_id, v.id): v.label for v in versions}
    snap = Snapshot()
    for node in nodes:
        if node.active:
            snap.nodes[node.key] = labels.get((node.id, node.current_version_id))
            if node.clip_no is not None:
                snap.clip_numbers[node.key] = node.clip_no
    for v in versions:
        snap.versions[keys[v.node_id], v.label] = {
            attr: getattr(v, attr) for attr in ("inputs", "upstream", "cost_cny", "score", "picked", "note", "file_ref")
        }
    snap.edges = {(keys[e.source_node_id], keys[e.target_node_id], e.kind) for e in edges}
    return snap


def _as_graph(snap: Snapshot, latest: dict[str, str]) -> graph.Graph:
    """Restore the 3a view: frames and the dependencies of unselected takes stay in storage."""
    g = graph.Graph(clip_numbers=snap.clip_numbers)
    for key, label in snap.nodes.items():
        if key.startswith("subject:"):
            g.nodes[key] = latest.get(key.removeprefix("subject:"))
        elif key.startswith("shot:"):
            g.nodes[key] = int(label) if label else None
        elif key.startswith("script:") or key in graph.SOUNDTRACK:
            g.nodes[key] = label
        elif key == "final":
            inputs = snap.versions.get((key, label), {}).get("inputs", {})
            g.nodes[key] = label if label != "legacy" else inputs.get("final_version")
            g.legacy_final_stale = bool(inputs.get("legacy_final_stale"))
    # Preserve forward traversal for graph.planned_changes, even for 10+ shots.
    def edge_order(edge):
        source, target, kind = edge
        return (g.clip_numbers.get(target, float("inf")), kind, g.clip_numbers.get(source, 0), source)

    for source, target, kind in sorted(snap.edges, key=edge_order):
        if kind == "derive" or source not in g.nodes or target not in g.nodes:
            continue
        take = snap.versions.get((target, snap.nodes[target]), {})
        if kind == "chain" and take.get("inputs", {}).get("first_frame_source") != "chain":
            continue
        used = take.get("upstream", {}).get(source)
        if kind == "subject":
            used = graph.used_version({source.removeprefix("subject:"): used}, source.removeprefix("subject:"), bool(take))
        if kind in ("chain", "final") and used is not None:
            used = int(used)
        g.edges.append(graph.Edge(source, target, kind, used))
    return g


def _latest(snap: Snapshot) -> dict[str, str]:
    return subjects.latest_versions([{"id": key.split(":", 1)[1]} for key in snap.nodes if key.startswith("subject:")])


async def load(project_id: str) -> graph.Graph:
    await drain(project_id)
    async with connection.get_session_factory()() as db:
        snap = _read_snapshot(await _rows(db, await _owner(db, project_id)))
    return _as_graph(snap, _latest(snap))


def _diff(review: dict, actual: Snapshot, latest: dict[str, str]) -> list[str]:
    expected = _snapshot(review, latest)
    source, stored = graph.build(review, latest), _as_graph(actual, latest)
    diffs = []
    if expected.nodes != actual.nodes or source.nodes != stored.nodes or source.clip_numbers != stored.clip_numbers:
        diffs.append("节点或当前版本不一致")
    if expected.edges != actual.edges or set(source.edges) != set(stored.edges):
        diffs.append("依赖关系或已用版本不一致")
    # Extra historical versions (e.g. previous final cuts) need not be present in review.
    for key, values in expected.versions.items():
        if actual.versions.get(key) != values:
            diffs.append(f"版本记录不一致（{key[0].split(':')[0]}）")
            break

    def reasons(g):
        return {key: set(items) for key, items in graph.stale(g).items()}

    if reasons(source) != reasons(stored):
        diffs.append("过期结果不一致")
    return diffs


async def report(project_id: str) -> dict:
    await drain(project_id)
    async with connection.get_session_factory()() as db:
        owner = await _owner(db, project_id)
        review = await _review(db, owner)
        rows = await _rows(db, owner)
        actual = _read_snapshot(rows)
    latest = subjects.latest_versions(review.get("subjects") or [])
    diffs = _diff(review, actual, latest)
    return {"ok": not diffs, "diffs": diffs, "counts": dict(zip(("nodes", "versions", "edges"), map(len, rows)))}


async def check(project_id: str) -> list[str]:
    return (await report(project_id))["diffs"]
