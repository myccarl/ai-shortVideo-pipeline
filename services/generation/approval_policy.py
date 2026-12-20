"""Versioned, opt-in workspace approval. A queued job never inherits a later grant."""
import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from math import sqrt
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from config.settings import get_settings
from db import connection
from db.models import ApprovalAudit as Audit, ApprovalPolicy as Policy, SelectionEvent, Workspace
from integrations.llm_client import GLM4V_MODEL
from layers.L3_visual.providers import registry
from services.accounts.context import current, current_workspace
from services.generation import frame_review, take_review

Stage = Literal["frame", "video"]
# Like the generation queue, serialize free selections and control changes in this process.
# Never hold this lock during a provider call.
lock = asyncio.Lock()


class Conflict(ValueError):
    pass


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    min_score: float = Field(90, gt=0, le=100)
    min_margin: float = Field(10, gt=0, le=100)
    max_candidates: int = Field(4, ge=2, le=4)
    sample_percent: int = Field(10, ge=10, le=100)
    retry_enabled: bool = False
    extra_limit_cny: float = Field(0, ge=0, le=100000)


class Change(Settings):
    revision: int = Field(ge=0)
    mode: Literal["off", "observe", "auto"]
    calibrated: bool = False


def now():
    return datetime.now(timezone.utc)


def binding(stage):
    cfg = get_settings()
    frame = stage == "frame"
    return dict(rule=frame_review.RULE if frame else take_review.RULE,
                model=frame_review.image_model() if frame else registry.get_capabilities().model,
                reviewer=cfg.glm_vision_model or GLM4V_MODEL,
                product_threshold=cfg.product_consistency_threshold if frame else None)


def interval(n, total):
    """95% Wilson interval."""
    if not total:
        return None
    z = 1.959964
    p = n / total
    center = p + z*z/(2*total)
    width = z * sqrt((p*(1-p) + z*z/(4*total))/total)
    return [round((center + sign*width)/(1 + z*z/total), 4) for sign in (-1, 1)]


async def evidence(db, ws, stage, target):
    e = SelectionEvent
    # Deduplicate final decisions before date and exclusion filters.
    ranked = select(e.id, func.row_number().over(
        partition_by=(e.project_id, e.round_id), order_by=e.id.desc()
    ).label("pos")).where(e.workspace_id == ws, e.stage == stage, e.kind == "adopt").subquery()
    end = now()
    query = select(func.count(), func.count(e.recommended),
                   func.count().filter(e.recommended == e.chosen)).where(
        e.id.in_(select(ranked.c.id).where(ranked.c.pos == 1)),
        e.source == "manual", e.blind.is_(True), e.exclusion == "", e.chosen.is_not(None),
        e.created_at >= end - timedelta(days=30), e.created_at <= end,
        e.rule_version == target["rule"], e.model == target["model"],
        e.snapshot["eligible"][1].as_integer().is_not(None),
        e.snapshot["review_binding"].as_string() == frame_review.digest(target),
        e.snapshot["simulated"].as_boolean().is_(False))
    n, covered, hits = (await db.execute(query)).one()
    return dict(samples=n, covered=covered, hits=hits, coverage=covered/n if n else None,
                agreement=hits/covered if covered else None, coverage_ci=interval(covered, n),
                agreement_ci=interval(hits, covered),
                ready=n >= 100 and covered*100 >= n*90 and hits*100 >= covered*85)


def log(db, p, kind, details, *, project=None, index=None, key=None, sampled=False):
    row = Audit(workspace_id=p.workspace_id, stage=p.stage, revision=p.revision, project_id=project,
                clip_index=index, kind=kind, sampled=sampled, actor=current().user_id or "local-admin",
                details=details, event_key=key or uuid.uuid4().hex, created_at=now())
    db.add(row)
    return row


def describe(p):
    return dict(mode=p.mode, revision=p.revision, stage=p.stage, workspace_id=p.workspace_id,
                settings=p.settings, binding=p.binding, reason=p.reason, actor=p.actor,
                updated_at=p.updated_at.isoformat() if p.updated_at else None)


def pause(db, p, reason, **details):
    p.revision += 1
    p.mode, p.reason = "paused", reason
    p.updated_at, p.actor = now(), "system"
    log(db, p, "pause", {**describe(p), **details})


async def policy(db, ws, stage, *, edit=False):
    query = select(Policy).filter_by(workspace_id=ws, stage=stage)
    return (await db.execute(query.with_for_update() if edit else query)).scalar_one_or_none()


def available(stage):
    cfg = get_settings()
    return cfg.selection_tracking_enabled and (cfg.frame_review_enabled if stage == "frame"
                                                else cfg.take_budget_enabled)


async def change(ws, stage, body):
    async with lock, connection.get_session_factory()() as db:
        workspace = (await db.execute(select(Workspace).filter_by(id=ws).with_for_update())).scalar_one()
        p = await policy(db, ws, stage, edit=True)
        if (p.revision if p else 0) != body.revision:
            raise Conflict("策略已更新，请刷新")
        target = binding(stage)
        stats = await evidence(db, ws, stage, target)
        if body.mode != "off" and workspace.disabled:
            raise Conflict("工作区已停用")
        if body.mode == "auto":
            if not p or p.mode not in ("observe", "auto") or p.binding != target:
                raise Conflict("请先使用当前模型和规则进入观察模式")
            if not stats["ready"] or not body.calibrated:
                raise Conflict("盲选样本未达标或未确认阈值校准")
            if body.retry_enabled and body.extra_limit_cny <= 0:
                raise Conflict("启用低分补拍前请设置额外费用上限")
            if not available(stage):
                raise Conflict("评审或选择记录已关闭")
        if not p:
            p = Policy(workspace_id=ws, stage=stage)
            db.add(p)
        p.revision = body.revision + 1
        p.mode, p.reason, p.binding = body.mode, "", target
        p.settings = body.model_dump(exclude={"mode", "revision", "calibrated"})
        p.actor, p.updated_at = current().user_id or "local-admin", now()
        log(db, p, "policy", dict(**describe(p), evidence=stats, calibrated=body.calibrated))
        await db.commit()
        return describe(p)


async def revalidate(db, p):
    if p.mode not in ("auto", "observe"):
        return None
    target = binding(p.stage)
    stats = await evidence(db, p.workspace_id, p.stage, target)
    workspace = await db.get(Workspace, p.workspace_id)
    if not workspace or workspace.disabled or not available(p.stage):
        pause(db, p, "工作区、评审或选择记录已停用")
    elif p.binding != target:
        pause(db, p, "模型或评审规则已变更")
    elif p.mode == "auto" and not stats["ready"]:
        pause(db, p, "近 30 天盲选样本或指标不足", evidence=stats)
    return stats


def scope(ws, stage):
    return select(Audit).filter_by(workspace_id=ws, stage=stage)


async def report(ws, stage, page=1, size=20, samples_only=False):
    async with lock, connection.get_session_factory()() as db:
        p = await policy(db, ws, stage, edit=True)
        target = binding(stage)
        if p:
            stats = await revalidate(db, p)
            await db.commit()
        else:
            p = Policy(workspace_id=ws, stage=stage, revision=0, mode="off", settings=Settings().model_dump(),
                       binding=target, actor="", reason="")
            stats = None
        stats = stats or await evidence(db, ws, stage, target)
        query = scope(ws, stage)
        totals = (await db.execute(select(Audit.kind, func.count(), func.count().filter(Audit.sampled))
                                   .where(Audit.workspace_id == ws, Audit.stage == stage)
                                   .group_by(Audit.kind))).all()
        counts = {kind: n for kind, n, _ in totals}
        sampled = sum(s for _, _, s in totals)
        reviewed = (await db.execute(select(func.count()).select_from(Audit).where(
            Audit.workspace_id == ws, Audit.stage == stage, Audit.kind.in_(("accepted", "rejected", "mismatch")),
            Audit.details["sampled"].as_boolean().is_(True)))).scalar_one()
        would_pass = (await db.execute(select(func.count()).select_from(Audit).where(
            Audit.workspace_id == ws, Audit.stage == stage, Audit.kind == "observe",
            Audit.details["would_pass"].as_boolean().is_(True),
            Audit.details["simulated"].as_boolean().is_(False)))).scalar_one()
        if samples_only:
            query = query.where(Audit.sampled)
        rows = (await db.execute(query.order_by(Audit.id.desc()).offset((page-1)*size).limit(size+1))).scalars().all()
        keys = ["inspect:" + str(r.id) for r in rows if r.kind == "pass"]
        reviews = {r.event_key: r.details for r in (await db.execute(
            scope(ws, stage).where(Audit.event_key.in_(keys)))).scalars()}
        items = [dict(id=r.id, kind=r.kind, project_id=r.project_id, index=r.clip_index, actor=r.actor,
                      created_at=r.created_at, revision=r.revision, sampled=r.sampled, details=r.details,
                      inspection=reviews.get("inspect:" + str(r.id))) for r in rows[:size]]
        return dict(policy=describe(p), target=target, evidence=stats, counts=counts, sampled=sampled,
                    items=items, reviewed=reviewed, would_pass=would_pass, more=len(rows)>size, page=page)


async def inspect(ws, stage, ident, result, note):
    async with lock, connection.get_session_factory()() as db:
        p = await policy(db, ws, stage, edit=True)
        row = (await db.execute(scope(ws, stage).filter_by(id=ident, kind="pass"))).scalar_one_or_none()
        if not row or not p:
            raise LookupError
        key = "inspect:" + str(row.id)
        if (await db.execute(scope(ws, stage).filter_by(event_key=key))).scalar_one_or_none():
            raise Conflict("此记录已复核")
        details = dict(target=ident, result=result, note=note, sampled=row.sampled)
        log(db, p, result, details, project=row.project_id, index=row.clip_index, key=key)
        if result != "accepted":
            log(db, p, "veto", dict(target=ident, reason="复核未通过，请人工改选"),
                project=row.project_id, index=row.clip_index)
        if result == "mismatch" and p.mode in ("auto", "observe"):
            pause(db, p, "严重商品错配", case=ident)
        await db.commit()
        return describe(p)


async def capture(stage):
    async with connection.get_session_factory()() as db:
        p = await policy(db, current_workspace(), stage)
        return p.revision if p and p.mode in ("observe", "auto") else None


async def latest_control(db, ws, stage, project, index):
    return (await db.execute(scope(ws, stage).filter_by(project_id=project, clip_index=index)
            .where(Audit.kind.in_(("veto", "allow", "override", "pass")))
            .order_by(Audit.id.desc()).limit(1))).scalar_one_or_none()


async def control(project, index, stage, kind, chosen=None):
    ws = current_workspace()
    async with lock, connection.get_session_factory()() as db:
        p = await policy(db, ws, stage, edit=True)
        if not p or p.mode == "off" and kind != "override":
            return
        prev = await latest_control(db, ws, stage, project, index)
        if kind == "override" and (not prev or prev.kind != "pass"):
            return
        log(db, p, kind, dict(chosen=chosen, previous=prev.id if prev else None),
            project=project, index=index)
        await db.commit()


async def projections(project):
    ws = current_workspace()
    async with connection.get_session_factory()() as db:
        policies = (await db.execute(select(Policy).filter_by(workspace_id=ws))).scalars().all()
        if not policies:
            return {}
        latest = select(Audit.id, func.row_number().over(
            partition_by=(Audit.stage, Audit.clip_index), order_by=Audit.id.desc()).label("pos")
        ).where(Audit.project_id == project, Audit.workspace_id == ws,
                Audit.kind.in_(("pass", "override", "veto", "allow"))).subquery()
        rows = (await db.execute(select(Audit).where(Audit.id.in_(
            select(latest.c.id).where(latest.c.pos == 1))))).scalars().all()
        return {p.stage: dict(mode=p.mode, revision=p.revision,
                              extra=p.settings["extra_limit_cny"] if p.mode == "auto"
                              and p.settings["retry_enabled"] else 0,
                              controls={r.clip_index: dict(veto=r.kind in ("veto", "override"),
                                                           chosen=r.details.get("chosen") if r.kind == "pass" else None)
                                        for r in rows if r.stage == p.stage}) for p in policies}


def for_shot(data, index):
    return {stage: dict(mode=p["mode"], extra=p["extra"], revision=p["revision"],
                        **p["controls"].get(index, {})) for stage, p in data.items()}
