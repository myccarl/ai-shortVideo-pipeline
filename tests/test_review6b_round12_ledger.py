"""Compound recovery cases. Only isolated fixtures and the offline provider."""
import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from db.models import ExperimentBatch, ExperimentBatchAction, ExperimentVariant, UsageCharge, Workspace
from services.accounts import usage
from services.generation import experiment_batch as eb, take_budget
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, fail_at, ids, submit
from tests.test_review6b_round5 import with_registered_video
from tests.test_review6b_round10 import ledger, record_dispatches
from tests.test_web_api import web_env  # noqa: F401


def test_archived_proof_respects_json_types_and_exact_task():
    identity = dict(attempt_no=1, provider_task_id="provider-a", local_task_id="task-a")

    def merge(rec, **item):
        result = dict(identity, polled=dict(code=0, data=[dict(id="provider-a", status="succeeded", **item)]))
        return eb._remember_archived_poll(rec, result)

    for wrong in (1, 1.0, "1", 0, None, "true"):
        rec = dict(attempt_no=3, attempts=[dict(identity, billing_proof="unbilled")])
        before = merge(rec, charged=wrong)
        assert not eb._historical_dispute(before)
        conflict = merge(before, charged=True)
        assert eb._historical_dispute(conflict)
        old = conflict["attempts"][0]
        assert old["late_receipts"][-1]["charged"] is True and len(old["late_receipts"]) == 2
        assert merge(conflict, charged=True) == conflict
        for refund in (1, "true", None, False):
            assert eb._historical_dispute(merge(conflict, refunded=refund))
        invalid = {**identity, "local_task_id": "task-b", "polled": {
            "code": 0, "data": [dict(id="provider-a", status="failed", refunded=True)]}}
        assert eb._remember_archived_poll(conflict, invalid) == conflict
        resolved = merge(conflict, refunded=True)
        assert not eb._historical_dispute(merge(resolved, charged=True))


@pytest.mark.asyncio
@pytest.mark.parametrize(("label", "transition", "inline"), [("C", "cut", True), ("A", "cut", False), ("C", "fade", False)])
async def test_old_post_cannot_advance_another_batches_revision(batch_env, label, transition, inline):
    key = ids(batch_env)
    original = await fail_at(batch_env, label, "post")
    q = await eb.quote_experiment(*key, eb.BatchQuoteRequest(transition=transition))
    assert q["can_confirm"]
    req = eb.BatchConfirmRequest(request_id="second", maximum_cny=q["total_limit_cny"], transition=transition,
                                 **{k: q[k] for k in ("quote_id", "rule_version", "input_hash", "rate_version")})
    second = await eb.confirm_batch(*key, req, execute_inline=True)
    assert second["status"] == "completed"
    async with batch_env["sf"]() as db:
        spent = await usage._spent(db, "default")
    with pytest.raises(eb.store.Conflict, match="禁止重买|修订"):
        await eb.resume_batch(*key, original["id"], execute_inline=inline)
    assert original["id"] not in eb._batch_workers
    async with batch_env["sf"]() as db:
        assert await usage._spent(db, "default") == spent
        v = (await db.execute(select(ExperimentVariant).filter_by(experiment_id=key[1], label=label))).scalar_one()
        assert v.branch_revision == 2
        rows = (await db.execute(select(ExperimentBatchAction).filter_by(
            experiment_id=key[1], owner_label=label, kind="post"))).scalars().all()
        assert [a.batch_id for a in rows if a.settled_cny] == [second["id"]]
        assert action(second, "post", label)["settled_cny"] == 0.25


@pytest.mark.asyncio
@pytest.mark.parametrize(("period", "status"), [
    ("now", "processing"), ("now", "failed"), ("before", "succeeded"), ("during", "succeeded")
])
async def test_pending_reader_blocks_spend_then_debit_stays_with_purchase(batch_env, monkeypatch, period, status):
    calls = record_dispatches(monkeypatch)
    b = await with_registered_video(batch_env, monkeypatch)
    key = (*ids(batch_env), b["id"])
    parent_id = b["usage_charge_id"]
    prev_month = usage.month_start() - timedelta(hours=1)

    async def parents():
        async with batch_env["sf"]() as db:
            rows = (await db.execute(select(UsageCharge).filter_by(
                kind="experiment_batch", ref_id=b["id"]).order_by(UsageCharge.id))).scalars()
            return [(r.id, r.amount_cny, r.status) for r in rows]

    async with batch_env["sf"]() as db:
        (await db.get(Workspace, "default")).monthly_budget_cny = Decimal("3.70")
        if period == "before":
            (await db.get(UsageCharge, parent_id)).created_at = prev_month
        await db.commit()
    started, release = asyncio.Event(), asyncio.Event()

    async def poll(self, tid, count):
        assert tid == calls[0][1]
        if not started.is_set():
            started.set()
            await release.wait()
            return dict(code=0, data=[dict(id=tid, status=status, charged=True)])
        return dict(code=0, data=[dict(id=tid, status="succeeded", charged=False)])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    slow = asyncio.create_task(eb.resume_batch(*key))
    try:
        await asyncio.wait_for(started.wait(), 15)
        fast = await asyncio.to_thread(lambda: asyncio.run(eb.resume_batch(*key)))
        assert fast["conservation_ok"] and fast["unverified_cny"] == 2.42
        if period == "during":
            async with batch_env["sf"]() as db:
                (await db.get(UsageCharge, parent_id)).created_at = prev_month
                await db.commit()
        if period != "now":
            await usage.reserve("independent", "other", 2.93 if period == "before" else 3.43)
        with pytest.raises(usage.QuotaExceeded):
            await usage.reserve("independent", "once-more", 0.01)
        assert (await ledger(batch_env, b["id"]))[4] == Decimal("3.70")
    finally:
        release.set()
        result = (await asyncio.gather(slow, return_exceptions=True))[0]
    assert isinstance(result, eb.store.Conflict)
    await eb.recover()
    row, v, child, parent, spent = await ledger(batch_env, b["id"])
    assert spent == Decimal("3.70") and len(calls) == 1
    assert v.receipt["billing_charge_id"] == parent_id
    assert v.receipt["billing_proof"] == "conflict" and not v.receipt.get("billing_resolution")
    assert child.outcome["billing_status"] == parent.status == row.status == "unverified"
    assert row.unverified_cny == Decimal("2.42")
    rows = await parents()
    assert rows[0] == (parent_id, Decimal("2.93" if period == "before" else "3.43"), "unverified")
    if period == "before":
        assert len(rows) == 2 and rows[1][1:] == (Decimal("0.50"), "settled")
    else:
        assert len(rows) == 1

    async def refund(self, tid, count):
        return dict(code=0, data=[dict(id=tid, status="succeeded", refunded=True)])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", refund)
    result = await eb.resume_batch(*key)
    assert result["status"] == "completed" and result["unverified_cny"] == 0 and len(calls) == 1
    final = await parents()
    assert final[1:] == rows[1:]
    assert final[0] == (parent_id, rows[0][1] - Decimal("2.42"), "settled")


@pytest.mark.asyncio
async def test_startup_accounts_for_two_unflagged_archived_disputes_once(batch_env, monkeypatch):
    calls = record_dispatches(monkeypatch)
    b = await submit(batch_env)
    bid = b["id"]
    async with batch_env["sf"]() as db:
        batch = await db.get(ExperimentBatch, bid)
        batch.outcome = {k: v for k, v in batch.outcome.items() if k != "additional_risk_cny"}
        action_row = (await db.execute(select(ExperimentBatchAction).filter_by(
            batch_id=bid, owner_label="B", kind="video"))).scalar_one()
        action_row.receipt = {**action_row.receipt, "attempt_no": 3, "attempts": [
            dict(attempt_no=i, provider_task_id=f"old{i}", local_task_id=f"local{i}",
                 billing_proof="conflict", billing_confirmed_charged=True) for i in (1, 2)]}
        await db.commit()
    for _ in range(2):
        await eb.recover()
        row, v, child, parent, spent = await ledger(batch_env, bid)
        assert row.settled_cny == Decimal("3.43") and spent == Decimal("8.54")
        assert parent.status == "unverified" and parent.amount_cny == Decimal("8.27")
        assert child.outcome["additional_risk_cny"] == row.outcome["additional_risk_cny"] == 4.84
        assert all(attempt["billing_charge_id"] == parent.id for attempt in v.receipt["attempts"])
        async with batch_env["sf"]() as db:
            assert await take_budget.experiment_batch_totals(db, batch_env["project_id"]) == (
                Decimal("3.43"), Decimal("4.84"))

    async def reverse_one(self, tid, count):
        return dict(code=0, data=[dict(id=tid, status="failed", refunded=tid == "old1")])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", reverse_one)
    for _ in range(2):
        result = await eb.resume_batch(*ids(batch_env), bid)
        assert result["conservation_ok"] and result["outcome"]["additional_risk_cny"] == 2.42
        assert (await ledger(batch_env, bid))[4] == Decimal("6.12") and len(calls) == 1
