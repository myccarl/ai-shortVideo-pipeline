"""Confirmed, scoped purchases of independent canvas video takes."""
from __future__ import annotations

import math
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import httpx
from sqlalchemy import func, select, update

from config.settings import get_settings
from db import connection
from db.models import ConversationState, ExperimentBatch, SceneOrder, TakeBatch, UsageCharge, WebProject, Workspace
from layers.L3_visual.providers import registry
from services.accounts import usage
from services.accounts.context import current, current_workspace
from services.generation import cost, frame_review, graph_store, roles, subjects
from services.generation.project_scope import is_commercial

ACTIVE = ("queued", "running")
CHARGE_KINDS = ("clip_regen", "clip_reshoot")


class Changed(ValueError):
    pass


def enabled():
    return get_settings().take_budget_enabled


def price(amount):
    if not math.isfinite(amount) or amount < 0:
        raise Changed("无法核实单价，未启动生成")
    return float(Decimal(str(amount)).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP"))


def _scope(project):
    return select(TakeBatch).where(TakeBatch.workspace_id == current_workspace(), TakeBatch.project_id == project)


async def find(project, **filters):
    async with connection.get_session_factory()() as db:
        return (await db.execute(_scope(project).filter_by(**filters))).scalar_one_or_none()


def shown(receipt):
    """Which administrator confirmed a step is not for the workspace's own members."""
    done = receipt.get("confirmed")
    if not done:
        return receipt
    return {**receipt, "confirmed": {k: v for k, v in done.items() if k != "by"}}


def public(batch):
    return dict(batch_id=batch.id, request_id=batch.request_id, index=batch.clip_index, status=batch.status,
                quote=batch.quote, receipts=list(map(shown, batch.receipts)), **batch.outcome)


async def owned(workspace, batch_id):
    """For an administrator, whose own workspace is another one."""
    async with connection.get_session_factory()() as db:
        return (await db.execute(select(TakeBatch).filter_by(
            workspace_id=workspace, id=batch_id))).scalar_one_or_none()


async def latest(project):
    ranked = _scope(project).with_only_columns(TakeBatch.id, func.row_number().over(
        partition_by=TakeBatch.clip_index, order_by=TakeBatch.created_at.desc()).label("position")).subquery()
    query = _scope(project).where(TakeBatch.id.in_(select(ranked.c.id).where(ranked.c.position == 1)))
    async with connection.get_session_factory()() as db:
        return {row.clip_index: public(row) for row in (await db.execute(query)).scalars()}


def pending_cost(review, provider, completed):
    """Reserve the unshot part of the original plan, without charging its completed clips twice."""
    if completed:
        return 0.0
    remaining = review["enriched_clips"][int(review.get("current_index", 0)) + 1:]
    return cost.estimate_plan_cost(remaining, provider).total


async def scene_totals(db, project, exclude=None):
    spent = reserved = Decimal(0)
    query = select(SceneOrder).filter_by(workspace_id=current_workspace(), project_id=project)
    for row in (await db.execute(query)).scalars():
        if row.id == exclude:
            continue
        # Child audit orders created under an ExperimentBatch share the parent batch's UsageCharge hold.
        if (row.quote or {}).get("parent_hold"):
            continue
        if row.status in ("queued", "running", "pending"):
            reserved += Decimal(str(row.quote["total_cny"]))
        else:
            outcome = row.outcome or {}
            raw_settled = outcome.get("settled_cny")
            raw_unverified = outcome.get("unverified_cny")
            if raw_settled is None:
                # Missing settlement receipt stays conservatively reserved at quote limit (or explicit unverified).
                fallback_amt = Decimal(str(raw_unverified)) if raw_unverified is not None else Decimal(str((row.quote or {}).get("total_cny") or 0))
                if raw_unverified in (None, 0, 0.0):
                    fallback_amt = Decimal(str((row.quote or {}).get("total_cny") or 0))
                reserved += fallback_amt
            else:
                spent += Decimal(str(raw_settled))
                reserved += Decimal(str(raw_unverified or 0))
    return spent, reserved


async def experiment_batch_totals(db, project, exclude_batch=None):
    """Single source of truth for Stage 6b ExperimentBatch project spending & holds.

    Child audit SceneOrders carry parent_hold=True and are skipped by scene_totals().
    """
    spent = reserved = Decimal(0)
    query = select(ExperimentBatch).filter_by(workspace_id=current_workspace(), project_id=project)
    for eb in (await db.execute(query)).scalars():
        if eb.id == exclude_batch:
            continue
        # A historical disputed purchase can coexist with another paid attempt.
        # Only the portion outside the action limit is additional exposure.
        reserved += Decimal(str((eb.outcome or {}).get("additional_risk_cny") or 0))
        if eb.status in ("queued", "running"):
            reserved += Decimal(str(eb.total_limit_cny or 0))
        else:
            spent += Decimal(str(eb.settled_cny or 0))
            reserved += Decimal(str(eb.unverified_cny or 0))
    return spent, reserved


def quality_of(clip, provider, draft=None):
    """``draft``: what the person chose for this batch; None keeps the shot's own setting."""
    own = str(clip.get("quality") or "standard")
    if draft is None:
        return own
    if draft:
        if not registry.get_capabilities(provider).drafts:
            raise Changed("当前视频模型不支持先拍样片")
        return "draft"
    return str(clip.get("full_quality") or "standard") if own == "draft" else own


async def quote(project, review, index, action, note, count, retries, rechain=False, exclude=None, *, quality=None):
    cfg = get_settings()
    clips = review["enriched_clips"]
    clip = clips[index]
    provider = review.get("video_provider") or registry.default_provider_name()
    caps = registry.get_capabilities(provider)
    duration = registry.clamp_duration(provider, clip["duration_sec"])
    quality = quality or str(clip.get("quality") or "standard")
    unit = price(registry.estimate_cost(provider, duration, quality))
    image = price(cfg.image_cost_cny)
    check = price(cfg.frame_review_call_cost_cny)
    critic = price(cfg.vl_critic_cost_cny)
    products = subjects.selected(review, clip)
    latest_versions = subjects.latest_versions(products)
    if len(latest_versions) != len(products):
        raise Changed("商品参考不可用，请先同步项目商品")
    pick = int(clip.get("frame_pick") or 0)
    if latest_versions != subjects.versions(products):
        pick = 0  # subjects.refresh clears the old pick before shooting
    person = await roles.latest(review)
    if roles.changed(review, person):
        pick = 0  # so does roles.refresh
    if rechain:
        pick = 0  # it starts from the previous shot, not from a picked image
    if pick:
        frame_review.validate_pick(project, index, review, clip, pick)
    chain = bool(index and (rechain or clip.get("first_frame_source") == "chain") and not pick)
    source = "picked" if pick else "chain" if chain else "fresh"
    previous = clips[index-1] if chain else {}
    previous_n = int(previous.get("current_version") or 0)
    if chain and not previous_n:
        raise Changed("上一镜尚无可用版本")
    if not unit or (not image and (source == "fresh" or retries)) or not critic or (not check and (source == "fresh" or retries)):
        raise Changed("缺少单价，不能确认本次费用")
    fresh = int(source == "fresh")
    images = price(image * count * fresh)
    videos = price(unit * count)
    reviews = price((critic + check * fresh) * count)
    retry_cost = price((image + check + unit + critic) * retries * count)
    total = price(images + videos + reviews + retry_cost)
    spent = price(float(review.get("spent_cny") or 0))
    completed = bool(review.get("final_version") or review.get("composed_from"))
    reserved = pending_cost(review, provider, completed)
    # Reconcile returns persisted just before an interruption, prior to saving the conversation.
    async with connection.get_session_factory()() as db:
        scene_spent, scene_reserved = await scene_totals(db, project)
        batch_spent, batch_reserved = await experiment_batch_totals(db, project)
        spent += float(scene_spent + batch_spent)
        reserved += float(scene_reserved + batch_reserved)
        rows = (await db.execute(_scope(project))).scalars()
        accounted = review.get("accounted_takes", {})
        for row in rows:
            if row.id == exclude:
                continue
            if row.status in ACTIVE:
                reserved += row.quote["total_cny"]
            else:
                spent += max(0, row.outcome.get("settled_cny", 0) - accounted.get(row.id, 0))
    plan = cost.estimate_plan_cost(clips, provider)
    budget = cfg.project_budget_cny
    funds = await usage.summary()
    fingerprint = frame_review.digest([
        frame_review.fingerprint(project, index, review, clip), latest_versions, note,
        clip.get("kling_prompt"), clip.get("current_version"), len(clip.get("versions", [])),
        previous_n, previous.get("clip_id"), rechain, quality, cfg.glm_vision_model,
        review.get("current_index"), review.get("final_version"), clip.get("duration_sec"),
        person["version"] if person else None,
    ])
    data = dict(
        action=action, rechain=rechain, index=index, candidates=count, retries_per_take=retries, max_video_calls=count*(1+retries),
        provider=provider, model=caps.model, quality=quality, duration_sec=duration, image_model=frame_review.image_model(),
        input_hash=fingerprint, source=source, picked=pick, chained_from=previous_n or None,
        image_cny=images, video_cny=videos, review_cny=reviews, retry_cny=retry_cost, compose_cny=0,
        later_compose_cny=price(plan.postprod + sum(c.tts for c in plan.clips)),
        spent_cny=price(spent), reserved_cny=price(reserved), total_cny=total,
        rates=dict(image=image, video=unit, image_check=check, review=critic),
        project_remaining_cny=price(max(0, budget-spent-reserved)) if budget > 0 else None,
    )
    data["quote_id"] = frame_review.digest(data)
    data["workspace_remaining_cny"] = funds["remaining_cny"]
    data["affordable"] = all(x is None or total <= x for x in (
        data["project_remaining_cny"], data["workspace_remaining_cny"]))
    return data


async def reserve(proj, plan, request_id, request_hash, maximum):
    amount = plan["total_cny"]
    if maximum < amount or not plan["affordable"]:
        raise usage.QuotaExceeded("本次上限、项目预算或工作区余额不足，请减少版本或重试次数")
    ws = current_workspace()
    kind = "clip_regen" if plan["action"] == "regenerate" else "clip_reshoot"
    batch = TakeBatch(id=uuid.uuid4().hex, workspace_id=ws, project_id=proj.id,
                      clip_index=plan["index"], request_id=request_id, request_hash=request_hash,
                      status="queued", quote={**plan, "confirmed_cny": maximum, "restore": proj.status},
                      receipts=[], outcome={}, created_at=datetime.now(timezone.utc))
    async with usage.reservation_lock, connection.get_session_factory()() as db:
        # Global lock order (P1-02): Workspace -> WebProject -> TakeBatch/SceneOrder/ExperimentBatch.
        await db.execute(select(Workspace).where(Workspace.id == ws).with_for_update())
        owner = (await db.execute(select(WebProject).filter_by(id=proj.id, workspace_id=ws)
                                  .with_for_update())).scalar_one()
        if is_commercial(owner):
            raise Changed("商业稿不能通过普通工作台购买镜头")
        expected_status = "generating" if plan.get("parent") else proj.status
        if owner.status != expected_status or (await db.execute(_scope(proj.id).where(
                TakeBatch.status.in_(ACTIVE)))).scalars().first():
            raise Changed("已有未结算批次，请刷新")
        budget_limit = Decimal(str(get_settings().project_budget_cny or 0))
        if budget_limit > 0:
            # Re-read COMPLETE project spend & reservations inside the locked transaction (never trust stale snapshot).
            conv_row = await db.get(ConversationState, owner.conversation_id)
            live_review = graph_store.review_of(conv_row.payload if conv_row else {})
            live_spent = Decimal(str(live_review.get("spent_cny") or 0))
            completed = bool(live_review.get("final_version") or live_review.get("composed_from"))
            live_reserved = Decimal(str(pending_cost(live_review, live_review.get("video_provider"), completed)))
            accounted = live_review.get("accounted_takes", {}) or {}
            for tb in (await db.execute(_scope(proj.id))).scalars():
                if tb.status in ACTIVE:
                    live_reserved += Decimal(str((tb.quote or {}).get("total_cny") or 0))
                else:
                    live_spent += Decimal(str(max(0, (tb.outcome or {}).get("settled_cny", 0) - accounted.get(tb.id, 0))))
            scene_spent, scene_reserved = await scene_totals(db, proj.id)
            batch_spent, batch_reserved = await experiment_batch_totals(db, proj.id)
            live_spent += scene_spent + batch_spent
            live_reserved += scene_reserved + batch_reserved
            if live_spent + live_reserved + Decimal(str(amount)) > budget_limit:
                raise usage.QuotaExceeded("项目可用预算不足（确认前已按完整历史支出、批次及订单重算）")
        await usage.place_hold(db, ws, kind, batch.id, Decimal(str(amount)), proj.title or proj.theme, current())
        db.add(batch)
        await db.commit()
    return batch


def amount(receipts):
    return price(sum(r["amount_cny"] for r in receipts))


def billed_by(quote, kind):
    """Whose bill has this step, as provider/model. The checks and reviews all go to GLM."""
    if kind == "video":
        return f"{quote['provider']}/{quote['model']}"
    return quote["image_model"] if kind == "image" else "glm"


def unverified(receipt):
    """Nobody knows yet what the provider charged for this step, so it is held at its price."""
    return not receipt.get("confirmed") and (receipt["state"] in ("pending", "unknown") or bool(receipt.get("overrun")))


async def _settle(db, batch):
    """The charge and the outcome of a locked batch follow from its receipts."""
    charge = (await db.execute(select(UsageCharge).where(
        UsageCharge.workspace_id == batch.workspace_id, UsageCharge.ref_id == batch.id,
        UsageCharge.kind.in_(CHARGE_KINDS),
    ).with_for_update())).scalar_one()
    total = amount(batch.receipts)
    charge.amount_cny = Decimal(str(total))
    charge.status = "unverified" if any(map(unverified, batch.receipts)) else "settled" if total else "released"
    charge.updated_at = datetime.now(timezone.utc)
    batch.outcome = {**batch.outcome, "settled_cny": total,
                     "released_cny": price(batch.quote["total_cny"] - total),
                     "billing_status": charge.status}


async def checkpoint(batch, **fields):
    async with connection.get_session_factory()() as db:
        change = await db.execute(update(TakeBatch).where(
            TakeBatch.workspace_id == batch.workspace_id, TakeBatch.project_id == batch.project_id,
            TakeBatch.id == batch.id, TakeBatch.status == batch.status,
        ).values(**fields))
        if change.rowcount != 1:
            raise Changed("批次已取消或结束")
        await db.commit()
    for k, v in fields.items():
        setattr(batch, k, v)


async def finish(batch, status, *, only_queued=False):
    """Settle known returns, release unused allowance. Never replay an ambiguous submission."""
    async with connection.get_session_factory()() as db:
        row = (await db.execute(select(TakeBatch).filter_by(
            id=batch.id, workspace_id=batch.workspace_id, project_id=batch.project_id
        ).with_for_update())).scalar_one()
        if row.status not in ACTIVE or (only_queued and row.status != "queued"):
            return False
        await _settle(db, row)
        row.status = status
        await db.commit()
        batch.status, batch.outcome = row.status, row.outcome
        return True


async def confirm(batch, receipt_id, result, by):
    """An administrator read the provider's bill: this step was charged, or its money came back.

    Decided once per step. The receipt keeps its task id and the price it was held at beside the decision.
    The caller holds the project's place in the queue: a run saves the books it read when it began.
    Returns what it wrote into the project's saved state, for the caller to give to the state store.
    """
    async with connection.get_session_factory()() as db:
        row = (await db.execute(select(TakeBatch).filter_by(
            id=batch.id, workspace_id=batch.workspace_id).with_for_update())).scalar_one()
        receipt = next((r for r in row.receipts if r["id"] == receipt_id), None)
        if receipt is None:
            raise LookupError("费用记录不存在")
        if receipt.get("confirmed", {}).get("result") == result:
            return {}  # a second press, or the same request again
        if row.status in ACTIVE or not unverified(receipt):
            raise Changed("这笔费用不在待核实状态，请刷新")
        decided = {**receipt, "confirmed": {"result": result, "by": by, "at": datetime.now(timezone.utc).isoformat(),
                                            "amount_cny": receipt["amount_cny"]}}
        if result == "refunded":
            decided["amount_cny"] = 0
        row.receipts = [decided if r is receipt else r for r in row.receipts]
        await _settle(db, row)
        credited = await _credit_project(db, row)
        await db.commit()
        return credited


async def with_receipts(workspace, charges, *, admin=False):
    """Show the unverified steps of each batch, and those an administrator confirmed, with its charge."""
    ids = [c["ref_id"] for c in charges if c["kind"] in CHARGE_KINDS]
    async with connection.get_session_factory()() as db:
        rows = (await db.execute(select(TakeBatch).where(
            TakeBatch.workspace_id == workspace, TakeBatch.id.in_(ids),
            TakeBatch.status.not_in(ACTIVE)))).scalars() if ids else ()
        batches = {row.id: row for row in rows}
    for charge in charges:
        batch = batches.get(charge["ref_id"])
        charge["receipts"] = [
            {**r, "billed_by": billed_by(batch.quote, r["kind"])} if admin else shown(r)
            for r in (batch.receipts if batch else ()) if unverified(r) or r.get("confirmed")]
    return charges


def _credited(spent, takes, batch):
    """A project counted the batch as spent. It never counts more than the batch's receipts now say."""
    settled = batch.outcome["settled_cny"]
    back = takes.get(batch.id, 0) - settled
    return (round(spent - back, 4), {**takes, batch.id: settled}) if back > 0 else (spent, takes)


async def _credit_project(db, batch):
    owner = await db.get(WebProject, batch.project_id)
    state = (await db.execute(select(ConversationState).filter_by(
        conversation_id=owner.conversation_id).with_for_update())).scalar_one_or_none()
    payload = state.payload if state else {}
    changed = {}
    for key in graph_store.REVIEW_KEYS:
        review = payload.get(key) or {}
        if review.get("accounted_takes"):
            spent, takes = _credited(review["spent_cny"], review["accounted_takes"], batch)
            changed[key] = {**review, "spent_cny": spent, "accounted_takes": takes}
    if payload.get("cancelled_takes"):
        changed["cancelled_spent_cny"], changed["cancelled_takes"] = _credited(
            payload["cancelled_spent_cny"], payload["cancelled_takes"], batch)
    if changed:
        state.payload = {**payload, **changed}
        changed["conversation_id"] = owner.conversation_id
    return changed


async def recover():
    """Single-process generation queue: reconcile before generic startup interruption handling."""
    async with connection.get_session_factory()() as db:
        rows = (await db.execute(select(TakeBatch).where(TakeBatch.status.in_(ACTIVE)))).scalars().all()
    for row in rows:
        if await finish(row, "interrupted"):
            async with connection.get_session_factory()() as db:
                await db.execute(update(WebProject).filter_by(id=row.project_id, workspace_id=row.workspace_id)
                                 .values(status=row.quote["restore"], error="重拍中断，已对账，请核对批次明细"))
                await db.commit()


class Run:
    """A single in-flight supplier operation has a durable, bounded allowance."""
    def __init__(self, batch):
        self.batch = batch
        self.plan = batch.quote
        self.slot = 0
        self.retry = 0
        self.simulated = False
        self.evaluation = None
        self.pending = None
        self.stop = False

    async def begin(self, kind):
        if self.pending or self.stop or not 1 <= self.slot <= self.plan["candidates"]:
            raise Changed("前一次调用尚未完成对账")
        cfg = get_settings()
        rates = dict(image=cfg.image_cost_cny, video=registry.estimate_cost(
            self.plan["provider"], self.plan["duration_sec"], self.plan.get("quality") or ""), image_check=cfg.frame_review_call_cost_cny,
            review=cfg.vl_critic_cost_cny)
        rate = self.plan["rates"][kind]
        if not enabled() or rate != price(rates[kind]):
            raise Changed("报价已变化")
        records = self.batch.receipts
        if any(r["slot"] == self.slot and r["retry"] == self.retry and r["kind"] == kind for r in records):
            raise Changed("不能重复执行已提交的步骤")
        if price(amount(records) + rate) > self.plan["total_cny"] or self.retry > self.plan["retries_per_take"]:
            raise Changed("已达到本次确认上限")
        receipt = dict(slot=self.slot, retry=self.retry, kind=kind, state="pending", amount_cny=rate,
                       id=f"{self.batch.id}-{self.slot}-{self.retry}-{kind}", actual_cny=None)
        await checkpoint(self.batch, receipts=[*records, receipt])
        self.pending = kind

    async def returned(self, result=None, *, state="returned", task_id="", actual_cny=None):
        receipts = self.batch.receipts
        last = dict(receipts[-1], state=state, simulated=self.simulated)
        if result is not None:
            last.update(provider=result.provider, model=result.model)
            task_id = result.task_id
            if not result.cost_is_estimate:
                actual_cny = result.cost_cny
            elif result.provider in ("kling", "kling3", "kling4_flash") and task_id and not self.simulated:
                last["state"] = "unknown"
        if task_id:
            last["task_id"] = task_id
        if actual_cny is not None and not self.simulated:
            actual = price(actual_cny)
            last["actual_cny"] = actual_cny
            # A larger invoice is a reconciliation exception, never consent to buy more.
            if actual_cny > last["amount_cny"]:
                self.stop = True
                last["overrun"] = True
            last["amount_cny"] = min(actual, last["amount_cny"])
        elif state == "failed":
            last["amount_cny"] = 0
        await checkpoint(self.batch, receipts=[*receipts[:-1], last])
        self.pending = None

    async def generate(self, generate_clip, **kwargs):
        from layers.L3_visual.providers.base import VideoAttempt
        from services.generation import take_review

        attempts = []
        images = 0
        self.retry = 0
        while True:
            tail = kwargs.get("first_frame_path") if self.plan["source"] == "chain" else None
            if not kwargs.get("first_frame_path"):
                images += 1
                await self.begin("image")
            else:
                await self.begin("video")
            result = await generate_clip(**kwargs, take_run=self)
            await self.returned(result)
            attempts.append(VideoAttempt.from_result(result))
            if self.stop:
                self.evaluation = take_review.manual(bool(tail), "视频费用偏离报价，已停止追加调用")
            else:
                self.evaluation = await take_review.inspect(self, kwargs["output_path"], kwargs["image_prompt"], tail)
            if (self.retry >= self.plan["retries_per_take"] or not self.evaluation.get("artifact")
                    or self.stop or not get_settings().text_artifact_guard_blocking):
                break
            self.retry += 1
            kwargs["first_frame_path"] = None
        result.video_attempts = attempts
        result.generated_frame_count = images
        result.extra_attempts = self.retry
        return result

    async def image_ready(self, *, actual_cny: float | None = None):
        await self.returned(actual_cny=actual_cny)
        await self.begin("image_check")

    async def checked(self, *, verified=True):
        await self.returned(state="returned" if verified else "unknown")
        await self.begin("video")

    def annotate(self, take, path):
        from pathlib import Path

        entries = [r for r in self.batch.receipts if r["slot"] == self.slot]
        inputs = take["inputs"]
        group = frame_review.digest([self.plan["input_hash"], inputs["first_frame"], inputs["provider"],
                                     inputs["model"], self.retry, take["subject_versions"]])
        take.update(slot=self.slot, comparison_id=group, evaluation=self.evaluation,
                    blind=self.plan.get("blind", False), content_hash=frame_review.content(take["path"]),
                    cost_cny=amount(entries), total_cny=amount(entries),
                    measured_cny=price(sum(r.get("actual_cny") or 0 for r in entries)),
                    retries=self.retry)
        if take["first_frame_source"] == "fresh":
            take["frame_title"] = Path(path).stem + "_first_frame.png"


async def shoot(orch, cid, batch, review, key, note, hints):
    """Stage each take separately. A failure never overwrites the previous valid preview."""
    from copy import deepcopy
    import logging
    from pathlib import Path
    import shutil
    from layers.L3_visual.providers.base import ProviderPendingError, ProviderTaskFailedError

    run = Run(batch)
    index, plan = batch.clip_index, batch.quote
    locked = plan["action"] == "reshoot"
    original = review["enriched_clips"][index]
    if not locked:
        session = (await orch.state_store.get(cid)).payload
        generation_id = session.get("generation_session_id") or review.get("generation_session_id")
        if generation_id:
            await orch.persistence.emit_review_event(
                generation_id, stage="clip", decision="regen", clip_index=index+1, comment=note,
                hints=hints, event_metadata={"regen_count": original.get("regen_count", 0), "batch_id": batch.id})
    baseline = deepcopy(review)
    subjects.refresh(baseline, original.get("subject_refs") or [])
    await roles.refresh(baseline)
    template = baseline["enriched_clips"][index]
    if plan["source"] == "chain":
        baseline["prev_tail_frame"] = orch._refresh_tail(baseline, index - 1)
        if not baseline["prev_tail_frame"]:
            raise Changed("上一镜尾帧不可用")
    if not plan["rechain"] and not (plan.get("parent") and not locked):
        orch._add_revision(template, note)
    initial_regens = int(original.get("regen_count") or 0)
    template.update(version_batch=batch.id, dirty_reason=note, last_hints=list(hints or []))
    made, failed = [], []
    base_spent = float(review.get("spent_cny") or 0)
    for slot in range(1, plan["candidates"] + 1):
        if run.stop:
            break
        if plan.get("parent"):
            from services.generation.auto_approval import still_allowed
            if not await still_allowed(batch.project_id, "video",
                                       plan["approval_revision"], index):
                break
        run.slot = slot
        draft = deepcopy(baseline)
        clip = draft["enriched_clips"][index]
        clip["quality"] = plan.get("quality") or clip.get("quality", "standard")
        clip["versions"] = list(review["enriched_clips"][index].get("versions") or [])
        clip["regen_count"] = initial_regens + slot
        before = len(clip["versions"])
        products = subjects.selected(draft, clip)
        if subjects.latest_versions(products) != subjects.versions(products):
            run.stop = True
            break
        await orch.notifier.emit_progress(cid, "generating", 50, f"正在拍摄第 {slot}/{plan['candidates']} 版")
        try:
            await orch.generate_next_clip(cid, draft, start_index=index, take_run=run)
            if len(clip["versions"]) != before + 1:
                raise RuntimeError("未保存候选版本")
        except Exception as exc:
            logging.getLogger(__name__).warning("Take %s failed (%s)", slot, type(exc).__name__)
            # A job the provider took and then failed may be charged too: keep its price until it is checked.
            # A read/write timeout can happen after submission. Connection and pool timeouts cannot.
            uncertain_types = (ProviderPendingError, ProviderTaskFailedError, TimeoutError,
                               httpx.ReadTimeout, httpx.WriteTimeout)
            uncertain = next((e for e in (exc, exc.__cause__) if isinstance(e, uncertain_types)), None)
            if run.pending:
                actual = getattr(uncertain, "actual_cny", None) if run.pending == "video" else None
                unknown = uncertain and (actual is None or run.simulated)
                await run.returned(state="unknown" if unknown else "failed",
                                   task_id=getattr(uncertain, "task_id", ""), actual_cny=actual)
            failed.append(slot)
            run.stop |= uncertain is not None or isinstance(exc, Changed)
        else:
            take = clip["versions"][-1]
            if subjects.latest_versions(products) != subjects.versions(products):
                from services.generation import take_review
                take["evaluation"] = take_review.manual(
                    take["first_frame_source"] == "chain", "商品已变更，请同步后重新评审")
                run.stop = True
            made.append(dict(slot=slot, n=take["n"], candidate_id=take["candidate_id"]))
            clip.pop("version_batch", None)
            clip["quality"] = original.get("quality", "standard")  # a one-off choice for this batch
            review["subjects"] = baseline.get("subjects", [])
            for field in ("character_ref_path", "ref_image_paths", "character_name", "character_description"):
                if field in baseline:
                    review[field] = baseline[field]
            if locked:
                original.update(versions=clip["versions"], regen_count=clip["regen_count"])
                if template.get("frame_pick") is None:
                    original.pop("frame_pick", None)
            else:
                canonical = orch._clip_file(review, original)
                shutil.copy2(take["path"], canonical)
                review["enriched_clips"][index] = clip
                review.update(current_clip=clip, current_clip_path=canonical)
            review["quality_report"] = draft.get("quality_report", {})
        finally:
            Path(review["output_dir"], f"take_{batch.id}_{slot}.mp4").unlink(missing_ok=True)
        billed = amount(batch.receipts)
        # Include paid steps of failed slots in the adopted version's batch cost (4b).
        review["spent_cny"] = round(base_spent + billed, 4)
        review.setdefault("accounted_takes", {})[batch.id] = billed
        await orch.state_store.save(cid, **{key: review})
        await checkpoint(batch, outcome=dict(versions=list(made), failed=list(failed)))
    if locked:
        await orch.persistence.update_clip_state(review.get("storyboard_id"), clip_no=original["clip_no"],
                                                 clip_id=original.get("clip_id"), status=original["status"])
    return "done" if len(made) == plan["candidates"] else "partial" if made else "failed"


HOLD_SHORT = "前面的镜头用掉的比预估多（没拍成的视频也可能已扣费），项目预占不够拍第 {} 段，还差 ¥{:.2f}。确认追加后再继续"


def open_project(review, estimate):
    """A new hold for this run. An earlier one is kept in it while a job it paid for has no bill yet."""
    last = review.get("project_hold") or {}
    unbilled = [job.get("hold") for clip in review["enriched_clips"] for job in clip.get("open_videos") or []]
    review["project_hold"] = {
        "id": uuid.uuid4().hex, "limit": estimate.total, "postprod": estimate.postprod,
        "earlier": [hold for hold in [*last.pop("earlier", []), last]
                    if hold and (hold["id"] in unbilled or hold.get("unsettled"))]}


async def give_back(review, job, cost):
    """The bill of ``job`` is known: an earlier run that was charged for it owes no more than that.

    Returns the difference. What a dearer bill adds stays with the run that reads it.
    """
    earlier = (review.get("project_hold") or {}).get("earlier", [])
    hold = next((hold for hold in earlier if hold["id"] == job.get("hold")), None)
    back = max(0, round(job["cost_cny"] - cost, 4)) if hold else 0
    if back:
        hold.update(failed_cny=max(0, round(hold["failed_cny"] - back, 4)), unsettled=True)
        await settle_earlier(review["project_hold"])
    return back


async def settle_earlier(hold):
    """The charges of earlier runs follow the film's books. Setting one to its total twice changes nothing."""
    for earlier in hold.get("earlier", []):
        if earlier.get("unsettled") and await usage.settle(
                "project", earlier["id"], min(earlier["limit"], price(earlier["failed_cny"]))):
            del earlier["unsettled"]


def first_takes(review):
    """What the project's hold owes so far: v1 of each shot, and the videos of first takes that never came."""
    made = sum((c["versions"][0].get("total_cny") or 0) for c in review["enriched_clips"] if c.get("versions"))
    return max(0, round(made + review["project_hold"].get("failed_cny", 0), 4))


def hold_left(review):
    """What the project's hold still has for first takes."""
    hold = review["project_hold"]
    return hold["limit"] - hold["postprod"] - first_takes(review)


def hold_short(review, next_cny):
    """How much the project's hold lacks for another first take at ``next_cny``. 0: go on."""
    if not review.get("project_hold"):
        return 0.0
    short = next_cny - hold_left(review)
    # Every shot was quoted to the cent, so a film that goes to plan can be off by as much per shot.
    return price(short) if short > 0.01 * len(review["enriched_clips"]) else 0.0


async def close_project(review, *, completed):
    """The initial plan owns only v1 of each shot and post-production, not paid retakes."""
    hold = review.get("project_hold")
    if not hold:
        return
    await settle_earlier(hold)  # what the ledger did not confirm when the bill came
    total = min(hold["limit"], price(first_takes(review) + (hold["postprod"] if completed else 0)))
    if total:
        await usage.settle("project", hold["id"], total)
    else:
        await usage.release("project", hold["id"])
