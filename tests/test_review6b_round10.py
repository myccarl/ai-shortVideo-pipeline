"""Purchase identity, billing evidence and UI quote contracts for stage 6b."""
import asyncio
from contextlib import asynccontextmanager
from decimal import Decimal

import pytest
from sqlalchemy import select

from db.models import ExperimentBatch, ExperimentBatchAction, SceneOrder, UsageCharge, WebAsset, Workspace
from services.accounts import usage
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, fail_at, ids, submit
from tests.test_review6b_round2 import derive
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_review6b_round5 import with_registered_video
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


def record_dispatches(monkeypatch):
    calls = []
    orig = eb.FakeSceneProvider.submit

    def capture(self, payload, task_id):
        reply = orig(self, payload, task_id)
        calls.append((payload["action_key"], reply["data"]["id"]))
        return reply

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", capture)
    return calls


@asynccontextmanager
async def legacy_retry_window(env, bid):
    """Seed a legacy overlap: the replacement predates registration of the old reader.

    New reservations are now fenced while a reader is registered (round 13).
    Restore its exact identity and liability before delivering the late proof.
    """
    async with env["sf"]() as db:
        row = await db.get(ExperimentBatch, bid)
        reader, = row.outcome["billing_readers"]
        row.outcome = {**row.outcome, "billing_readers": []}
        await db.commit()
    try:
        yield
    finally:
        async with env["sf"]() as db:
            row = await db.get(ExperimentBatch, bid)
            assert not row.outcome["billing_readers"]
            row.outcome = {**row.outcome, "billing_readers": [reader]}
            actions = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=bid))).scalars().all()
            await eb._reconcile_batch_financials(db, row, actions, terminal=False)
            await db.commit()


async def ledger(env, bid):
    async with env["sf"]() as db:
        row = await db.get(ExperimentBatch, bid)
        v = (await db.execute(select(ExperimentBatchAction).filter_by(
            batch_id=bid, kind="video", owner_label="B",
        ))).scalar_one()
        return (row, v, await db.get(SceneOrder, v.order_id),
                await db.get(UsageCharge, row.usage_charge_id), await usage._spent(db, "default"))


async def test_resume_respects_another_batches_unknown_purchase(batch_env, monkeypatch):
    calls = record_dispatches(monkeypatch)
    first = await fail_at(batch_env, "B", "video")
    from tests import test_review6b_round3
    with monkeypatch.context() as m:
        m.setattr(test_review6b_round3, "submit", lambda env: submit(env, "second"))
        other = await missing_video_receipt(batch_env, m)
    key = action(first, "video", "B")["action_key"]
    assert calls == [(key, action(other, "video", "B")["receipt"]["provider_task_id"])]
    assert not (await eb.quote_experiment(*ids(batch_env)))["can_confirm"]
    before = await ledger(batch_env, first["id"])
    for _ in range(2):
        with pytest.raises(eb.store.Conflict, match="禁止重买"):
            await eb.resume_batch(*ids(batch_env), first["id"])
    after = await ledger(batch_env, first["id"])
    assert len(calls) == 1
    assert after[1].state == before[1].state and after[2].status == before[2].status
    assert after[3].amount_cny == before[3].amount_cny and after[4] == before[4]


async def test_other_running_batch_blocks_resume_even_before_first_dispatch(batch_env):
    first = await fail_at(batch_env, "B", "video")
    second = await submit(batch_env, "second")
    async with batch_env["sf"]() as db:
        row = await db.get(ExperimentBatch, second["id"])
        row.status = "queued"
        await db.commit()
    with pytest.raises(eb.store.Conflict, match="正在执行"):
        await eb.resume_batch(*ids(batch_env), first["id"])


@pytest.mark.parametrize("late", ["timeout", "invalid", "processing", "free", "refund", "reverse", "prior"])
async def test_independent_pollers_preserve_strong_evidence(batch_env, monkeypatch, late):
    calls = record_dispatches(monkeypatch)
    prior = late == "prior"
    b = await (missing_video_receipt(batch_env, monkeypatch) if prior else with_registered_video(batch_env, monkeypatch))
    key = (*ids(batch_env), b["id"])
    async with batch_env["sf"]() as db:
        ws = await db.get(Workspace, "default")
        ws.monthly_budget_cny = Decimal("6.12" if prior else "3.70")
        await db.commit()

    started, release = asyncio.Event(), asyncio.Event()
    looked_up = []

    async def poll(self, tid, count):
        looked_up.append(tid)
        if len(looked_up) == 1:
            started.set()
            await asyncio.wait_for(release.wait(), 45)
            if late == "timeout":
                raise TimeoutError()
            if late == "invalid":
                return {"code": 503}
            proof = {
                "processing": dict(status="processing"),
                "free": dict(status="succeeded", charged=False),
                "refund": dict(status="succeeded", refunded=True),
                "reverse": dict(status="not_submitted", refunded=True),
                "prior": dict(status="succeeded", charged=True),
            }[late]
        else:
            proof = dict(status="failed" if prior else "succeeded", charged=late == "reverse")
        return {"code": 0, "data": [dict(id=tid, **proof)]}

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    slow = asyncio.create_task(eb.resume_batch(*key))
    try:
        await asyncio.wait_for(started.wait(), 10)
        # Two event loops model independent workers. No concurrent SQLite writes.
        if prior:
            async with legacy_retry_window(batch_env, b["id"]):
                fast = await asyncio.to_thread(lambda: asyncio.run(eb.resume_batch(*key)))
        else:
            fast = await asyncio.to_thread(lambda: asyncio.run(eb.resume_batch(*key)))
        assert fast["status"] == "completed"
        if late not in ("prior", "reverse"):
            assert fast["settled_cny"] == 1.01
            with pytest.raises(usage.QuotaExceeded):
                await usage.reserve("r10", late, 2.42)
        assert (await ledger(batch_env, b["id"]))[4] == Decimal("6.12" if prior else "3.70")
    finally:
        release.set()
        result = (await asyncio.gather(slow, return_exceptions=True))[0]
    assert isinstance(result, eb.store.Conflict)
    assert looked_up == [calls[0][1]] * 2
    if late not in ("prior", "reverse"):
        await usage.reserve("r10", late, 2.42)
    row, v, order, parent, spent = await ledger(batch_env, b["id"])
    assert spent <= Decimal("6.12" if prior else "3.70")
    assert len(calls) == (2 if prior else 1)
    if prior:
        old = v.receipt["attempts"][0]
        assert old["provider_task_id"] == calls[0][1] and old["billing_proof"] == "conflict"
        assert old["late_receipts"][0]["charged"] is True
        assert order.actions[0]["receipt"]["attempts"] == [old]
        assert v.receipt["provider_task_id"] == calls[1][1] and v.state == "done"
        assert row.status == "unverified" and parent.amount_cny == Decimal("5.85")
        assert row.settled_cny == Decimal("3.43")
        assert row.outcome["additional_risk_cny"] == 2.42 and spent == Decimal("6.12")
        assert not (await eb.quote_experiment(*ids(batch_env)))["can_confirm"]
        again = await eb.resume_batch(*key)
        assert again["status"] == "unverified" and len(calls) == 2
    elif late == "reverse":
        assert row.status == "unverified" and v.state == "unknown"
        assert v.receipt.get("attempt_no", 1) == 1 and v.receipt["media"]
        assert v.receipt["billing_reversed"] is True and v.unverified_cny == 0
        assert parent.amount_cny == Decimal("1.01")
    else:
        assert row.status == order.status == "completed" and v.state == "done"
        assert parent.amount_cny == Decimal("1.01") and spent == Decimal("3.70")
        assert v.settled_cny == v.unverified_cny == 0 and v.released_cny == Decimal("2.42")


@pytest.mark.parametrize("proof", [{"charged": False}, {"refunded": True}])
async def test_zero_cost_damaged_media_repair_does_not_occupy_quota(batch_env, monkeypatch, proof):
    calls = record_dispatches(monkeypatch)
    b = await with_registered_video(batch_env, monkeypatch)
    v = action(b, "video", "B")
    async with batch_env["sf"]() as db:
        asset = await db.get(WebAsset, v["receipt"]["media"]["asset_id"])
    path = batch_env["out_dir"] / asset.rel_path
    data = path.read_bytes()
    path.write_bytes(b"unusable")
    answers = [proof, {}]

    async def poll(self, tid, count):
        return dict(code=0, data=[dict(id=tid, status="succeeded", **answers.pop(0))])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    key = (*ids(batch_env), b["id"])
    mid = await eb.resume_batch(*key)
    assert mid["status"] == "unverified" and mid["unverified_cny"] == 0
    _, v, child, _, _ = await ledger(batch_env, b["id"])
    assert v.state == "unknown" and v.released_cny == Decimal("2.42")
    assert child.outcome["billing_status"] == ("refunded" if "refunded" in proof else "unbilled")
    path.write_bytes(data)
    end = await eb.resume_batch(*key)
    assert end["status"] == "completed" and end["settled_cny"] == 1.01
    assert len(calls) == 1 and end["conservation_ok"]


@pytest.mark.parametrize("first", [True, False])
async def test_refund_does_not_authorize_resubmitting_registered_media(batch_env, monkeypatch, first):
    calls = record_dispatches(monkeypatch)
    b = await with_registered_video(batch_env, monkeypatch)
    answers = [dict(status="not_submitted", refunded=True)] if first else [
        dict(status="processing", refunded=True), dict(status="not_submitted"),
    ]

    async def poll(self, tid, count):
        return dict(code=0, data=[dict(id=tid, **answers.pop(0))])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    for _ in range(len(answers)):
        result = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(result, "video", "B")
    assert len(calls) == 1 and v["state"] == "unknown" and v["unverified_cny"] == 0
    assert v["receipt"]["media"] and v["receipt"]["billing_conflict"]


async def test_control_quote_shows_actual_music_from_first_generation(batch_env):
    assert (await eb.quote_experiment(*ids(batch_env)))["control"]["bgm"] is None
    first = await submit(batch_env)
    c = first["outcome"]["variants"]["C"]
    _, second = await derive(batch_env, c)
    q = await eb.quote_experiment(*ids(second))
    assert q["control"]["bgm"]["sha256"] == c["bgm"]["sha256"]
    assert q["control"]["bgm"]["volume_ratio"] == 0.30
    assert q["variants"]["C"]["bgm"]["volume_ratio"] == 0.18
