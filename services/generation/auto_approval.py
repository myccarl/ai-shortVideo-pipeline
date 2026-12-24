"""Post-settlement selection only. No continuation, composition or publishing."""
from __future__ import annotations

import logging
import secrets
import uuid
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, select

from config.settings import get_settings
from db import connection
from db.models import UsageCharge
from services.accounts import usage
from services.accounts.context import current, current_workspace
from services.generation import approval_policy as rules, cost, frame_batches, frame_review as fr
from services.generation import graph, selections, subjects, take_budget as tb
from services.generation.web_notifier import register_project_asset

logger = logging.getLogger(__name__)


def valid(score):
    return type(score) in (int, float) and 0 <= score <= 100


def score(rows, stage, settings, products, character):
    """Fail closed on incomplete comparisons, including insufficient evidence of a lead."""
    if not 2 <= len(rows) <= settings["max_candidates"]:
        return "候选数不符合策略", {}
    if len({selections._group(o, stage) for o in rows}) != 1:
        return "候选输入不一致", {}
    if stage == "frame" and not products:
        return "仅试点商品首帧", {}
    points = []
    for item in rows:
        e = item.get("evaluation") or {}
        if e.get("status") != "eligible" or e.get("artifact") is not False or not valid(e.get("total")):
            return "评审不完整或存在拦截项", {}
        if stage == "frame":
            pairs = e.get("products") or []
            threshold = get_settings().product_consistency_threshold * 10
            if (not e.get("valid") or not all(valid(e.get(k)) for k in ("match", "quality", "product"))
                    or {r["id"]: r["version"] for r in pairs} != subjects.versions(products)
                    or any(not valid(r.get("score")) or r["score"] < threshold for r in pairs)
                    or character and (not valid(e.get("character")) or e["character"] < 50)):
                return "商品、人物或画面分项未通过", {}
        elif (not all(valid(e.get(k)) for k in ("start", "middle", "end"))
              or item.get("first_frame_source") == "chain" and
              (not valid(e.get("continuity")) or e["continuity"] < 60)):
            return "视频分项或接拍核对未通过", {}
        points.append((e["total"], item["n"]))
    points.sort(reverse=True)
    best, n = points[0]
    margin = round(best - points[1][0], 6)
    data = dict(chosen=n, score=best, margin=margin, scores=points)
    if margin < settings["min_margin"]:
        return "领先幅度不足", data
    return ("低分" if best < settings["min_score"] else ""), data


async def review_for(orch, proj, stage):
    if stage == "frame":
        return await orch._frame_review(proj.conversation_id)
    return await orch._editable_review(proj.conversation_id)


def candidates(review, batch, stage):
    clip = review["enriched_clips"][batch.clip_index]
    frame = stage == "frame"
    items = clip.get("frame_options" if frame else "versions", [])
    return [o for o in items if o.get("batch_id" if frame else "batch") == batch.id]


def unchanged(review, batch, stage, items):
    i = batch.clip_index
    clip = review["enriched_clips"][i]
    if fr.outdated(review, clip, subjects.latest_versions(subjects.selected(review, clip))):
        return False
    if stage == "frame":
        base = fr.fingerprint(batch.project_id, i, review, clip)
        return base == batch.details["base_hash"] and all(not fr.stale(o, base, False) for o in items)
    for o in items:
        if (o.get("script") != graph.script_version(clip) or not Path(o["path"]).is_file()
                or o.get("content_hash") != fr.content(o["path"])
                or o.get("subject_versions") != subjects.versions(subjects.selected(review, clip))):
            return False
        if o.get("first_frame_source") == "chain" and (
                not i or o.get("chained_from") != review["enriched_clips"][i-1].get("current_version")):
            return False
    return True


async def sampled(db, p):
    # Random draws with a floor for small cohorts. Unique decision keys prevent rerolls.
    passed, checked = (await db.execute(select(func.count(), func.count().filter(rules.Audit.sampled))
        .where(rules.Audit.workspace_id == p.workspace_id, rules.Audit.stage == p.stage,
               rules.Audit.revision == p.revision, rules.Audit.kind == "pass"))).one()
    rate = p.settings["sample_percent"]
    return secrets.randbelow(100) < rate or checked*100 < (passed+1)*rate


async def audited_pick(orch, proj, batch, stage, details, winner, products):
    i = batch.clip_index
    asset = await register_project_asset(proj.id, winner["path"], title=Path(winner["path"]).name,
                                         kind="image" if stage == "frame" else "video")
    if not asset:
        raise ValueError("无法登记抽检素材")
    details.update(asset_id=asset.id, content_hash=winner["content_hash"],
                   candidate_id=winner["candidate_id"])
    details["refs"] = []
    for product in products:
        path = product["image_paths"][0]
        reference = await register_project_asset(proj.id, path, kind="image")
        if not reference:
            raise ValueError("无法登记抽检商品")
        details["refs"].append(dict(asset_id=reference.id, content_hash=fr.content(path),
                                    title=product["title"], version=product["version"]))
    request = fr.digest(["approval", stage, batch.id])
    if stage == "frame":
        await orch.pick_frame(proj.conversation_id, i, winner["n"], project_id=proj.id,
                              request=request, source="policy")
    else:
        await orch.select_clip_version(proj.conversation_id, i, winner["n"], request=request, source="policy")


async def decide(orch, proj, batch, stage, revision, allowance, parent=None):
    ws, index = current_workspace(), batch.clip_index
    if not revision or ws != batch.workspace_id or proj.id != batch.project_id or proj.workspace_id != ws:
        return False
    frame = stage == "frame"
    key = "decision:" + batch.id
    async with rules.lock, connection.get_session_factory()() as db:
        p = await rules.policy(db, ws, stage, edit=True)
        if not p or (await db.execute(rules.scope(ws, stage).filter_by(event_key=key))).scalar_one_or_none():
            return False
        stats = await rules.revalidate(db, p)
        details = dict(batch=batch.id, parent=parent, revision_at_submit=revision,
                       evidence=stats, binding=p.binding, settings=p.settings)
        state = await rules.latest_control(db, ws, stage, proj.id, index)
        mode = p.mode
        reason = ""
        if revision != p.revision or mode not in ("auto", "observe"):
            reason = p.reason or "排队期间策略已变更"
        elif state and state.kind in ("veto", "override"):
            reason = "人工已拦截"
        _, review = await review_for(orch, proj, stage)
        clip = review["enriched_clips"][index]
        rows = candidates(review, batch, stage)
        blind = bool(clip.get("frame_blind")) if frame else bool(batch.quote.get("blind"))
        fake = any(selections._simulated(o) for o in rows)
        expected = batch.requested if frame else batch.quote["candidates"]
        details.update(simulated=fake, blind=blind, count=len(rows), input_hash=(
            batch.input_hash if frame else batch.quote["input_hash"]))
        kind = "frame_options" if frame else ("clip_regen" if batch.quote["action"] == "regenerate" else "clip_reshoot")
        charge = (await db.execute(select(UsageCharge).filter_by(
            workspace_id=ws, kind=kind, ref_id=batch.id))).scalar_one_or_none()
        estimate = batch.details["estimated_cost_cny"] if frame else batch.quote["total_cny"]
        amount = float(charge.amount_cny) if charge else None
        details.update(quoted_cny=estimate, settled_cny=amount)
        anomalous = (
            not charge or charge.status not in ("settled", "released") or amount > estimate
            or batch.status == "done" and (not amount or charge.status != "settled")
            or not frame and batch.outcome.get("billing_status") == "unverified"
        )
        if mode in ("auto", "observe") and p.revision == revision and anomalous:
            reason = "计费异常"
            rules.pause(db, p, reason, batch=batch.id)
        if not reason and (batch.status != "done" or len(rows) != expected):
            reason = "批次不完整"
        if not reason and not unchanged(review, batch, stage, rows):
            reason = "输入已变化"
        if not reason and not fake and any((o.get("evaluation") or {}).get("status") == "manual" for o in rows):
            reason = "评审不完整"
        if not reason and not fake and any(
                (o.get("evaluation") or {}).get("rule_version") != p.binding["rule"] or
                (o.get("evaluation") or {}).get("model") != p.binding["reviewer"] or
                (o.get("evaluation") or {}).get("product_threshold") != p.binding["product_threshold"] or
                (o.get("image_model") if frame else o["inputs"].get("model")) != p.binding["model"] for o in rows):
            reason = "实际模型或评审规则已变更"
            rules.pause(db, p, reason, batch=batch.id)
        if not reason and mode == "auto" and (
                frame and clip.get("frame_pick") or not frame and clip.get("video_decision")):
            reason = "保留已有人工决定"
        if not reason:
            reason, info = score(rows, stage, p.settings, subjects.products(subjects.selected(review, clip)),
                                 review.get("character_ref_path"))
            details.update(info)
        if mode == "auto" and (fake or blind):
            if not reason or reason == "低分":
                reason = "模拟或盲选只允许人工决定"
        budget = get_settings().project_budget_cny
        funds = await usage.summary()
        if (budget and float(review.get("spent_cny", 0)) > budget) or (
                funds["budget_cny"] is not None and funds["spent_cny"] > funds["budget_cny"]):
            reason = "预算不足"
        retry = (reason == "低分" and mode == "auto" and not parent and p.settings["retry_enabled"]
                 and estimate > 0 and min(allowance, p.settings["extra_limit_cny"]) >= estimate)
        details.update(reason=reason, would_pass=not reason, extra_max_cny=allowance,
                       candidates=[dict(n=r["n"], id=r.get("candidate_id"),
                                        status=(r.get("evaluation") or {}).get("status")) for r in rows])
        action = "observe" if mode == "observe" and p.revision == revision else "retry" if retry else "manual"
        if mode == "auto" and not reason:
            # Persist intent before touching the state store. No lost receipt can trigger another purchase.
            rules.log(db, p, "intent", details.copy(), project=proj.id, index=index, key="intent:"+batch.id)
            await db.commit()
            winner = next(o for o in rows if o["n"] == details["chosen"])
            try:
                await audited_pick(orch, proj, batch, stage, details, winner,
                                   subjects.products(subjects.selected(review, clip)))
                action = "pass"
            except Exception:
                logger.exception("Approval failed for batch %s", batch.id)
                details.update(reason="选用失败，请人工核对", would_pass=False)
        audit_sample = action == "pass" and await sampled(db, p)
        rules.log(db, p, action, details, project=proj.id, index=index, key=key, sampled=audit_sample)
        await db.commit()
        return retry


async def still_allowed(project_id, stage, revision, index):
    async with rules.lock, connection.get_session_factory()() as db:
        p = await rules.policy(db, current_workspace(), stage, edit=True)
        if not p:
            return False
        await rules.revalidate(db, p)
        state = await rules.latest_control(db, p.workspace_id, stage, project_id, index)
        await db.commit()
        return p.mode == "auto" and p.revision == revision and (
            not state or state.kind not in ("veto", "override"))


async def repeat_frames(orch, proj, first, revision, note):
    index, n = first.clip_index, first.requested
    _, review = await review_for(orch, proj, "frame")
    if not unchanged(review, first, "frame", candidates(review, first, "frame")):
        raise rules.Conflict("输入已变化")
    clip = review["enriched_clips"][index]
    unit = orch.frame_options_cost(1)
    total = round((unit + fr.unit_quote(clip, review))*n, 2)
    if (total <= 0 or total != first.details["estimated_cost_cny"] or unit != first.details["image_unit_cny"]
            or not unit or not fr.unit_quote(clip, review)):
        raise rules.Conflict("报价已变化")
    reserved = 0
    if review.get("project_hold"):
        reserved = tb.pending_cost(review, review.get("video_provider"), False)
    cost.check_budget(total, spent=review.get("spent_cny", 0) + reserved)
    ident = uuid.uuid4().hex
    # Unlike a legacy manual request, never continue without a durable hold.
    async with usage.reservation_lock, connection.get_session_factory()() as db:
        await usage.place_hold(db, first.workspace_id, "frame_options", ident, Decimal(str(total)),
                               proj.title or proj.theme, current())
        await db.commit()
    child = None
    try:
        child = await frame_batches.create(ident, proj.id, index, "retry:"+first.id, first.request_hash,
                                           review, n, note, unit)
        await frame_batches.transition(child, "generating", parent=first.id)
        if not await still_allowed(proj.id, "frame", revision, index):
            raise rules.Conflict("策略已停止")
        await orch.generate_frame_options(proj.conversation_id, index, n, note, batch=child)
        return child
    finally:
        if child and child.status in ("generating", "scoring"):
            await frame_batches.transition(child, "failed")
        data = child.details if child else {}
        charged = data.get("image_estimate_cny", 0) + data.get("review_estimate_cny", 0)
        if charged:
            await usage.settle("frame_options", ident, round(charged, 2))
        else:
            await usage.release("frame_options", ident)


async def repeat_video(orch, proj, first, revision, note):
    index, old = first.clip_index, first.quote
    key, review = await review_for(orch, proj, "video")
    if not unchanged(review, first, "video", candidates(review, first, "video")):
        raise rules.Conflict("输入已变化")
    plan = await tb.quote(proj.id, review, index, old["action"], note, old["candidates"], 0, old["rechain"],
                          quality=old.get("quality"))
    if any(plan[k] != old[k] for k in ("model", "provider", "rates", "duration_sec", "source",
                                       "picked", "chained_from", "image_model")):
        raise rules.Conflict("报价已变化")
    plan.update(parent=first.id, approval_revision=revision)
    batch = await tb.reserve(proj, plan, "retry:"+first.id, plan["quote_id"], old["total_cny"])
    status = "failed"
    try:
        await tb.checkpoint(batch, status="running")
        if not await still_allowed(proj.id, "video", revision, index):
            raise rules.Conflict("策略已停止")
        status = await tb.shoot(orch, proj.conversation_id, batch, review, key, note, [])
    finally:
        await tb.finish(batch, status)
    return batch


async def process(orch, proj, batch, stage, revision, allowance, note):
    """One optional sibling batch within the same queue ticket, with no recursive scheduling."""
    if not revision:
        return
    try:
        if not await decide(orch, proj, batch, stage, revision, allowance):
            return
        if not await still_allowed(proj.id, stage, revision, batch.clip_index):
            raise rules.Conflict("策略已停止")
        repeat = repeat_frames if stage == "frame" else repeat_video
        child = await repeat(orch, proj, batch, revision, note)
        await decide(orch, proj, child, stage, revision, 0, parent=batch.id)
    except Exception as exc:
        logger.warning("Review handed back to user for %s (%s)", batch.id, type(exc).__name__, exc_info=True)
        try:
            async with connection.get_session_factory()() as db:
                p = await rules.policy(db, current_workspace(), stage)
                if p:
                    reason = "预算不足" if isinstance(exc, (cost.BudgetExceeded, usage.QuotaExceeded)) else (
                        str(exc) if isinstance(exc, rules.Conflict) else "执行异常，请人工核对")
                    rules.log(db, p, "manual", dict(batch=batch.id, reason=reason),
                              project=proj.id, index=batch.clip_index)
                    await db.commit()
        except Exception:
            logger.exception("Unable to record manual fallback")
