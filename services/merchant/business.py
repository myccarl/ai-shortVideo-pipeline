"""Order-only operating records. These are manual entries and never submit payments or posts."""

from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from fastapi import HTTPException
from pydantic import Field

from db import connection
from services.merchant import canvas, catalog, delivery, intake, reviews
from services.merchant.contracts import (
    Command,
    EditOrder,
    Form,
    Money,
    OrderFields,
    Target,
    Text,
    Title,
)

PRIVATE = "_operations"


class Accounts(Form):
    quoted: Money = ""
    reserved: Money = ""
    estimated: Money = ""
    pending: Money = ""
    spent: Money = ""
    supplier_refund: Money = ""
    received: Money = ""
    refunded: Money = ""
    rate: Money = ""
    contact: int = Field(ge=0)
    production: int = Field(ge=0)
    rework: int = Field(ge=0)
    waiting: int = Field(ge=0)
    checked: bool
    evidence: Title = ""


class Publication(Form):
    platform: Target
    account: Target
    work: Target
    published: Target
    evidence: Target
    changes: Text = ""
    check: Literal["unknown", "busy", "failed", "rejected", "passed"]


class Entry(Command):
    sequence: int
    value: Accounts | Publication
    package_id: str = ""
    note: Text = ""


class Repeat(Command):
    package_id: str
    product: Target
    reuse: Text = ""


def totals(values):
    a = Accounts.model_validate(values)
    if any((a.spent, a.received, a.refunded, a.supplier_refund)) and not a.evidence:
        raise HTTPException(422, "请填写收支凭证编号")
    spent = Decimal(a.spent or 0) - Decimal(a.supplier_refund or 0)
    net = Decimal(a.received or 0) - Decimal(a.refunded or 0)
    if min(net, spent) < 0:
        raise HTTPException(422, "退款不能超过原金额")
    minutes = a.contact + a.production + a.rework
    labor = (minutes * Decimal(a.rate or 0) / 60).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    complete = (
        a.checked and a.spent and a.received and (not minutes or a.rate) and not Decimal(a.pending or 0)
    )
    return dict(
        minutes=minutes,
        paid=net > 0,
        net=str(net) if a.received else None,
        spent=str(spent) if a.spent else None,
        contribution=str(net - spent - labor) if complete else None,
    )


def _last(entries):
    return next((totals(e["value"]) for e in reversed(entries) if "received" in e["value"]), None)


async def _view(ctx, order):
    data = order.fields.get(PRIVATE, {})
    entries = data.get("entries", [])
    summary = _last(entries)
    prior = data.get("from_order")
    pair = None
    if prior and summary:
        parent = await ctx.order(prior)
        old = _last(parent.fields.get(PRIVATE, {}).get("entries", []))
        if old and old["contribution"] is not None and summary["contribution"] is not None:
            pair = str(Decimal(old["contribution"]) + Decimal(summary["contribution"]))
    return {
        **ctx.scope,
        "order_id": order.id,
        "revision": order.revision,
        **data,
        "entries": entries,
        "summary": summary,
        "pair": pair,
    }


async def desk(principal, oid, body=None):
    async with connection.get_session_factory()() as db:
        ctx = await canvas._context(db, principal, body, writing=bool(body))
        order = await ctx.order(oid)
        if not body:
            return await _view(ctx, order)
        data = order.fields.get(PRIVATE, {})
        entries = data.get("entries", [])
        digest = catalog.digest(body.model_dump())
        for event in entries:
            if event["actor"] == ctx.actor and event["request_id"] == body.request_id:
                if event["digest"] != digest:
                    raise delivery.conflict()
                return await _view(ctx, order)
        intake._revision(order.revision, body.expected_revision)
        if body.sequence != len(entries):
            raise HTTPException(409, "请刷新经营记录")
        if isinstance(body.value, Accounts):
            totals(body.value)
        else:
            _published(body.value)
            await _approved(ctx, oid, body.package_id)
        event = dict(
            at=ctx.now.isoformat(),
            actor=ctx.actor,
            value=body.value.model_dump(),
            note=body.note,
            request_id=body.request_id,
            digest=digest,
            package_id=body.package_id,
        )
        order.fields = {**order.fields, PRIVATE: {**data, "entries": [*entries, event]}}
        result = await _view(ctx, order)
        await db.commit()
        return result


def _published(value):
    try:
        when = datetime.fromisoformat(value.published)
        if not when.tzinfo or when > datetime.now(timezone.utc):
            raise ValueError
    except ValueError:
        raise HTTPException(422, "请核对实际发布时间") from None


async def _approved(ctx, oid, digest):
    if not reviews.enabled(ctx.ws):
        raise intake._not_found()
    rounds = (await ctx.db.execute(reviews._rounds(ctx.ws, oid))).scalars()
    for r in rounds:
        if delivery.current(r) and r.snapshot["package"]["digest"] == digest:
            return r
    raise delivery.conflict()


async def repeat(ctx, oid, body):
    prior = await ctx.read_orders(oid, recheck_sources=True)
    intake._revision(prior["revision"], body.expected_revision)
    approved = await _approved(ctx, oid, body.package_id)
    row = await reviews._binding(ctx, approved.version, oid)
    used, _ = canvas._frozen_dependencies(row)
    # Copy references only. New purposes, expiry and evidence belong to the new order.
    sources = [
        dict(kind=g["kind"], source_id=g["source_id"])
        for g in prior["grants"]
        if g["id"] in used and "production" in g["effective"]
    ]
    fields = OrderFields(product=body.product, timezone=prior["fields"]["timezone"])
    new = EditOrder(
        **ctx.scope, request_id=body.request_id, expected_revision=ctx.profile.revision, fields=fields
    )
    key, revision, _ = await ctx.save_order(new, None)
    await ctx.db.flush()
    order = await ctx.order(key)
    order.fields = {
        **order.fields,
        PRIVATE: dict(
            from_order=oid,
            from_version=approved.version,
            style=prior["profile"].get("tone", ""),
            reuse=body.reuse,
            sources=sources,
        ),
    }
    return key, revision, "同店复购 " + oid
