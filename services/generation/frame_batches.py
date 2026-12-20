"""Durable idempotency, numbering and review reuse for the web frame picker."""
from __future__ import annotations

import uuid

from sqlalchemy import func, select, update

from config.settings import get_settings
from db import connection
from db.models import FrameBatch, FrameEvaluation
from services.accounts.context import current_workspace
from services.generation import frame_review as fr


def _query(table, project_id):
    return select(table).where(table.workspace_id == current_workspace(), table.project_id == project_id)


async def find(project_id, **filters):
    async with connection.get_session_factory()() as db:
        return (await db.execute(_query(FrameBatch, project_id).filter_by(**filters))).scalar_one_or_none()


def public(batch):
    return dict(batch_id=batch.id, index=batch.clip_index, status=batch.status, requested=batch.requested,
                start_n=batch.start_n, input_hash=batch.input_hash, created_at=batch.created_at.isoformat(),
                **batch.details)


async def latest(project_id):
    latest_start = (_query(FrameBatch, project_id)
                    .with_only_columns(FrameBatch.clip_index, func.max(FrameBatch.start_n).label("first"))
                    .group_by(FrameBatch.clip_index).subquery())
    query = _query(FrameBatch, project_id).join(
        latest_start, (FrameBatch.clip_index == latest_start.c.clip_index) & (FrameBatch.start_n == latest_start.c.first)
    )
    async with connection.get_session_factory()() as db:
        return {b.clip_index: public(b) for b in (await db.execute(query)).scalars()}


async def results(batch):
    query = _query(FrameEvaluation, batch.project_id).filter_by(batch_id=batch.id).order_by(FrameEvaluation.n)
    async with connection.get_session_factory()() as db:
        return [dict(candidate_id=row.candidate_id, n=row.n, content_hash=row.content_hash,
                     input_hash=row.input_hash, evaluation=row.result)
                for row in (await db.execute(query)).scalars()]


async def create(batch_id, project_id, index, request_id, request_hash, review, n, note, unit, blind=False):
    clip = review["enriched_clips"][index]
    first = max((o["n"] for o in clip.get("frame_options", [])), default=0) + 1
    base = fr.fingerprint(project_id, index, review, clip)
    estimate = fr.unit_quote(clip, review)
    async with connection.get_session_factory()() as db:
        query = _query(FrameBatch, project_id).filter_by(clip_index=index).order_by(FrameBatch.start_n.desc())
        last = (await db.execute(query.limit(1))).scalar_one_or_none()
        if last:
            first = max(first, last.start_n + last.requested)
        batch = FrameBatch(
            id=batch_id, project_id=project_id, workspace_id=current_workspace(),
            request_id=request_id, request_hash=request_hash, clip_index=index, start_n=first,
            input_hash=fr.digest([base, note]), requested=n, status="generating",
            details=dict(blind=blind, base_hash=base, model=fr.image_model(), image_unit_cny=unit,
                         review_quote_cny=round(estimate * n, 2), estimated_cost_cny=round((unit + estimate) * n, 2)),
        )
        db.add(batch)
        await db.commit()
        return batch


async def transition(batch, status, **changes):
    details = {**batch.details, **changes}
    async with connection.get_session_factory()() as db:
        result = await db.execute(update(FrameBatch).where(
            FrameBatch.id == batch.id, FrameBatch.project_id == batch.project_id,
            FrameBatch.workspace_id == current_workspace(), FrameBatch.status == batch.status,
        ).values(status=status, details=details))
        if result.rowcount != 1:
            raise RuntimeError("首帧批次状态已变化")
        await db.commit()
    batch.details, batch.status = details, status


async def score(batch, record, prompt, products, character):
    cfg = get_settings()
    key = fr.digest([batch.input_hash, cfg.glm_vision_model, cfg.product_consistency_threshold,
                     bool(record.get("simulated"))])
    content_hash = fr.content(record["path"])
    query = _query(FrameEvaluation, batch.project_id).filter_by(
        input_hash=key, content_hash=content_hash, rule_version=fr.RULE,
    ).order_by(FrameEvaluation.created_at.desc())
    async with connection.get_session_factory()() as db:
        cached = (await db.execute(query.limit(1))).scalar_one_or_none()
    if content_hash and cached and cached.result["valid"]:
        result = dict(cached.result, calls=0, estimated_cny=0, actual_cny=0, elapsed_ms=0,
                      source="cache", reused_from=cached.candidate_id)
    else:
        result = await fr.evaluate(record, prompt, products, character)
    candidate_id = uuid.uuid4().hex
    async with connection.get_session_factory()() as db:
        db.add(FrameEvaluation(
            candidate_id=candidate_id, workspace_id=current_workspace(), project_id=batch.project_id,
            batch_id=batch.id, n=record["n"], input_hash=key, content_hash=content_hash,
            rule_version=fr.RULE, result=result,
        ))
        await db.commit()
    record.update(review_hash=key, image_model=batch.details["model"],
                  batch_id=batch.id, candidate_id=candidate_id, input_hash=batch.details["base_hash"],
                  content_hash=content_hash, evaluation=result, artifact=result["artifact"] is True,
                  score=None if result["total"] is None else round(result["total"] / 100, 4))
