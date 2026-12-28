"""Append-only, internal briefs. No dispatch, charge or final approval side effects."""
from __future__ import annotations

import asyncio
from datetime import timezone

from fastapi import HTTPException
from sqlalchemy import select

from db import connection
from db.models import BriefVersion
from services.merchant import catalog, footage, intake
from services.merchant.brief_contracts import Draft, Preview, Save
from services.merchant.brief_plan import assess, references


def _stamp(time):
    return (time if time.tzinfo else time.replace(tzinfo=timezone.utc)).isoformat()


def _changed():
    return HTTPException(409, "简报、工单、门店或素材已变更，请刷新核对后重新预览")


def _checks(cmd):
    return {k: getattr(cmd, k) for k in ("script_checked", "scope_checked", "budget_checked")}


def _version_hash(view):
    # Actor, display-only fields and access mode are not part of the creative decision.
    return catalog.digest({k: view[k] for k in (
        "workspace_id", "order_id", "revision", "profile_revision", "draft", "facts_hash",
        "visual_hash", "scope_hash", "timeline", "missing", "effective_cta",
    )})


def _project(ctx, order, draft: Draft, media):
    fields = order["fields"]
    store = ctx.profile.profile
    selected = [g for g in order["grants"] if g["selected"]]
    selected.sort(key=lambda g: g["id"])
    source_ids = {g["source_id"] for g in selected if g["kind"] != "manual"}
    source_ids.update(filter(None, (order["profile"]["brand_id"], fields["product_id"])))
    visuals = {key: ctx.sources.get(key, {}).get("digest") for key in sorted(source_ids)}
    # Only referenced shot content belongs to the picture edit. Permissions, catalog
    # prices and a spare clip in the picker are not picture changes.
    picture_edit = [(s.source, s.media_id, s.trim_start_ms, s.trim_end_ms, s.framing, s.shortage)
                    for s in draft.shots] if draft.path == "story" else []
    facts = dict(fields=fields, opening=order["profile"], current=store,
                 profile_revision=ctx.profile.revision, product=draft.product, unit=draft.unit,
                 conditions=draft.conditions, price_type=draft.price_type,
                 claims=[c.model_dump() for c in draft.claims])
    decision = assess(draft, order, media, ctx.now)
    result = {
        "order_id": order["id"], "workspace_id": ctx.ws, "revision": order["revision"],
        "profile_revision": ctx.profile.revision, "store_name": store["name"],
        "facts": fields, "profile": store, "opening_profile": order["profile"], "scope": selected,
        "scope_hash": catalog.digest(selected), "facts_hash": catalog.digest(facts),
        "visual_hash": catalog.digest([visuals, picture_edit]),
        "sources": visuals, "media": media, "draft": draft.model_dump(), **decision,
    }
    result["content_hash"] = _version_hash(result)
    return result


def _view(ctx, projection, history, latest, *, historical=False, preview=False):
    version = latest.version if latest else 0
    changed = bool(latest and latest.snapshot["content_hash"] != projection["content_hash"])
    changes = {
        f"{kind}_changed": bool(latest and latest.snapshot[f"{kind}_hash"] != projection[f"{kind}_hash"])
        for kind in ("visual", "facts", "scope")
    }
    status = "draft"
    if latest and latest.action == "cancel":
        status = "cancelled"
    elif latest and latest.action == "confirm":
        status = "stale" if changed or projection["missing"] else "confirmed"
    if preview and changed:
        status = "draft"
    warnings = list(projection["warnings"])
    if changed and not preview:
        warnings.append("工单、商家事实、素材或许可已变更，请核对并保存新版本")
    if historical:
        warnings.append("仅查看历史版本，不作为本次确认或使用许可")
    return {
        **projection, "actor_id": ctx.actor, "version": version, "history": history, "status": status,
        **changes, "changed": changed, "historical": historical, "readonly": ctx.readonly or historical,
        "warnings": warnings, "purchase_authorized": False, "final_approved": False,
        "preview_hash": "" if historical else catalog.digest([ctx.actor, version, projection["content_hash"]]),
        "can_confirm": not (ctx.readonly or historical or projection["missing"] or status == "confirmed"),
    }


async def _by_request(ctx, key):
    return (await ctx.db.execute(select(BriefVersion).filter_by(
        workspace_id=ctx.ws, actor_id=ctx.actor, request_id=key))).scalar_one_or_none()


async def lookup(principal, oid, key):
    async with connection.get_session_factory()() as db:
        ctx = intake.Intake(db, principal)
        await ctx.load(load_catalog=False)
        await ctx.order(oid)
        row = await _by_request(ctx, key)
        found = bool(row and row.order_id == oid)
        return {**ctx.scope, "order_id": oid, "request_id": key,
                "found": found, "version": row.version if found else 0}


async def _history(ctx, oid):
    query = select(BriefVersion.version, BriefVersion.action, BriefVersion.actor_id,
                   BriefVersion.created_at).filter_by(workspace_id=ctx.ws, order_id=oid)
    rows = (await ctx.db.execute(query.order_by(BriefVersion.version))).all()
    return [dict(version=r.version, action=r.action, actor_id=r.actor_id, at=_stamp(r.created_at))
            for r in rows]


async def _live(ctx, oid, draft, *, with_bindings=False):
    # Re-check at the point of use, after any wait for the workspace write lock.
    order = await ctx.read_orders(oid, recheck_sources=True)
    bindings = await footage.recorded_bindings(ctx.db, await ctx.order(oid))
    order["clip_bindings"] = bindings
    media = await asyncio.to_thread(footage.items, ctx.ws, order)
    # Hashing a long clip can straddle the day boundary. Re-project grants
    # and any library binding that may have changed while reading the bytes.
    order = await ctx.read_orders(oid, recheck_sources=True)
    valid = {g["id"] for g in order["grants"] if "production" in g["effective"]}
    media = [m for m in media if m["grant_id"] in valid]
    if draft is None:
        draft = Draft(product=order["fields"]["product"], audience=ctx.profile.profile["audience"])
    if not references(draft) <= {g["id"] for g in order["grants"]}:
        raise intake._not_found()
    if draft.path == "existing" and draft.existing_grant_id in bindings and not any(
            m["grant_id"] == draft.existing_grant_id and m["media_id"] == bindings[draft.existing_grant_id]
            for m in media):
        order["missing"].append("补录许可已绑定实拍，原件不可核验，请检查备份或另行登记许可")
    view = _project(ctx, order, draft, media)
    if with_bindings:
        view["clip_bindings"] = bindings
    return view


async def handle(principal, oid: str, command: Preview | None = None, *, version=None):
    """Serialize with 7a writers. Replays acknowledge one write but return today's projection."""
    writing = isinstance(command, Save)
    async with connection.get_session_factory()() as db:
        ctx = intake.Intake(db, principal)
        await ctx.load(command if writing else None, load_catalog=False)
        if command and (command.workspace_id != ctx.ws or command.actor_id != ctx.actor or ctx.readonly):
            raise intake._not_found()
        order = await ctx.order(oid)
        history = await _history(ctx, oid)
        head = history[-1]["version"] if history else 0
        latest = await db.get(BriefVersion, (ctx.ws, oid, head)) if head else None
        if version is not None:
            row = await db.get(BriefVersion, (ctx.ws, oid, version))
            if row is None:
                raise intake._not_found()
            return _view(ctx, row.snapshot, history, row, historical=True)

        if writing:
            fingerprint = catalog.digest([oid, command.model_dump()])
            prior = await _by_request(ctx, command.request_id)
            if prior and prior.digest != fingerprint:
                raise HTTPException(409, "该简报请求号已用于其他操作或内容")
            if prior:
                live = await _live(ctx, oid, Draft.model_validate(latest.snapshot["draft"]))
                return {**_view(ctx, live, history, latest),
                        "receipt": {"request_id": prior.request_id, "version": prior.version}}

        if command and (command.expected_revision != order.revision or
                        command.expected_profile_revision != ctx.profile.revision or
                        command.expected_version != head):
            raise _changed()
        if command:
            draft = command.draft
        else:
            draft = Draft.model_validate(latest.snapshot["draft"]) if latest else None
        live = await _live(ctx, oid, draft)
        result = _view(ctx, live, history, latest, preview=command is not None)
        if not writing:
            return result

        action = command.action
        checks = _checks(command)
        if action == "cancel":
            if not latest or latest.action != "confirm" or latest.snapshot["draft"] != live["draft"]:
                raise _changed()
        elif command.preview_hash != result["preview_hash"]:
            raise _changed()
        if action == "confirm":
            if not all(checks.values()):
                raise HTTPException(422, "请分别核对脚本、素材使用范围与制作上限")
            if not result["can_confirm"]:
                raise HTTPException(422, "；".join(result["missing"]) or "当前内容已确认")
        elif any(checks.values()):
            raise HTTPException(422, "保存草稿或取消时不接受确认标记")
        elif action == "save" and result["status"] == "confirmed":
            raise HTTPException(409, "当前版本已确认，请先修改方案或取消确认")

        row = BriefVersion(**ctx.scope, order_id=oid, version=head + 1, action=action,
                           request_id=command.request_id, digest=fingerprint, created_at=ctx.now,
                           snapshot={**live, "checks": checks, "previous_version": head})
        db.add(row)
        history.append(dict(version=row.version, actor_id=row.actor_id, action=action, at=_stamp(row.created_at)))
        response = _view(ctx, live, history, row)
        response["receipt"] = dict(request_id=row.request_id, version=row.version)
        await db.commit()
        return response
