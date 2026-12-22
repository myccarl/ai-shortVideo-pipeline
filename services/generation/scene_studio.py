"""Workspace-scoped editor. A preview never reserves money or writes a branch."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from db import connection
from db.models import SceneBranch, SceneBranchEvent, SceneRevision, WebAsset
from layers.L3_visual.scene_contract import fingerprint, Identifier
from services.accounts import context
from services.generation.scene_composition import source as media_path
from services.generation import scene_store as store, scene_graph as sg, scene_budget as budget, subjects


class Request(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    request_id: str = Field(min_length=1, max_length=80, pattern=r"^\S+$")
    revision: int = Field(ge=1)


class Lifecycle(Request):
    action: Literal["switch", "rename", "archive", "restore", "choose"]
    meta_version: int = Field(ge=0)
    name: str | None = Field(None, max_length=80)
    expected_final_asset_id: str | None = Field(None, max_length=64)
    require_valid_final: bool = False


class Change(Request):
    action: Literal["connect", "disconnect", "append", "variant", "freeze", "version"]
    port: Literal["product", "frame", "tail", "scene_tail", "output"] | None = None
    source: Identifier | None = None
    target: Identifier
    visual: str | None = Field(None, max_length=512)
    seconds: int | None = Field(None, ge=3, le=15)
    mode: Literal["per_shot", "whole_scene"] | None = None
    source_revision: int | None = Field(None, ge=1)
    version: int | None = Field(None, ge=1)
    preview_hash: str | None = Field(None, min_length=64, max_length=64)

    @model_validator(mode="after")
    def fields_match(self):
        fields = {
            "connect": {"port", "source"},
            "disconnect": {"port", "source"},
            "append": {"visual", "seconds"},
            "variant": {"mode"},
            "freeze": {"source", "source_revision", "version"},
            "version": {"version"},
        }[self.action]
        supplied = self.model_fields_set - {"action", "request_id", "revision", "target", "preview_hash"}
        if supplied != fields or any(getattr(self, k) is None for k in fields):
            raise ValueError("操作参数与端口不匹配")
        return self


async def project(db, pid, lock=False):
    if not store.studio_enabled():
        raise LookupError("工作区未开放创作模式")
    return await store._project(db, pid, lock=lock)


def scoped(model, owner):
    return select(model).filter_by(project_id=owner.id, workspace_id=owner.workspace_id)


async def branches(db, owner):
    return (await db.execute(scoped(SceneBranch, owner).order_by(SceneBranch.creation_key))).scalars().all()


def info(b):
    return dict(
        id=b.id,
        name=b.name,
        head=b.head,
        archived=b.archived,
        chosen=b.chosen,
        meta_version=b.meta_version,
        baseline=b.parent_id is None,
        parent_id=b.parent_id,
        parent_revision=b.parent_revision,
    )


async def last_choice(db, owner):
    stmt = (
        scoped(SceneBranchEvent, owner)
        .filter_by(action="choose")
        .order_by(SceneBranchEvent.id.desc())
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def workbench_selection(owner):
    """Read the frozen adoption event, never the mutable head or ordinary review."""
    if not store.studio_enabled() or owner.workspace_id != context.current_workspace():
        return None
    async with connection.get_session_factory()() as db:
        event = await last_choice(db, owner)
        if not event:
            return None
        result = dict(
            branch_id=event.branch_id,
            revision=event.revision,
            name=event.details["name"],
            whole=event.details.get("whole", False),
            asset_id=None,
        )
        media = event.details.get("final")
        if media:
            asset = await db.get(WebAsset, media["asset_id"])
            if asset and asset.project_id == owner.id:
                try:
                    await asyncio.to_thread(media_path, media, {asset.id: asset})
                    result["asset_id"] = asset.id
                except ValueError:
                    pass
        return result


async def index(pid):
    async with connection.get_session_factory()() as db:
        owner = await project(db, pid)
        rows = await branches(db, owner)
        chosen = await last_choice(db, owner)
        events = (
            await db.execute(scoped(SceneBranchEvent, owner).order_by(SceneBranchEvent.id.desc()).limit(50))
        ).scalars()
        return {
            "branches": [
                dict(
                    **info(b),
                    chosen_revision=chosen.revision if chosen and chosen.branch_id == b.id else None,
                )
                for b in rows
            ],
            "history": [
                dict(
                    branch_id=e.branch_id,
                    action=e.action,
                    actor=e.actor,
                    revision=e.revision,
                    details=e.details,
                    created_at=e.created_at,
                )
                for e in events
            ],
        }


async def lifecycle(pid, bid, req: Lifecycle):
    async with connection.get_session_factory()() as db:
        owner = await project(db, pid, True)
        b = await store._branch(db, pid, bid)
        prior = (
            await db.execute(
                scoped(SceneBranchEvent, owner).filter_by(branch_id=bid, request_id=req.request_id)
            )
        ).scalar_one_or_none()
        digest = fingerprint(req.model_dump())
        if prior:
            if prior.request_hash != digest:
                raise store.Conflict("操作编号已使用")
            return info(b)
        if (b.head, b.meta_version) != (req.revision, req.meta_version):
            raise store.Conflict("分支状态已变化，请刷新")
        action = req.action
        if (req.name is not None) != (action == "rename"):
            raise ValueError("命名参数不正确")
        if b.archived != (action == "restore"):
            raise store.Conflict("分支状态不允许该操作")
        details = {"name": b.name}
        if action == "rename":
            name = req.name.strip()
            if not name or name == b.name:
                raise ValueError("请输入新的分支名")
            details["new_name"] = b.name = name
        if action == "archive":
            if b.chosen or not b.parent_id:
                raise store.Conflict("基线或当前方案不能归档")
            await store.editable(db, b)
            b.archived = True
        if action == "restore":
            b.archived = False
        if action == "choose":
            prior_choice = await last_choice(db, owner)
            if b.chosen and prior_choice and prior_choice.revision == b.head:
                raise store.Conflict("已是当前方案")
            await store.editable(db, b)
            rev = await store._revision(db, b, b.head)
            snapshot = await store._view(db, b, rev)
            details["whole"] = any(s["whole"] for s in sg.included(rev.snapshot))
            if (
                rev.snapshot["cut"]
                and rev.snapshot["final"]
                and sg.cut_ready(rev.snapshot, snapshot)
                and "final" not in snapshot["planned"]
                and rev.snapshot["final"]["asset_id"] not in snapshot["unavailable_assets"]
            ):
                details["final"] = rev.snapshot["final"]
            if req.require_valid_final and "final" not in details:
                raise store.Conflict("当前分支最新修订没有有效成片，无法从对比页采用")
            if req.expected_final_asset_id is not None and (details.get("final") or {}).get("asset_id") != req.expected_final_asset_id:
                raise store.Conflict("分支成片已变化，请刷新对比后重新核对")
            for other in await branches(db, owner):
                if other.chosen and other.id != b.id:
                    details["previous"] = other.id
                    other.chosen = False
                    other.meta_version += 1
            b.chosen = True
        if action != "switch":
            b.meta_version += 1
        db.add(
            SceneBranchEvent(
                workspace_id=owner.workspace_id,
                project_id=pid,
                branch_id=bid,
                revision=b.head,
                actor=context.current().user_id or "system",
                action=action,
                request_id=req.request_id,
                request_hash=digest,
                details=details,
            )
        )
        await db.commit()
        return info(b)


async def inspect(db, owner, b, rev):
    report = await store._view(db, b, rev)
    report["latest"] = subjects.latest_versions([{"id": p} for p in rev.snapshot["subjects"]])
    report["busy"] = await store.busy(db, b)
    report["prices"] = {}
    report["archived"] = b.archived
    report["cut_ready"] = sg.cut_ready(rev.snapshot, report)
    if not b.archived and budget.enabled():
        report["shared"] = await budget.shared_frames(db, owner.id)
        funds = await budget.funds(db, owner)
        opts = budget.Options(revision=rev.revision, scope="new")
        for s in rev.snapshot["scenes"]:
            prices = {}
            for mode in ("per_shot", "whole_scene"):
                try:
                    q = budget.plan(owner.id, b.id, s["id"], rev, opts, mode, report, funds)
                    prices[mode] = q["total_cny"]
                except ValueError:
                    continue
            report["prices"][s["id"]] = prices
        report.pop("shared")
    return report


async def view(pid, bid):
    async with connection.get_session_factory()() as db:
        owner = await project(db, pid)
        branch = await store._branch(db, pid, bid)
        return await inspect(db, owner, branch, await store._revision(db, branch, branch.head))


def group(doc, key):
    if key not in doc["shots"]:
        raise ValueError("镜头不属于当前分支")
    return next(s for s in doc["scenes"] if key in s["members"])


def check_media(media, report):
    if not media or media["asset_id"] in report["unavailable_assets"]:
        raise ValueError("素材已删除或内容变化，请恢复原文件或改选")


def wire(doc, req, report):
    """The same typed ports are used by pointer, keyboard and mobile clients."""
    add = req.action == "connect"
    k, src = req.target, req.source
    if req.port == "output":
        s = sg.find_scene(doc, src)
        if k != "final" or s.get("included", True) == add:
            raise ValueError("目标端口不兼容或成片关系重复")
        if add:
            for media in report["results"][src]["assets"]:
                check_media(media, report)
        elif len(sg.included(doc)) == 1:
            raise ValueError("成片须保留至少一场")
        s["included"] = add
        return "final", {"included": not add}
    s = group(doc, k)
    item = doc["shots"][k]
    node = "scene:" + s["id"] if s["whole"] else "shot:" + k
    if req.port == "product":
        if src not in doc["subjects"] or (add and src not in report["latest"]):
            raise ValueError("商品未授权或已不可用")
        if (src in item["refs"]) == add:
            raise ValueError("商品关系重复或不存在")
        old = list(item["refs"])
        if add:
            item["refs"].append(src)
            if src in item.get("detached", []):
                item["detached"].remove(src)
        else:
            item["refs"].remove(src)
            if src not in item.setdefault("detached", []):
                item["detached"].append(src)
        return node, {"products": old}
    if s["whole"] and k != s["members"][0]:
        raise ValueError("整场内部不能指定首帧")
    if req.port == "frame":
        if src not in item["frames"]:
            raise ValueError("首帧不属于目标镜头")
        if add:
            check_media(item["frames"][src], report)
        edge = {"frame": src}
    else:
        if req.port == "scene_tail":
            parent = sg.find_scene(doc, src)
            if k != s["members"][0] or parent == s:
                raise ValueError("场景出口只能连接下一场首镜")
            src = parent["members"][-1]
        else:
            parent = group(doc, src)
            if parent["whole"]:
                raise ValueError("请使用整场出口")
        order = [key for scene in doc["scenes"] for key in scene["members"]]
        if add and order.index(src) + 1 != order.index(k):
            raise ValueError("只能连接相邻后镜，禁止自连或逆向连接")
        if add:
            media = (
                parent["whole"]["assets"][0]
                if parent["whole"]
                else (sg._take(doc["shots"][src]) or {}).get("media")
            )
            check_media(media, report)
            if not media.get("tail"):
                raise ValueError("没有可用尾帧")
        edge = {"shot": src}
    old = item["source"]
    if (edge == old) == add:
        raise ValueError("首帧关系重复或与原连线不符")
    item["source"] = edge if add else {}
    return node, old


async def change(db, b, doc, req, report):
    k = req.target
    if req.action in ("connect", "disconnect"):
        return wire(doc, req, report)
    if req.action == "variant":
        scene = sg.find_scene(doc, k)
        if req.mode not in report["prices"].get(k, {}) or req.mode in scene.get("variants", []):
            raise ValueError("该渲染方案不可用或已添加")
        scene.setdefault("variants", []).append(req.mode)
        return None, {}
    if req.action == "append":
        scene = sg.find_scene(doc, k)
        if not req.visual.strip():
            raise ValueError("请填写画面描述")
        key = fingerprint({"branch": b.id, "request": req.request_id})[:32]
        if key in doc["shots"]:
            raise store.Conflict("镜头编号已使用")
        last = doc["shots"][scene["members"][-1]]
        number = max(int(i["clip_no"]) for i in doc["shots"].values()) + 1
        doc["shots"][key] = dict(
            clip_no=number,
            index=len(doc["shots"]),
            visual=req.visual,
            narration="",
            seconds=req.seconds,
            hint="",
            location=last["location"],
            character=last["character"],
            refs=[],
            selected="0",
            takes={},
            frames={},
            source={},
        )
        new = sg.scene([key], "后续镜头 " + str(number))
        new.update(id=fingerprint({"scene": key})[:32], included=False)
        doc["scenes"].insert(doc["scenes"].index(scene) + 1, new)
        return "shot:" + key, {}
    s = group(doc, k)
    if s["whole"]:
        raise ValueError("请先切换到逐镜版本")
    item = doc["shots"][k]
    old = {"version": item["selected"], **item["source"]}
    label = str(req.version)
    if req.action == "version":
        take = item["takes"].get(label)
        if not take or item["selected"] == label:
            raise ValueError("版本不存在或已选用")
    else:
        other = await store._branch(db, b.project_id, req.source)
        if other.id == b.id or other.archived:
            raise ValueError("请选择其他可用分支")
        rev = await store._revision(db, other, req.source_revision)
        source = rev.snapshot["shots"].get(k)
        take = deepcopy(source["takes"].get(label)) if source else None
        if not take or not take["media"] or any(t["media"] == take["media"] for t in item["takes"].values()):
            raise ValueError("来源版本不存在或已在本分支")
        if take["source"] != item["source"] or take["used_source"] != sg.binding(doc, k):
            raise ValueError("跨分支复用须具有相同的首帧或尾帧输入")
        check_media(take["media"], await store._view(db, other, rev))
        take["frozen_from"] = dict(
            branch_id=other.id, revision=req.source_revision, version=label, sha256=take["media"]["sha256"]
        )
        label = str(max(map(int, item["takes"]), default=0) + 1)
        item["takes"][label] = take
    if req.action == "version":
        check_media(take["media"], report)
    parent = take["source"].get("shot")
    if parent:
        upstream = group(doc, parent)
        order = [key for scene in doc["scenes"] for key in scene["members"]]
        if item["source"] != take["source"] and order.index(parent) + 1 != order.index(k):
            raise ValueError("此版本的原接续镜头已不相邻")
        if upstream["whole"] and parent != upstream["members"][-1]:
            raise ValueError("整场只能引用出口")
        media = (
            upstream["whole"]["assets"][0]
            if upstream["whole"]
            else (sg._take(doc["shots"][parent]) or {}).get("media")
        )
        check_media(media, report)
    frame = take["source"].get("frame")
    if frame:
        check_media(item["frames"].get(frame), report)
    item.update(selected=label, source=deepcopy(take["source"]))
    return "shot:" + k, old


def affected(doc, node):
    if node is None:
        return []
    owners, deps, _ = sg.validate(doc)
    deps["final"] = {owners[k] for s in sg.included(doc) for k in s["members"]}
    result = {node}
    while True:
        more = {n for n, parents in deps.items() if parents & result} - result
        if not more:
            return sorted(result)
        result.update(more)


async def command(pid, bid, req: Change, *, preview=False):
    async with connection.get_session_factory()() as db:
        owner = await project(db, pid, not preview)
        b = await store._branch(db, pid, bid)
        prior = (
            await db.execute(select(SceneRevision).filter_by(branch_id=bid, request_id=req.request_id))
        ).scalar_one_or_none()
        if prior:
            if preview or prior.request_hash != fingerprint(req.model_dump()):
                raise store.Conflict("请求编号已使用")
            return await store._view(db, b, prior)
        if req.revision != b.head:
            raise store.Conflict("编排修订已变化，请刷新")
        await store.editable(db, b)
        rev = await store._revision(db, b, b.head)
        report = await inspect(db, owner, b, rev)
        doc = deepcopy(rev.snapshot)
        node, old = await change(db, b, doc, req, report)
        sg.validate(doc)
        effects = affected(doc, node)
        digest = fingerprint(
            dict(
                branch=bid,
                head=rev.projection["hash"],
                request=req.model_dump(exclude={"preview_hash"}),
                previous=old,
                after=doc,
                latest=report["latest"],
                missing=report["unavailable_assets"],
            )
        )
        if preview:
            return dict(previous=old, affected=effects, preview_hash=digest, charged_cny=0)
        if req.preview_hash != digest:
            raise store.Conflict("请重新预览变更范围后确认")
        return await store._append(db, b, req, doc, req.action, rev.revision)
