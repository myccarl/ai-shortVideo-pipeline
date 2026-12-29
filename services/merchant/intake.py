"""Workspace-scoped intake. Commercial approval and generation are deliberately absent."""
from __future__ import annotations

import asyncio
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import ProgrammingError

from config.settings import get_settings
from db import connection
from db.models import AssetGrant, CommercialOrder, MerchantProfile, MerchantRequest, UserAccount, Workspace
from services.accounts.context import Principal
from services.merchant import catalog
from services.merchant.contracts import AddGrant, DetachGrant, EditOrder, EditProfile, Withdraw


def enabled(workspace_id):
    return workspace_id in {i.strip() for i in get_settings().merchant_workspaces.split(",") if i.strip()}


def canvas_enabled(workspace_id):
    return enabled(workspace_id) and workspace_id in {
        v.strip() for v in get_settings().ecom_canvas_workspaces.split(",") if v.strip()
    }


async def with_access(me):
    """Hide the entry on unchanged workspaces. Retain a way to withdraw after switch-off."""
    if not me.get("user_id"):
        return me
    ws = me["workspace"]["id"]
    if enabled(ws):
        return {**me, "merchant_enabled": True, "ecom_canvas_enabled": canvas_enabled(ws)}
    try:
        async with connection.get_session_factory()() as db:
            if await db.get(MerchantProfile, ws):
                return {**me, "merchant_readonly": True}
    except ProgrammingError as exc:
        # A rolling deployment with 035 and intake disabled must not break sign-in.
        if getattr(exc.orig, "sqlstate", None) != "42P01":
            raise
    return me


def _not_found():
    return HTTPException(404, "商家空间或记录不可用")


def _revision(actual, expected):
    if actual != expected:
        raise HTTPException(409, "资料或工单已更新，请刷新后核对")


def _select_source(sources, kind, key, expected):
    if not key:
        return ""
    source = sources.get(key)
    if not source or source["kind"] != kind:
        raise _not_found()
    if source["digest"] != expected:
        raise HTTPException(409, "素材内容已变化，请重新选择")
    return source["digest"]


def _changed(sources, key, original):
    return bool(key and sources.get(key, {}).get("digest") != original)


def _scopes(terms):
    return [key for key, field in (("production", "production"), ("service", "services"),
                                   ("review", "reviewers"), ("showcase", "showcase")) if terms[field]]


# Server-only membership in the current order revision, separate from the
# append-only permission evidence. Legacy 036 orders start with all items in use.
_DETACHED = "_detached_grant_ids"
# Server-only evidence, independent of the editable order and the media directory.
CLIP_BINDINGS = "_clip_bindings"


def _required_sources(order):
    return {(kind, key) for kind, key in (
        ("product", order.fields["product_id"]), ("brand", order.profile["brand_id"])
    ) if key}


def _retire(order, items):
    ids = set(order.fields.get(_DETACHED, ()))
    ids.update(item.id for item in items)
    # Replace the JSON object so SQLAlchemy persists the change atomically.
    order.fields = {**order.fields, _DETACHED: sorted(ids)}


def _blocked(t, sources, now, selected):
    blocked = ""
    if not selected:
        blocked = "已移出本次制作"
    elif not (t["owner"] and t["evidence_ref"] and t["expires_on"]):
        blocked = "权属、授权凭证或期限待补"
    elif now.astimezone(ZoneInfo(t["timezone"])).date().isoformat() > t["expires_on"]:
        blocked = "已过保留期限"
    elif t["kind"] != "manual" and _changed(sources, t["source_id"], t["source_digest"]):
        blocked = "素材已变化或不可用，请重新核对授权"
    return blocked


def _grant_view(row, sources, now, detached, required):
    t = row.terms
    revoked = sorted({p for w in row.withdrawals for p in w["purposes"]})
    selected = row.id not in detached
    blocked = _blocked(t, sources, now, selected)
    allowed = [p for p in _scopes(t) if p not in revoked and not blocked]
    return {**t, "id": row.id, "name": row.name, "withdrawals": row.withdrawals, "revoked": revoked,
            "selected": selected, "removable": selected and (t["kind"], t["source_id"]) not in required,
            "effective": allowed, "blocked_reason": blocked or ("" if allowed else "暂无可用许可")}


def _permits(grant, purpose, target):
    """Check a current locked projection, never a replayed receipt or client-supplied flags."""
    if purpose not in grant["effective"]:
        return False
    if purpose in ("service", "review"):
        return target in grant["services" if purpose == "service" else "reviewers"]
    return True


def _missing(order, grants, changed, members):
    f = order.fields
    required = {
        "approver_code": "指定确认人", "product": "单品", "goal": "制作目标", "channel": "渠道",
        "seconds": "约定时长", "due_date": "交付日", "fee_mode": "收费方式", "rounds": "修改轮数",
        "budget_cny": "制作上限", "request_text": "需求原话",
    }
    missing = [label for key, label in required.items() if f[key] in ("", None)]
    if f["assignee_id"] not in members:
        missing.append("有效经办人")
    if bool(f["promo_start"]) != bool(f["promo_end"]):
        missing.append("完整活动日期")
    if changed:
        missing.append("来源变更待核对")
    # Revoking a selected item must block production. Only a change of
    # selection retires it, and the linked product and brand remain mandatory.
    needed = _required_sources(order)
    needed.update((g["kind"], g["source_id"]) for g in grants if g["selected"])
    permitted = {(g["kind"], g["source_id"]) for g in grants if "production" in g["effective"]}
    if not needed or needed - permitted:
        missing.append("素材制作许可")
    return missing


def _event(row):
    stamp = row.created_at
    if stamp.tzinfo is None:  # SQLite stores UTC without offsets.
        stamp = stamp.replace(tzinfo=timezone.utc)
    return {"actor_id": row.actor_id, "event": row.event, "at": stamp.isoformat(), "revision": row.revision}


class Intake:
    """One short transaction per operation. Workspace first, then accounts in ID order."""

    def __init__(self, db, principal):
        self.db = db
        self.ws = principal.workspace_id
        self.actor = principal.user_id
        self.scope = {"workspace_id": self.ws, "actor_id": self.actor}

    async def load(self, command=None, *, load_catalog=True):
        if not self.actor:
            raise HTTPException(401, "请使用所属工作区的个人账号登录")
        if command and (command.workspace_id != self.ws or command.actor_id != self.actor):
            raise _not_found()
        # Read the scoped library outside the budget lock. Never infer ownership
        # from the process-wide default workspace.
        self.sources = await asyncio.to_thread(catalog.sources, self.ws) if load_catalog else {}
        ws = (await self.db.execute(select(Workspace).where(
            Workspace.id == self.ws, Workspace.disabled.is_(False)
        ).with_for_update(read=command is None))).scalar_one_or_none()
        if not ws:
            raise _not_found()
        users = select(UserAccount).where(
            UserAccount.workspace_id == self.ws, UserAccount.disabled.is_(False)
        ).order_by(UserAccount.id).with_for_update(read=True)
        self.members = {u.id: u.display_name or u.username for u in (await self.db.execute(users)).scalars()}
        if self.actor not in self.members:
            raise _not_found()
        self.profile = await self.db.get(MerchantProfile, self.ws)
        self.readonly = not enabled(self.ws)
        if self.readonly and (not self.profile or (command and not isinstance(command, Withdraw))):
            raise _not_found()
        # A wait on the workspace lock can outlast a file replacement. Re-read
        # only the exact binding being approved, not the whole shop under lock.
        if isinstance(command, AddGrant) and command.grant.kind != "manual":
            await self.recheck(command.grant.source_id)
        elif isinstance(command, EditProfile):
            await self.recheck(command.profile.brand_id)
        elif isinstance(command, EditOrder):
            await self.recheck(command.fields.product_id)
        self.now = datetime.now(timezone.utc)

    async def recheck(self, *keys):
        bound = set(keys) - {""}
        if not bound:
            return
        latest = await asyncio.to_thread(catalog.sources, self.ws, bound)
        for key in bound - latest.keys():
            self.sources.pop(key, None)
        self.sources.update(latest)

    def merchant(self):
        p = self.profile
        return {
            **self.scope, "readonly": self.readonly, "revision": p.revision if p else 0,
            "profile": p.profile if p else dict(name="", industry="", audience="", tone="", cta="none",
                                                forbidden="", brand_id="", asset_scope=""),
            "source_changed": bool(p and _changed(self.sources, p.profile["brand_id"], p.brand_digest)),
            "members": [{"id": key, "name": name} for key, name in self.members.items()],
            "sources": [] if self.readonly else list(self.sources.values()),
        }

    async def order(self, oid):
        item = (await self.db.execute(select(CommercialOrder).where(
            CommercialOrder.workspace_id == self.ws, CommercialOrder.id == oid
        ))).scalar_one_or_none()
        if item is None:
            raise _not_found()
        return item

    async def grants(self, oid):
        query = select(AssetGrant).where(AssetGrant.workspace_id == self.ws)
        if oid:
            query = query.where(AssetGrant.order_id == oid)
        return (await self.db.execute(query.order_by(AssetGrant.created_at, AssetGrant.id))).scalars().all()

    async def read_orders(self, oid=None, *, recheck_sources=False):
        if oid:
            orders = [await self.order(oid)]
        else:
            orders = (await self.db.execute(select(CommercialOrder).where(
                CommercialOrder.workspace_id == self.ws
            ).order_by(CommercialOrder.created_at.desc(), CommercialOrder.id))).scalars().all()
        rows = await self.grants(oid)
        if recheck_sources:
            # A retry may refer to a different product than the current order.
            # After the workspace lock, refresh only the bindings we will project.
            keys = {row.terms["source_id"] for row in rows if row.terms["kind"] != "manual"}
            for order in orders:
                keys.update((order.profile["brand_id"], order.fields["product_id"]))
            await self.recheck(*keys)
            self.now = datetime.now(timezone.utc)
        by_order, history = defaultdict(list), defaultdict(list)
        for row in rows:
            by_order[row.order_id].append(row)
        query = select(MerchantRequest.entity_id, MerchantRequest.created_at, MerchantRequest.event,
                       MerchantRequest.revision, MerchantRequest.actor_id).where(MerchantRequest.workspace_id == self.ws)
        if oid:
            query = query.where(MerchantRequest.entity_id == oid)
        for row in (await self.db.execute(query.order_by(MerchantRequest.revision))).all():
            history[row.entity_id].append(_event(row))
        counts = dict(materials=0, production=0, feedback=0, delivery=0)
        result = []
        for row in orders:
            changed = (_changed(self.sources, row.profile["brand_id"], row.brand_digest) or
                       _changed(self.sources, row.fields["product_id"], row.product_digest))
            fields = dict(row.fields)
            detached = set(fields.pop(_DETACHED, ()))
            fields.pop(CLIP_BINDINGS, None)
            fields.pop("_operations", None)
            required = _required_sources(row)
            grants = [_grant_view(g, self.sources, self.now, detached, required) for g in by_order[row.id]]
            missing = _missing(row, grants, changed, self.members)
            status = "materials" if missing else "production"
            counts[status] += 1
            result.append({
                **self.scope, "id": row.id, "fields": fields, "revision": row.revision, "status": status,
                "profile": row.profile, "profile_revision": row.profile_revision,
                "profile_changed": self.profile.revision != row.profile_revision,
                "source_changed": changed, "missing": missing, "grants": grants, "history": history[row.id],
            })
        return result[0] if oid else {**self.scope, "counts": counts, "orders": result}

    def save_profile(self, cmd):
        data = cmd.profile.model_dump()
        p = self.profile
        _revision(p.revision if p else 0, cmd.expected_revision)
        if not p:
            self.profile = p = MerchantProfile(workspace_id=self.ws, revision=0)
            self.db.add(p)
        if not p.revision or data["brand_id"] != p.profile["brand_id"] or cmd.source_digest:
            p.brand_digest = _select_source(self.sources, "brand", data["brand_id"], cmd.source_digest)
        p.profile = data
        p.revision += 1
        return "", p.revision, "更新商家资料"

    async def save_order(self, cmd, oid):
        p = self.profile
        if not p:
            raise _not_found()
        data = cmd.fields.model_dump()
        if oid:
            row = await self.order(oid)
            _revision(row.revision, cmd.expected_revision)
            event = "修改工单"
        else:
            _revision(p.revision, cmd.expected_revision)
            row = CommercialOrder(id=_id(), workspace_id=self.ws, profile_revision=p.revision,
                                  profile=p.profile, brand_digest=p.brand_digest, revision=0)
            self.db.add(row)
            event = "新建工单"
        data["assignee_id"] = data["assignee_id"] or self.actor
        if data["assignee_id"] not in self.members:
            raise _not_found()
        if oid and data["assignee_id"] != row.fields["assignee_id"]:
            event = f"转交经办人 {row.fields['assignee_id']} → {data['assignee_id']}"
        if not oid or data["product_id"] != row.fields["product_id"] or cmd.source_digest:
            row.product_digest = _select_source(self.sources, "product", data["product_id"], cmd.source_digest)
        if oid:
            previous = row.fields["product_id"]
            if previous and previous != data["product_id"]:
                _retire(row, (g for g in await self.grants(oid)
                              if g.terms["kind"] == "product" and g.terms["source_id"] == previous))
            for private in (_DETACHED, CLIP_BINDINGS, "_operations"):
                if private in row.fields:
                    data[private] = row.fields[private]
        row.fields = data
        row.revision += 1
        return row.id, row.revision, event

    async def change_grant(self, cmd, oid, gid):
        order = await self.order(oid)
        grants = await self.grants(oid)
        detached = set(order.fields.get(_DETACHED, ()))
        if isinstance(cmd, (Withdraw, DetachGrant)):
            row = next((r for r in grants if r.id == gid), None)
            if not row:
                raise _not_found()
            _revision(order.revision, cmd.expected_revision)
            if isinstance(cmd, DetachGrant):
                if row.id in detached:
                    raise HTTPException(409, "该素材已移出本次制作")
                if (row.terms["kind"], row.terms["source_id"]) in _required_sources(order):
                    raise HTTPException(409, "关联商品或开单品牌不能单独移出")
                _retire(order, [row])
                order.revision += 1
                return order.id, order.revision, "移出本次制作 " + row.id
            already = {p for w in row.withdrawals for p in w["purposes"]}
            if not set(cmd.purposes) <= set(_scopes(row.terms)) - already:
                raise HTTPException(409, "指定许可不存在或已撤回")
            from services.merchant import reviews
            affected = await reviews.affected(self, oid, gid) if {"review", "production"} & set(cmd.purposes) else []
            row.withdrawals = [*row.withdrawals, {
                "actor_id": self.actor, "at": self.now.isoformat(), "reason": cmd.reason,
                "purposes": sorted(set(cmd.purposes)), "affected_reviews": affected,
                "pending_files": [row.terms["source_id"]],
            }]
            event = "撤回素材许可 " + row.id
        else:
            _revision(order.revision, cmd.expected_revision)
            t = cmd.grant.model_dump()
            key, kind = t["source_id"], t["kind"]
            if kind != "manual":
                _select_source(self.sources, kind, key, t["source_digest"])
            t["timezone"] = order.fields["timezone"]
            if t["expires_on"] and self.now.astimezone(ZoneInfo(t["timezone"])).date().isoformat() > t["expires_on"]:
                raise HTTPException(422, "保留期限已过")
            previous = [old for old in grants if old.id not in detached
                        and (old.terms["kind"], old.terms["source_id"]) == (kind, key)]
            for old in previous:
                revoked = {p for w in old.withdrawals for p in w["purposes"]}
                if set(_scopes(old.terms)) - revoked:
                    raise HTTPException(409, "这份素材仍有未撤回的许可，请先撤回再重新登记")
            if previous:
                _retire(order, previous)
            row = AssetGrant(id=_id(), workspace_id=self.ws, order_id=order.id, terms=t, withdrawals=[],
                             name=key if kind == "manual" else self.sources[key]["name"], created_at=self.now)
            self.db.add(row)
            event = "登记素材许可 " + row.id
        order.revision += 1
        return order.id, order.revision, event

    async def write(self, cmd, oid=None, gid=None):
        digest = catalog.digest([type(cmd).__name__, oid, gid, cmd.model_dump()])
        prior = (await self.db.execute(select(MerchantRequest).where(
            MerchantRequest.workspace_id == self.ws, MerchantRequest.actor_id == self.actor,
            MerchantRequest.request_id == cmd.request_id,
        ))).scalar_one_or_none()
        if prior:
            if prior.digest != digest:
                raise HTTPException(409, "该请求号已用于其他操作或内容")
            # Replay acknowledges the original write but returns a single live
            # projection. Even without an edit, a grant can expire or lose its source.
            if prior.entity_id:
                current = await self.read_orders(prior.entity_id, recheck_sources=True)
            else:
                await self.recheck(self.profile.profile["brand_id"])
                current = self.merchant()
            if current["revision"] != prior.revision:
                current["receipt"] = {"request_id": prior.request_id, "order_id": prior.entity_id,
                                      "revision": prior.revision}
            return current
        from services.merchant import business
        if isinstance(cmd, business.Repeat):
            entity, revision, event = await business.repeat(self, oid, cmd)
        elif isinstance(cmd, EditProfile):
            entity, revision, event = self.save_profile(cmd)
        elif isinstance(cmd, EditOrder):
            entity, revision, event = await self.save_order(cmd, oid)
        else:
            entity, revision, event = await self.change_grant(cmd, oid, gid)
        await self.db.flush()
        receipt = MerchantRequest(**self.scope, request_id=cmd.request_id, digest=digest, entity_id=entity,
                                  revision=revision, event=event, created_at=self.now)
        if entity:
            result = await self.read_orders(entity)
            result["history"].append(_event(receipt))
            # Rebuild history from the revision stream, rather than duplicating
            # the entire grant ledger and all prior events on every edit.
            receipt.snapshot = {k: v for k, v in result.items() if k not in ("grants", "history")}
            receipt.snapshot["grants"] = [g["id"] for g in result["grants"]]
            receipt.snapshot["selected_grants"] = [g["id"] for g in result["grants"] if g["selected"]]
        else:
            result = self.merchant()
            receipt.snapshot = {k: result[k] for k in ("profile", "revision", "source_changed")}
        self.db.add(receipt)
        await self.db.commit()
        return result


def _id():
    return uuid.uuid4().hex[:16].upper()


async def execute(principal: Principal, command, order_id=None, grant_id=None):
    async with connection.get_session_factory()() as db:
        intake = Intake(db, principal)
        await intake.load(command)
        return await intake.write(command, order_id, grant_id)


async def read(principal: Principal, *, orders=False, order_id=None):
    async with connection.get_session_factory()() as db:
        intake = Intake(db, principal)
        await intake.load()
        if orders:
            data = await intake.read_orders(order_id)
            from services.merchant import reviews
            if reviews.enabled(intake.ws):
                await reviews.statuses(intake, data, order_id)
            return data
        return intake.merchant()


async def permitted(principal: Principal, order_id: str, grant_id: str, purpose: str, target: str = "") -> bool:
    """Read-only purpose check. A permission alone never authorizes dispatch or publication."""
    async with connection.get_session_factory()() as db:
        intake = Intake(db, principal)
        await intake.load(load_catalog=False)
        order = await intake.order(order_id)
        for row in await intake.grants(order_id):
            if row.id == grant_id:
                if row.terms["kind"] != "manual":
                    await intake.recheck(row.terms["source_id"])
                grant = _grant_view(row, intake.sources, datetime.now(timezone.utc),
                                    set(order.fields.get(_DETACHED, ())), _required_sources(order))
                return not intake.readonly and _permits(grant, purpose, target)
        raise _not_found()


async def lookup(principal: Principal, request_id: str):
    """Recover a lost acknowledgement without putting client data into browser storage."""
    async with connection.get_session_factory()() as db:
        intake = Intake(db, principal)
        await intake.load(load_catalog=False)
        row = (await db.execute(select(MerchantRequest.entity_id, MerchantRequest.revision).where(
            MerchantRequest.workspace_id == intake.ws, MerchantRequest.actor_id == intake.actor,
            MerchantRequest.request_id == request_id,
        ))).one_or_none()
        return {**intake.scope, "request_id": request_id, "found": row is not None,
                "order_id": row.entity_id if row else "", "revision": row.revision if row else 0}
