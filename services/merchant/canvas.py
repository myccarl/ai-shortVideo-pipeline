"""Freeze an approved merchant order into a separate, non-generating canvas."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from db import connection
from db.models import (
    BriefVersion, CommercialEvent, CommercialSource, ConversationState,
    DeliveryVersion, WebAsset, WebProject, WebProjectEvent,
)
from services.merchant import briefs, canvas_files, canvas_projection, canvas_source, catalog, intake
from services.merchant.brief_contracts import Draft
from services.merchant.contracts import Form


class Target(Form):
    workspace_id: str = Field(min_length=1, max_length=16)
    actor_id: str = Field(min_length=1, max_length=16)
    expected_revision: int = Field(ge=1, lt=2**31-1)
    brief_version: int = Field(ge=1, lt=2**31-1)


class WebInput(Target):
    job_id: str = Field(pattern=r"^web-[a-zA-Z0-9_-]{1,76}$")
    variant: Literal["original", "card", "branded"]


class FileInput(Target):
    grant_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,16}$")
    parent_version: int = Field(ge=0, lt=2**31-1)


class Confirm(Form):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{8,64}$")
    preview_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class WebConfirm(WebInput, Confirm):
    pass


async def _context(db, principal, target=None, *, writing=False):
    ctx = intake.Intake(db, principal)
    if not intake.canvas_enabled(ctx.ws) or (target and (
            target.workspace_id != ctx.ws or target.actor_id != ctx.actor)):
        raise intake._not_found()
    await ctx.load(target if writing else None, load_catalog=False)
    if ctx.readonly or not intake.canvas_enabled(ctx.ws):
        raise intake._not_found()
    return ctx


async def _brief(ctx, oid):
    head = (await ctx.db.execute(select(BriefVersion).filter_by(
        workspace_id=ctx.ws, order_id=oid).order_by(BriefVersion.version.desc()).limit(1))).scalar_one_or_none()
    if not head:
        return 0, "draft", None
    live = await briefs._live(ctx, oid, Draft.model_validate(head.snapshot["draft"]))
    return head.version, briefs._view(ctx, live, [], head)["status"], live


async def _check(ctx, oid, target):
    order = await ctx.order(oid)
    intake._revision(order.revision, target.expected_revision)
    version, status, live = await _brief(ctx, oid)
    if status != "confirmed" or version != target.brief_version:
        raise HTTPException(409, "请核对工单并确认最新简报后再转入画布")
    if isinstance(target, WebInput):
        # A shop may have several active orders. A product-photo permission alone
        # cannot authorize all rendered work in that workspace.
        draft = live["draft"]
        if draft["path"] == "existing":
            if draft["existing_ref"] != target.job_id:
                raise HTTPException(422, "带货任务与补录来源编号不符")
        elif not any(g["kind"] == "manual" and g["source_id"] == target.job_id
                     and "production" in g["effective"] for g in live["scope"]):
            raise HTTPException(422, "请用完整的带货任务编号登记本单手工制作许可，并重新确认简报")
    if isinstance(target, FileInput):
        grant = next((g for g in live["scope"] if g["id"] == target.grant_id), None)
        if not grant:
            raise intake._not_found()
        if grant["kind"] != "manual" or "production" not in grant["effective"]:
            raise HTTPException(422, "请为成片选择本工单有效的内部制作许可")
    return live


async def allow_upload(principal, oid, target):
    async with connection.get_session_factory()() as db:
        ctx = await _context(db, principal, target)
        await ctx.order(oid)


def _bindings(ctx, **filters):
    return select(CommercialSource, DeliveryVersion).join(
        DeliveryVersion, DeliveryVersion.source_id == CommercialSource.id
    ).where(CommercialSource.workspace_id == ctx.ws, DeliveryVersion.workspace_id == ctx.ws,
            *(getattr(CommercialSource, k) == v for k, v in filters.items()))


async def _one(ctx, **filters):
    return (await ctx.db.execute(_bindings(ctx, **filters))).one_or_none()


def _allowed(order, src):
    effective = {g["id"] for g in order["grants"] if "production" in g["effective"]}
    required = src.snapshot["permissions"]
    return bool(required) and set(required) <= effective


def _version(ctx, row, order, request_id="", *, listing=False):
    if not row:
        raise intake._not_found()
    src, version = row
    allowed = _allowed(order, src)
    if not allowed and not listing:
        raise intake._not_found()
    data = src.snapshot
    result = {**data["source"], "assets": data["assets"]} if allowed else {
        "title": "许可已失效", "assets": {}, "variant": data["source"]["variant"],
        "warnings": ["原稿制作许可已失效"], "shots": [], "timeline": [], "duration_ms": 0,
    }
    return {**result, **ctx.scope, "order_id": src.order_id, "project_id": src.project_id,
            "version": version.version, "parent_version": version.parent_version,
            "source_id": src.id, "brief_version": src.brief_version, "request_id": request_id,
            "available": allowed, "media_sha256": version.media_sha256,
            "timeline_digest": version.timeline_digest, "incremental_cny": "0.00"}


async def versions(principal, oid):
    async with connection.get_session_factory()() as db:
        ctx = await _context(db, principal)
        order = await ctx.read_orders(oid, recheck_sources=True)
        version, status, _ = await _brief(ctx, oid)
        rows = (await db.execute(_bindings(ctx, order_id=oid).order_by(DeliveryVersion.version.desc()))).all()
        return {**ctx.scope, "order_id": oid, "revision": order["revision"], "brief_version": version,
                "brief_status": status, "versions": [_version(ctx, row, order, listing=True) for row in rows],
                "active_review_id": None, "approved_package_id": None}


async def project(principal, pid):
    async with connection.get_session_factory()() as db:
        ctx = await _context(db, principal)
        row = await _one(ctx, project_id=pid)
        if not row:
            raise intake._not_found()
        src, version = row
        order = await ctx.read_orders(src.order_id, recheck_sources=True)
        result = _version(ctx, row, order)
        owner = await db.get(WebProject, pid)
        cid = canvas_projection.conversation_id(pid)
        if not owner or owner.workspace_id != ctx.ws or owner.conversation_id != cid:
            raise intake._not_found()
        state = await db.get(ConversationState, cid)
        saved = (state.payload if state else {}) or {}
        source = saved.get("commercial_source") or {}
        ids = {k: info["id"] for k, info in result["assets"].items()}
        review = saved.get("completed_review") or {}
        if (source != {**src.snapshot["source"], "order_id": src.order_id, "source_id": src.id,
                       "version": version.version, "asset_ids": ids}
                or review.get("commercial_source_id") != src.id
                or review.get("final_asset_id") != ids["final"]):
            raise HTTPException(409, "项目记录与交付稿不一致，已暂停打开")
        # The editable project read model lives in the conversation. Graph nodes are a projection.
        result.update({k: source[k] for k in src.snapshot["source"]})
        return result


async def receipt(principal, oid, key):
    async with connection.get_session_factory()() as db:
        ctx = await _context(db, principal)
        order = await ctx.read_orders(oid, recheck_sources=True)
        event = await db.get(CommercialEvent, (ctx.ws, ctx.actor, key))
        pid = None
        if event and event.order_id == oid:
            row = await _one(ctx, id=event.source_id, order_id=oid)
            pid = (await _verified(ctx, row, order, key))["project_id"]
        return {**ctx.scope, "order_id": oid, "request_id": key, "found": pid is not None, "project_id": pid}


async def _stage(ctx, oid, target, plan, assets, live, number):
    db, snapshot = ctx.db, plan.snapshot
    pid, sid = "MC" + intake._id()[:14], intake._id()
    ids = {key: intake._id() for key in assets}
    cid = canvas_projection.conversation_id(pid)
    owner = WebProject(id=pid, workspace_id=ctx.ws, conversation_id=cid, status="completed",
                       title=f'{live["store_name"]} · {live["facts"]["product"]} V{number}', mode="vertical")
    payload = canvas_projection.build_payload(snapshot, ids, order_id=oid, version=number, source_id=sid)
    db.add(owner)
    db.add(ConversationState(conversation_id=cid, payload=payload))
    await db.flush()
    for key, meta in assets.items():
        meta["id"] = ids[key]
        path = canvas_files.relative(ctx.ws, oid, snapshot["fingerprint"], key, meta["sha256"])
        db.add(WebAsset(id=ids[key], project_id=pid, kind=meta["mime_type"].split("/")[0],
                        title=key, rel_path=path, mime_type=meta["mime_type"]))
    db.add(WebProjectEvent(project_id=pid, type="commercial_import",
                           payload={"order_id": oid, "version": number, "source_id": sid}))
    permissions = [g["id"] for g in live["scope"] if "production" in g["effective"]]
    source = CommercialSource(
        id=sid, workspace_id=ctx.ws, order_id=oid, project_id=pid, brief_version=target.brief_version,
        fingerprint=snapshot["fingerprint"], job_id=snapshot["job_id"],
        snapshot={"source": snapshot, "assets": assets, "permissions": permissions,
                  "brief_digest": live["content_hash"], "facts_hash": live["facts_hash"],
                  "import": target.model_dump()},
    )
    db.add(source)
    await db.flush()
    version = DeliveryVersion(workspace_id=ctx.ws, order_id=oid, version=number,
                              parent_version=number - 1 or None, source_id=sid,
                              media_sha256=assets["final"]["sha256"], timeline_digest=catalog.digest(snapshot["timeline"]))
    db.add(version)
    await canvas_projection.project_graph(db, owner, payload)
    return source, version


def _preview(plan, target, live, oid):
    snapshot = plan.snapshot
    duration, draft = snapshot["duration_ms"], live["draft"]
    if duration > live["timeline"]["limit_ms"]:
        raise HTTPException(422, "成片超过工单约定时长，请先重新核对")
    if isinstance(target, WebInput):
        product, brand = live["facts"]["product_id"], live["opening_profile"]["brand_id"]
        if product and snapshot.get("product_id") and product != snapshot["product_id"]:
            raise HTTPException(422, "带货任务的商品编号与工单不符")
        kit = (snapshot.get("brand") or {}).get("kit_id")
        if brand and kit and brand != kit:
            raise HTTPException(422, "所选成片的品牌包与工单不符")
    if draft["path"] == "existing":
        first = not isinstance(target, FileInput) or not target.parent_version
        if first and abs(duration - draft["existing_duration_ms"]) > 42:
            raise HTTPException(422, "所选成片时长与简报补录记录不符")
        if isinstance(target, FileInput) and first and draft["existing_grant_id"] != target.grant_id:
            raise HTTPException(422, "首稿必须使用补录成片对应的许可")
    return catalog.digest([target.model_dump(), oid, live["content_hash"], snapshot, plan.hashes])


async def _verified(ctx, row, order, key):
    view = _version(ctx, row, order, key)
    await asyncio.to_thread(canvas_files.verify_bundle, ctx.ws, view["order_id"], view["fingerprint"], view["assets"])
    # Recheck effective permissions if the scan straddled an expiry boundary.
    return _version(ctx, row, await ctx.read_orders(view["order_id"], recheck_sources=True), key)


async def _replay(ctx, oid, key, digest):
    event = await ctx.db.get(CommercialEvent, (ctx.ws, ctx.actor, key))
    if not event:
        return None
    if event.order_id != oid or event.digest != digest:
        raise HTTPException(409, "同一请求号已用于不同的导入")
    row = await _one(ctx, id=event.source_id, order_id=oid)
    return await _verified(ctx, row, await ctx.read_orders(oid, recheck_sources=True), key)


async def _binding(ctx, oid, target, plan, confirm):
    live = await _check(ctx, oid, target)
    expected = _preview(plan, target, live, oid)
    existing = await _one(ctx, order_id=oid, fingerprint=plan.snapshot["fingerprint"])
    if existing:
        current = await ctx.read_orders(oid, recheck_sources=True)
        if not _allowed(current, existing[0]):
            raise HTTPException(409, "该成片已关联的制作许可失效，请先核对原稿授权")
        parent = existing[1].parent_version or 0
    else:
        parent = (await ctx.db.execute(select(DeliveryVersion.version).filter_by(
            workspace_id=ctx.ws, order_id=oid).order_by(DeliveryVersion.version.desc()).limit(1)
        )).scalar_one_or_none() or 0
        if isinstance(target, FileInput) and target.parent_version != parent:
            raise HTTPException(409, "请基于本单最新成片提交替换稿")
    # A concurrent different import must not silently change the parent shown at preview.
    # A same-source race is still a replay of the original parent.
    proof = catalog.digest([expected, parent])
    if confirm and confirm.preview_hash != proof:
        raise HTTPException(409, "成片来源、工单或当前稿已变化，请重新预检")
    return live, existing, parent, proof


async def transfer(principal, oid: str, target: Target, confirm: Confirm | None = None,
                   upload: Path | None = None, upload_digest: str = ""):
    """No DB lock while probing files. Lock the source before acquiring the workspace."""
    digest = catalog.digest([oid, target.model_dump(), confirm.preview_hash, upload_digest]) if confirm else ""
    factory = connection.get_session_factory()
    async with factory() as db:
        ctx = await _context(db, principal, target)
        await ctx.order(oid)
        if confirm and (done := await _replay(ctx, oid, confirm.request_id, digest)):
            return done
        await _check(ctx, oid, target)
    ws = ctx.ws
    lock = canvas_source.source_lock(target.job_id) if isinstance(target, WebInput) else nullcontext()
    with lock:
        if isinstance(target, WebInput):
            plan = await asyncio.to_thread(canvas_source.inspect_job, ws, target.job_id, target.variant)
        else:
            plan = await asyncio.to_thread(canvas_source.inspect_mp4, upload)
            if plan.hashes["final"] != upload_digest:
                raise HTTPException(409, "提交的 MP4 内容已变更")

        async with factory() as db:
            ctx = await _context(db, principal, target)
            _, existing, parent, proof = await _binding(ctx, oid, target, plan, confirm)
            if not confirm:
                return {**plan.snapshot, "preview_hash": proof, "parent_version": parent or None,
                        "incremental_cny": "0.00", "order_id": oid, "brief_version": target.brief_version,
                        "existing_project_id": existing[0].project_id if existing else None}

        # Probe and stage large movie files without blocking other orders or permission changes.
        prepared = None if existing else await asyncio.to_thread(canvas_files.prepare, ws, oid, plan)
        with prepared or nullcontext() as staging:
            try:
                async with factory() as db:
                    ctx = await _context(db, principal, target, writing=True)
                    if done := await _replay(ctx, oid, confirm.request_id, digest):
                        return done
                    live, row, parent, _ = await _binding(ctx, oid, target, plan, confirm)
                    event = "reopen" if row else "import"
                    if not row:
                        assets = await asyncio.to_thread(canvas_files.publish, ws, oid, plan, staging)
                        row = await _stage(ctx, oid, target, plan, assets, live, parent + 1)
                    db.add(CommercialEvent(**ctx.scope, request_id=confirm.request_id, order_id=oid,
                                           source_id=row[0].id, event=event, digest=digest))
                    await db.flush()
                    result = await _verified(ctx, row, await ctx.read_orders(oid, recheck_sources=True),
                                             confirm.request_id)
                    await asyncio.to_thread(canvas_source.recheck, plan)
                    current = await _check(ctx, oid, target)
                    if not intake.canvas_enabled(ws) or live["content_hash"] != current["content_hash"]:
                        raise HTTPException(409, "绑定前来源发生变化，已取消导入")
                    await db.commit()
                    return result
            except IntegrityError:
                raise HTTPException(409, "该工单已发生并发变更，请用原请求号核对") from None
