"""Workspace-scoped scene revisions. No mutation of the ordinary review or its shadow graph."""
from __future__ import annotations

import asyncio
import hashlib
import tempfile
from copy import deepcopy
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from config.settings import get_settings
from db import connection
from db.models import ConversationState, SceneBranch, SceneRevision, SceneOrder, WebAsset, WebProject
from layers.L3_visual.image_to_video import extract_last_frame
from layers.L3_visual.scene_contract import fingerprint
from services.accounts import context
from services.generation import graph, graph_store, scene_graph as sg, subjects
from services.generation.project_scope import is_commercial
from services.generation.web_notifier import resolve_safe_asset_path


class Conflict(ValueError):
    pass


class CreateBranch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(min_length=1, max_length=80, pattern=r"^\S+$")
    parent_id: str | None = None
    revision: int | None = Field(None, ge=1)
    name: str = Field(default="基线", min_length=1, max_length=80)


def enabled() -> bool:
    allowed = get_settings().scene_graph_workspaces.split(",")
    return context.current_workspace() in {x.strip() for x in allowed if x.strip()}


def studio_enabled() -> bool:
    return enabled() and context.current_workspace() in {
        w.strip() for w in get_settings().scene_studio_workspaces.split(",") if w.strip()
    }


async def busy(db, branch) -> bool:
    stmt = select(SceneOrder.id).filter_by(
        project_id=branch.project_id, branch_id=branch.id, workspace_id=branch.workspace_id
    ).where(SceneOrder.status.in_(("queued", "running", "pending"))).limit(1)
    return (await db.execute(stmt)).scalar_one_or_none() is not None


async def editable(db, branch):
    if branch.archived:
        raise Conflict("分支已归档，请先恢复")
    if await busy(db, branch):
        raise Conflict("分支有未结束订单，暂不能编辑")


def _hash(path: Path) -> str:
    with path.open("rb") as f:
        if not path.stat().st_size:
            raise ValueError("空文件")
        return hashlib.file_digest(f, "sha256").hexdigest()


def _media(asset: WebAsset | None, tail=False) -> dict | None:
    if not asset:
        return None
    try:
        path = resolve_safe_asset_path(asset.rel_path)
        result = {"asset_id": asset.id, "sha256": _hash(path)}
        if tail:
            with tempfile.TemporaryDirectory() as folder:
                frame = Path(folder) / "tail.jpg"
                extract_last_frame(str(path), str(frame))
                result["tail"] = _hash(frame)
        return result
    except (OSError, RuntimeError, ValueError):
        return None


def _baseline(review: dict, assets: list[WebAsset]) -> dict:
    clips = review.get("enriched_clips") or []
    if not clips or (review.get("last_video_path") and not any(c.get("versions") for c in clips)):
        raise Conflict("缺少逐镜快照，仅支持原项目预览")
    frozen = subjects.versions(review.get("subjects") or [])
    snap = graph_store._snapshot(review, frozen)
    by_path = {row.rel_path: row for row in assets}
    ids = [sg.new_id() for _ in clips]
    doc = {"shots": {}, "scenes": [], "subjects": frozen, "voice": review.get("voice_key") or "",
           "cut": None, "final": None}
    for i, (k, c) in enumerate(zip(ids, clips)):
        node = f"shot:{i}"
        frames = {}
        for opt in c.get("frame_options") or []:
            v = snap.versions[f"frame:{i}", f"#{opt['n']}"]
            media = _media(by_path.get(v["file_ref"]))
            if media:
                frames[media["asset_id"]] = {**media, "number": opt["n"]}
        selected = str(graph.current(c))
        takes = {}
        for take in c.get("versions") or []:
            n = str(take["n"])
            version = snap.versions[node, n]
            media = _media(by_path.get(version["file_ref"]), tail=True)
            src, used = {}, {}
            if take.get("first_frame_source") == "chain":
                prev = ids[i - 1] if i else ""
                prev_n = str(take.get("chained_from"))
                prior = doc["shots"].get(prev, {}).get("takes", {}).get(prev_n, {})
                src = {"shot": prev}
                used = sg.tail_source(prev, prev_n, prior["media"]) if prior.get("media") else {"missing": True}
            elif take.get("first_frame_source") == "picked":
                pick = (take.get("visual") or {}).get("frame_pick")
                frame = next((m for m in frames.values() if m["number"] == pick), None)
                if frame:
                    src, used = {"frame": frame["asset_id"]}, {"frame": frame}
                else:
                    used = {"missing": True}
            takes[n] = {"media": media, "source": src, "used_source": used,
                        "subjects": take.get("subject_versions") or {},
                        "script": take.get("script") or graph.script_version(c),
                        "model": version["inputs"].get("model") or review.get("video_provider")}
        current = takes.get(selected, {})
        doc["shots"][k] = {
            "clip_no": snap.clip_numbers[node], "index": i, "visual": c.get("scene_summary") or "",
            "narration": c.get("narration_segment") or "", "seconds": c.get("duration_sec") or 5,
            "hint": c.get("scene_id") or "", "location": c.get("location") or "",
            "character": c.get("character_key") or review.get("character_key") or "",
            "refs": c.get("subject_refs", current.get("subjects", {}).keys()) or [],
            "selected": selected, "takes": takes, "frames": frames, "source": current.get("source", {}),
        }
        doc["shots"][k]["refs"] = list(doc["shots"][k]["refs"])
        doc["scenes"].append(sg.scene([k], f"场景 {i + 1}"))
    if "final" in snap.nodes:
        final = snap.versions["final", snap.nodes["final"]]
        doc["final"] = _media(by_path.get(final["file_ref"]))
        doc["cut"] = sg.cut_inputs(doc)
        # Never turn stale source footage into a clean baseline by importing it.
        for reason in graph.stale(graph.build(review, frozen)).get("final", []):
            doc["cut"][reason.kind] = "outdated"
    return doc


def _inspect(doc: dict, assets: list[WebAsset]) -> dict:
    by_id = {row.id: row for row in assets}
    missing = set()
    catalog = [doc["final"]]
    for shot in doc["shots"].values():
        catalog.extend(shot["frames"].values())
        catalog.extend(t["media"] for t in shot["takes"].values())
    for scene in doc["scenes"]:
        if scene["whole"]:
            catalog.extend(scene["whole"]["assets"])
    for media in catalog:
        if not media:
            continue
        key = media["asset_id"]
        try:
            actual = _hash(resolve_safe_asset_path(by_id[key].rel_path))
        except (OSError, ValueError, KeyError):
            actual = None
        if not actual or actual != media["sha256"]:
            missing.add(key)
    latest = subjects.latest_versions([{"id": pid} for pid in doc["subjects"]])
    report = sg.analyze(doc, latest, missing)
    scenes = doc["scenes"]
    for i, s in enumerate(scenes[:-1]):
        s["merge_hint"] = sg.suggestion(doc["shots"], s["members"] + scenes[i + 1]["members"])
    return {**doc, **report, "charged_cny": 0, "unavailable_assets": sorted(missing)}


async def _project(db, pid: str, *, lock=False):
    if not enabled():
        raise LookupError("当前工作区未开放场景编排")
    stmt = select(WebProject).where(WebProject.id == pid, WebProject.workspace_id == context.current_workspace())
    project = (await db.execute(stmt.with_for_update() if lock else stmt)).scalar_one_or_none()
    if not project or is_commercial(project):
        raise LookupError("项目不存在")
    return project


async def _review(db, project):
    row = await db.get(ConversationState, project.conversation_id)
    return graph_store.review_of(row.payload if row else {})


async def _assets(db, pid):
    return (await db.execute(select(WebAsset).where(WebAsset.project_id == pid))).scalars().all()


async def _branch(db, pid, branch_id):
    branch = await db.get(SceneBranch, branch_id)
    if not branch or branch.workspace_id != context.current_workspace() or branch.project_id != pid:
        raise LookupError("分支不存在")
    return branch


async def _revision(db, branch, number):
    rev = await db.get(SceneRevision, (branch.id, number))
    if not rev or rev.workspace_id != branch.workspace_id or rev.project_id != branch.project_id:
        raise LookupError("分支修订不存在")
    if sg.projection(rev.snapshot) != rev.projection:
        raise Conflict("编排与依赖投影不一致，暂停编辑")
    return rev


async def _view(db, branch, rev):
    report = await asyncio.to_thread(_inspect, deepcopy(rev.snapshot), await _assets(db, branch.project_id))
    return {"branch_id": branch.id, "name": branch.name, "revision": rev.revision,
            "head": branch.head, "can_undo": rev.undo_to is not None, **report}


async def read(pid: str, branch_id: str | None = None, number: int | None = None):
    async with connection.get_session_factory()() as db:
        project = await _project(db, pid)
        if branch_id:
            branch = await _branch(db, pid, branch_id)
            return await _view(db, branch, await _revision(db, branch, number or branch.head))
        branches = (await db.execute(select(SceneBranch).where(
            SceneBranch.project_id == pid, SceneBranch.workspace_id == project.workspace_id
        ).order_by(SceneBranch.creation_key))).scalars().all()
        review = await _review(db, project)
        clips = review.get("enriched_clips") or []
        return {"branches": [{"id": b.id, "name": b.name, "head": b.head, "baseline": b.parent_id is None}
                             for b in branches],
                "has_snapshot": bool(clips and (not review.get("last_video_path")
                                                or any(c.get("versions") for c in clips)))}


async def _stage_revision(db, branch, request, doc, action, undo_to=None):
    """Append and validate a revision in the caller's transaction without committing."""
    projection = sg.projection(doc)
    branch.head += 1
    principal = context.current()
    rev = SceneRevision(branch_id=branch.id, revision=branch.head, workspace_id=branch.workspace_id,
                        project_id=branch.project_id, action=action, actor=principal.user_id or "system",
                        request_id=request.request_id, request_hash=fingerprint(request.model_dump()),
                        snapshot=doc, projection=projection, undo_to=undo_to)
    db.add(rev)
    await db.flush()
    await db.refresh(rev)
    result = await _view(db, branch, await _revision(db, branch, rev.revision))
    if action == "frame" and request.frame_id in result["unavailable_assets"]:
        raise ValueError("所选首帧已删除或内容改变")
    if action in ("select", "link"):
        if action == "select":
            selected = doc["shots"][request.shot_id]
            media = selected["takes"][selected["selected"]]["media"]
        else:
            media = result["results"][request.source_id]["tail"]
        if not media or media["asset_id"] in result["unavailable_assets"]:
            raise ValueError("引用的视频已删除或内容改变")
    return rev, result


async def _append(db, branch, request, doc, action, undo_to=None):
    _, result = await _stage_revision(db, branch, request, doc, action, undo_to)
    await db.commit()
    return result


async def create(pid: str, request: CreateBranch):
    async with connection.get_session_factory()() as db:
        project = await _project(db, pid, lock=True)
        if (request.parent_id is None) != (request.revision is None) or not request.name.strip():
            raise ValueError("请提供分支名称和完整的起点修订")
        key = request.request_id if request.parent_id else "baseline"
        if request.parent_id and key == "baseline":
            raise ValueError("保留的请求 ID")
        existing = (await db.execute(select(SceneBranch).where(
            SceneBranch.project_id == pid, SceneBranch.workspace_id == project.workspace_id,
            SceneBranch.creation_key == key))).scalar_one_or_none()
        if existing:
            rev = await _revision(db, existing, 1)
            if request.parent_id and rev.request_hash != fingerprint(request.model_dump()):
                raise Conflict("请求 ID 已用于其他操作")
            return await _view(db, existing, rev)
        if request.parent_id:
            parent = await _branch(db, pid, request.parent_id)
            if parent.archived:
                raise Conflict("请先恢复来源分支")
            doc = deepcopy((await _revision(db, parent, request.revision)).snapshot)
        else:
            review = await _review(db, project)
            doc = await asyncio.to_thread(_baseline, review, await _assets(db, pid))
        branch = SceneBranch(workspace_id=project.workspace_id, project_id=pid, creation_key=key,
                             parent_id=request.parent_id, parent_revision=request.revision,
                             name=request.name.strip(), head=0, chosen=not request.parent_id)
        db.add(branch)
        await db.flush()
        return await _append(db, branch, request, doc, "fork" if request.parent_id else "baseline")


async def command(pid: str, branch_id: str, request: sg.Command):
    async with connection.get_session_factory()() as db:
        await _project(db, pid, lock=True)
        branch = await _branch(db, pid, branch_id)
        replay = (await db.execute(select(SceneRevision).where(
            SceneRevision.branch_id == branch.id, SceneRevision.request_id == request.request_id
        ))).scalar_one_or_none()
        if replay:
            if replay.request_hash != fingerprint(request.model_dump()):
                raise Conflict("请求 ID 已用于其他操作")
            return await _view(db, branch, await _revision(db, branch, replay.revision))
        await editable(db, branch)
        if studio_enabled() and request.action in ("frame","link","select"):
            raise Conflict("请从创作模式预览并确认连线或选版")
        if branch.head != request.revision:
            raise Conflict("编排已变化，请重新加载")
        head = await _revision(db, branch, branch.head)
        if request.action == "undo":
            if head.undo_to is None:
                raise ValueError("没有可撤销的操作")
            previous = await _revision(db, branch, head.undo_to)
            doc, undo_to = deepcopy(previous.snapshot), previous.undo_to
        else:
            doc, undo_to = sg.apply(head.snapshot, request), head.revision
        return await _append(db, branch, request, doc, request.action, undo_to)
