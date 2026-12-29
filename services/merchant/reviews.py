"""Client review of frozen versions. A revision confirmation never authorizes delivery."""
import asyncio
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select

from config.settings import get_settings
from db import connection
from db.models import DeliveryVersion, ReviewRound, ReviewSession
from services.accounts.context import Principal
from services.merchant import canvas, delivery, intake
from services.merchant.contracts import Command, Form, Target

SESSION = timedelta(hours=2)


class Invite(Command):
    version: int = Field(ge=1, lt=2**31)
    reviewer: Target
    previous_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    final: delivery.Final | None = None
    hours: int = Field(default=72, ge=1)
    message: str = Field(default="", max_length=500)


class Confirmation(Form):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{8,64}$")
    version: int
    previous_version: int


class Note(Form):
    category: Literal["画面", "商品", "价格", "口播", "声音", "字幕", "封面", "其他"]
    text: str = Field(min_length=1, max_length=1000)
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)


class Batch(Form):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{8,64}$")
    comments: list[Note] = Field(min_length=1, max_length=100)


class Resolution(Form):
    status: Literal["pending", "working", "done", "skipped", "clarify"]
    result: str = Field(default="", max_length=500)
    new_ms: int | None = Field(default=None, ge=0)
    merged_into: int | None = Field(default=None, ge=0)


class Record(Batch):
    evidence: Target


def enabled(ws):
    return intake.canvas_enabled(ws) and ws in {
        s.strip() for s in get_settings().client_review_workspaces.split(",") if s.strip()
    }


def _utc(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _until(day, zone):
    return (datetime.fromisoformat(day).replace(tzinfo=ZoneInfo(zone)) + timedelta(days=1)).astimezone(timezone.utc)


def _permissions(order, row):
    required, _ = canvas._frozen_dependencies(row)
    grants = [g for g in order["grants"] if g["id"] in required]
    if not canvas._allowed(order, row) or len(grants) != len(required):
        return set(), None
    reviewers = set.intersection(*(set(g["reviewers"]) if "review" in g["effective"] else set() for g in grants))
    if not reviewers:
        return set(), None
    limit = min(_until(g["expires_on"], g["timezone"]) for g in grants)
    fields = order["fields"]
    if fields["promo_end"]:
        limit = min(limit, _until(fields["promo_end"], fields["timezone"]))
    return reviewers, limit


def _rounds(ws, oid):
    return select(ReviewRound).filter_by(workspace_id=ws, order_id=oid).order_by(ReviewRound.created_at.desc())


async def affected(ctx, oid, grant_id):
    if not enabled(ctx.ws):
        return []
    current = (await ctx.db.execute(_rounds(ctx.ws, oid).limit(1))).scalar_one_or_none()
    if current and _active(current, ctx.now):
        previous = current.snapshot.get("previous")
        for number in [current.version] + ([previous["version"]] if previous else []):
            row = await _binding(ctx, number, oid)
            if grant_id in canvas._frozen_dependencies(row)[0]:
                return [current.id]
    return []


def _active(r, now):
    return not r.revoked_at and now < _utc(r.expires_at)


def _internal(r):
    confirmed = r.feedback.get("confirmed_at") if r.feedback else None
    return dict(id=r.id, version=r.version, reviewer=r.reviewer, created_at=_utc(r.created_at),
                expires_at=_utc(r.expires_at), revoked=bool(r.revoked_at),
                previous_version=r.snapshot.get("previous", {}).get("version"),
                confirmed_at=confirmed, feedback=None if confirmed else r.feedback, **delivery.summary(r, staff=True),
                message=r.snapshot["message"])


async def panel(ctx, order, rows):
    options = {}
    for row in rows:
        names, limit = _permissions(order, row)
        if limit and limit > ctx.now:
            options[row[1].version] = sorted(names)
    rounds = (await ctx.db.execute(_rounds(ctx.ws, order["id"]))).scalars().all()
    active = next((r for r in rounds if _active(r, ctx.now)), None)
    approved = rounds[0] if rounds and delivery.current(rounds[0]) else None
    return dict(active_review_id=active.id if active else None,
                approved_package_id=approved.snapshot["package"]["digest"] if approved else None,
                approver=order["fields"]["approver_code"], unresolved=delivery.unfinished(rounds),
                rounds_used=sum(bool(r.feedback and r.feedback["comments"]) for r in rounds),
                reviews=[_internal(r) for r in rounds], reviewers=options)


async def for_canvas(ctx, view):
    # An unrelated upload starts a new line even if both videos have an empty timeline.
    first = view.get("cut_sheet", {}).get("master_version", view["version"])
    query = _rounds(ctx.ws, view["order_id"]).where(ReviewRound.version.between(first, view["version"]))
    return [_internal(r) for r in (await ctx.db.execute(query)).scalars()
            if r.feedback and r.feedback["comments"] and r.snapshot["timeline_digest"] == view["timeline_digest"]]


async def resolve(principal, oid, rid, index, body):
    async with connection.get_session_factory()() as db:
        ctx = await canvas._context(db, principal)
        if not enabled(ctx.ws):
            raise intake._not_found()
        active = (await db.execute(_rounds(ctx.ws, oid).limit(1).with_for_update())).scalar_one_or_none()
        if active and _active(active, ctx.now) and "package" in active.snapshot and not active.feedback:
            raise HTTPException(409, "请先撤销当前终审链接")
        query = _rounds(ctx.ws, oid).filter_by(id=rid).with_for_update()
        r = (await db.execute(query)).scalar_one_or_none()
        if not r or not r.feedback or not 0 <= index < len(r.feedback["comments"]):
            raise intake._not_found()
        # Batch order is immutable. Keep internal decisions out of the customer's retry comparison.
        decision = dict(status=body.status, actor_id=ctx.actor, at=ctx.now.isoformat())
        if body.result:
            decision["result"] = body.result
        if body.new_ms is not None:
            decision["new_ms"] = body.new_ms
        if body.merged_into is not None:
            target = r.feedback.get("handling", {}).get(str(body.merged_into), {})
            if index == body.merged_into or target.get("status") != "done" or "merged_into" in target:
                raise HTTPException(409, "请刷新并核对批注")
            decision = {**target, "actor_id":ctx.actor, "at":ctx.now.isoformat(), "merged_into":body.merged_into}
        handling = {**r.feedback.get("handling", {}), str(index): decision}
        r.feedback = {**r.feedback, "handling": handling}
        await db.commit()
        return decision


async def _comparison(ctx, order, body, duration):
    query = _rounds(ctx.ws, order["id"]).filter_by(id=body.previous_id)
    old = (await ctx.db.execute(query)).scalar_one_or_none()
    if (not old or old.reviewer != body.reviewer or old.version >= body.version
            or not old.feedback or not old.feedback["comments"]):
        raise intake._not_found()
    row = await _binding(ctx, old.version, old.order_id)
    limit = _review_until(order, row, old.reviewer, old.snapshot, ctx.now)
    if not await canvas._intact(ctx, row[0]):
        raise HTTPException(409, "请核对成片及备份")
    # Freeze only the previous reviewer's comments and public progress labels.
    handling = old.feedback.get("handling", {})
    notes = [{**{k: n[k] for k in ("category", "text", "start_ms", "end_ms")},
              "status": handling.get(str(i), {}).get("status", "pending")}
             for i, n in enumerate(old.feedback["comments"])]
    for i, note in enumerate(notes):
        decision = handling.get(str(i), {})
        if decision.get("result"):
            note["result"] = decision["result"]
        if decision.get("new_ms") is not None and decision["new_ms"] < duration:
            note["new_ms"] = decision["new_ms"]
    return dict(version=old.version, duration_ms=old.snapshot["duration_ms"], comments=notes,
                media_sha256=old.snapshot["media_sha256"], timeline_digest=old.snapshot["timeline_digest"]), limit


async def preview(principal, oid, body):
    async with connection.get_session_factory()() as db:
        ctx = await canvas._context(db, principal)
        if not enabled(ctx.ws):
            raise intake._not_found()
        order = await ctx.read_orders(oid, recheck_sources=True)
        row = await _binding(ctx, body.version, oid)
        package, files = await delivery.prepare(ctx, order, row, body)
        return {**package, "covers": delivery.images(files)}


async def invite(principal, oid, body, key, code=""):
    async with connection.get_session_factory()() as db:
        ctx = await canvas._context(db, principal, body, writing=True)
        if not enabled(ctx.ws):
            raise intake._not_found()
        order = await ctx.read_orders(oid, recheck_sources=True)
        row = await _binding(ctx, body.version, oid)
        names, limit = _permissions(order, row)
        if body.reviewer not in names or limit <= ctx.now:
            raise HTTPException(422, "请核对本版所有素材的指定审看人及许可期限")
        approval_key = delivery.secret(code) if body.final else None
        prior = (await db.execute(select(ReviewRound).filter_by(
            workspace_id=ctx.ws, actor_id=ctx.actor, request_id=body.request_id))).scalar_one_or_none()
        if prior:
            if (prior.order_id != oid or prior.invite_hash != _digest(key) or prior.snapshot.get("approval_key") != approval_key
                    or prior.snapshot["input"] != body.model_dump(exclude_none=True) or not _active(prior, ctx.now)):
                raise HTTPException(409, "请刷新并核对原邀请")
            return _internal(prior)
        intake._revision(order["revision"], body.expected_revision)
        current = (await db.execute(_rounds(ctx.ws, oid).limit(1))).scalar_one_or_none()
        previous = None
        if body.previous_id:
            previous, old_limit = await _comparison(ctx, order, body, row[0].snapshot["source"]["duration_ms"])
            limit = min(limit, old_limit)
        if current and _active(current, ctx.now):
            if current.id != (body.final.replace_id if body.final else body.previous_id):
                raise HTTPException(409, "已有有效邀请，请先撤销原链接再开启新一轮")
            # Close the reviewed link in the same transaction as issuing its replacement.
            current.revoked_at, current.revoked_by = ctx.now, ctx.actor
        src, version, _ = row
        if not await canvas._intact(ctx, src):
            raise HTTPException(409, "请核对成片及备份")
        film = src.snapshot["source"]
        expiry = limit
        if body.hours * 3600 < (limit - ctx.now).total_seconds():
            expiry = ctx.now + timedelta(hours=body.hours)
        snapshot = dict(shop=order["profile"]["name"], product=order["fields"]["product"],
                        duration_ms=film["duration_ms"], message=body.message, has_cover=bool(film.get("cover")),
                        media_sha256=version.media_sha256, timeline_digest=version.timeline_digest,
                        input=body.model_dump(exclude_none=True))
        if body.final:
            if (body.previous_id or body.reviewer != order["fields"]["approver_code"]
                    or approval_key == _digest(key)):
                raise intake._not_found()
            package, _ = await delivery.prepare(ctx, order, row, body.final)
            if body.final.digest != package["digest"] or limit <= ctx.now:
                raise delivery.conflict()
            snapshot.update(package=package, order_revision=order["revision"],
                            profile_revision=ctx.profile.revision, approval_key=approval_key)
        if previous:
            snapshot["previous"] = previous
        r = ReviewRound(id=secrets.token_hex(16), **ctx.scope, order_id=oid, version=version.version,
                        reviewer=body.reviewer, request_id=body.request_id, invite_hash=_digest(key),
                        snapshot=snapshot, created_at=ctx.now, expires_at=expiry)
        db.add(r)
        await db.commit()
        return _internal(r)


async def _binding(ctx, version, oid):
    row = (await ctx.db.execute(canvas._bindings(ctx, order_id=oid).where(
        DeliveryVersion.version == version))).one_or_none()
    if not row:
        raise intake._not_found()
    return row


def _batch(r, body, source, timeline, now):
    # Store time against this version, never the latest edit. A point at a cut belongs to the next shot.
    if delivery.current(r):
        raise delivery.conflict()
    notes = []
    duration = r.snapshot["duration_ms"]
    for note in body.comments:
        a, b = note.start_ms, note.end_ms
        if (a is not None and a >= duration) or (b is not None and (a is None or not a < b <= duration)):
            raise HTTPException(422, "请核对批注的起止时间")
        hits = [] if a is None else [s for s in timeline if s["start_ms"] < (b or a+1) and s["end_ms"] > a]
        notes.append({**note.model_dump(), "spans": hits})
    if r.feedback:
        if (r.feedback.get("confirmed_at") or r.feedback["request_id"] != body.request_id or r.feedback["comments"] != notes
                or r.feedback["source"] != source):
            raise HTTPException(409, "本轮已有意见，请核对回执")
    else:
        r.feedback = dict(request_id=body.request_id, comments=notes, source=source, submitted_at=now.isoformat())
    return dict(request_id=body.request_id, count=len(notes), submitted_at=r.feedback["submitted_at"])


async def manage(principal, oid, rid, record=None):
    async with connection.get_session_factory()() as db:
        ctx = intake.Intake(db, principal)
        await ctx.load(load_catalog=False)
        await ctx.order(oid)
        query = _rounds(ctx.ws, oid)
        if rid is None:
            return [_internal(r) for r in (await db.execute(query)).scalars()]
        r = (await db.execute(query.filter_by(id=rid).with_for_update())).scalar_one_or_none()
        if not r:
            raise intake._not_found()
        if record:
            row, _ = await _authorized(ctx, r)
            _batch(r, record, dict(kind="offline", actor_id=ctx.actor, evidence=record.evidence),
                   row[0].snapshot["source"]["timeline"], ctx.now)
        elif not r.revoked_at:
            r.revoked_at, r.revoked_by = ctx.now, ctx.actor
        await db.commit()
        return _internal(r)


def _review_until(order, row, reviewer, frozen, now):
    names, limit = _permissions(order, row)
    if (reviewer not in names or now >= limit or row[1].media_sha256 != frozen["media_sha256"]
            or row[1].timeline_digest != frozen["timeline_digest"]):
        raise intake._not_found()
    return limit


async def action(principal, oid, rid, body, code):
    async with connection.get_session_factory()() as db:
        ctx = await canvas._context(db, principal, body, writing=True)
        if not enabled(ctx.ws):
            raise intake._not_found()
        order = await ctx.order(oid)
        intake._revision(order.revision, body.expected_revision)
        query = _rounds(ctx.ws, oid).filter_by(id=rid).with_for_update()
        r = (await db.execute(query)).scalar_one_or_none()
        if not r:
            raise intake._not_found()
        await delivery.change(ctx, r, body, code)
        await db.commit()
        return _internal(r)


async def _authorized(ctx, r):
    ctx.now = datetime.now(timezone.utc)
    if not enabled(ctx.ws) or not _active(r, ctx.now):
        raise intake._not_found()
    order = await ctx.read_orders(r.order_id, recheck_sources=True)
    row = await _binding(ctx, r.version, r.order_id)
    _review_until(order, row, r.reviewer, r.snapshot, ctx.now)
    if "package" in r.snapshot:
        await delivery.verify(ctx, order, row, r)
    old = None
    if previous := r.snapshot.get("previous"):
        old = await _binding(ctx, previous["version"], r.order_id)
        _review_until(order, old, r.reviewer, previous, ctx.now)
    return row, old


def _confirm(r, confirmation, now):
    previous = r.snapshot.get("previous")
    if not previous or r.version != confirmation.version or previous["version"] != confirmation.previous_version:
        raise intake._not_found()
    if r.feedback:
        if not r.feedback.get("confirmed_at") or r.feedback["request_id"] != confirmation.request_id:
            raise HTTPException(409, "本轮已有意见，请核对回执")
    else:
        r.feedback = dict(request_id=confirmation.request_id, confirmed_at=now.isoformat(), comments=[],
                          submitted_at=now.isoformat(), source=dict(kind="link"))
    return dict(request_id=confirmation.request_id, version=r.version, confirmed_at=r.feedback["confirmed_at"])


async def access(rid, *, key=None, session="", batch=None, asset=None, confirmation=None, approval=None, download=None, check=False):
    """Check the scoped invite independently of any workbench principal or cookies."""
    async with connection.get_session_factory()() as db:
        # Match staff lock order (workspace, then round) when a new link replaces a live one.
        query = select(ReviewRound.workspace_id, ReviewRound.actor_id, ReviewRound.invite_hash).filter_by(id=rid)
        if key is None:
            query = query.join(ReviewSession).where(ReviewSession.digest == _digest(session),
                ReviewSession.created_at > datetime.now(timezone.utc) - SESSION)
        identity = (await db.execute(query)).one_or_none()
        if not identity or (key is not None and not secrets.compare_digest(identity.invite_hash, _digest(key))):
            raise intake._not_found()
        ctx = intake.Intake(db, Principal(identity.workspace_id, user_id=identity.actor_id))
        await ctx.load(load_catalog=False)
        locked = select(ReviewRound).filter_by(id=rid).with_for_update(read=not (batch or confirmation or approval or download))
        r = (await db.execute(locked)).scalar_one_or_none()
        if not r:
            raise intake._not_found()
        row, old = await _authorized(ctx, r)
        if check:
            return
        if approval:
            receipt = await delivery.approve(ctx, r, row, approval)
            await db.commit()
            return receipt
        if download:
            data = await asyncio.to_thread(delivery.export, r, row, download)
            try:
                await _authorized(ctx, r)
                event = dict(action="download", at=ctx.now.isoformat(), file=download.file)
                r.snapshot = {**r.snapshot, "events": [*r.snapshot.get("events", []), event]}
                await db.commit()
                return data
            except BaseException:
                data.close()
                raise
        if asset == "previous" and old:
            row, asset = old, "final"
        data = row[0].snapshot
        film = data["source"]
        if asset:
            name = film.get(asset)
            if not name or asset not in ("final", "cover"):
                raise intake._not_found()
            return ctx.ws, r.order_id, row[0].fingerprint, name, data["assets"][name]
        if confirmation or batch:
            receipt = (_confirm(r, confirmation, ctx.now) if confirmation else
                       _batch(r, batch, dict(kind="link"), film["timeline"], ctx.now))
            await db.commit()
            return receipt
        package = delivery.summary(r)
        if package:
            files = await asyncio.to_thread(delivery.verified_files, row, r.snapshot["package"])
            package["covers"] = delivery.images(files)
            await _authorized(ctx, r)
        if key is not None:
            session = secrets.token_urlsafe(32)
            db.add(ReviewSession(digest=_digest(session), round_id=rid, created_at=ctx.now))
            await db.commit()
        public = {k: r.snapshot[k] for k in ("shop", "product", "message", "duration_ms", "has_cover")}
        public.update(version=r.version, expires_at=_utc(r.expires_at), submitted=bool(r.feedback or delivery.current(r)), **package)
        if old:
            previous = r.snapshot["previous"]
            public["previous"] = {k: previous[k] for k in ("version", "duration_ms", "comments")}
            public["confirmed_at"] = r.feedback.get("confirmed_at") if r.feedback else None
        return public, session


async def statuses(ctx, data, oid):
    query = select(ReviewRound).filter_by(workspace_id=ctx.ws).order_by(ReviewRound.created_at.desc())
    if oid:
        query = query.filter_by(order_id=oid)
    latest = {}
    for r in (await ctx.db.execute(query)).scalars():
        latest.setdefault(r.order_id, r)
    for order in [data] if oid else data["orders"]:
        r = latest.get(order["id"])
        if not r:
            continue
        status = order["status"]
        if delivery.current(r) and r.snapshot.get("delivered_at"):
            status = "delivered"
        elif not order["missing"]:
            if delivery.current(r):
                status = "delivery"
            elif r.feedback and r.feedback.get("confirmed_at"):
                status = "final"
            elif r.feedback:
                status = "editing"
            elif _active(r, ctx.now):
                status = "feedback"
        if not oid:
            counts = data["counts"]
            counts[order["status"]] -= 1
            counts[status] = counts.get(status,0)+1
        order["status"] = status
