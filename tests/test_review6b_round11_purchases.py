"""6b. Exercise real reservation/dispatch boundaries, including interleaved readers."""
import asyncio
import threading
from decimal import Decimal

import pytest
from sqlalchemy import select

from db.models import ExperimentBatch, ExperimentBatchAction, Workspace
from services.accounts import usage
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, fail_at, ids, submit
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_review6b_round5 import with_registered_video
from tests.test_review6b_round10 import ledger, legacy_retry_window, record_dispatches
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("gate", ["before_submit", "after_submit_no_receipt", "lost_second"])
async def test_old_charge_blocks_dispatch_until_exact_reversal(batch_env, monkeypatch, gate):
    calls = record_dispatches(monkeypatch)
    first = await missing_video_receipt(batch_env, monkeypatch)
    bid = first["id"]
    key = (*ids(batch_env), bid)
    original = calls[0][1]
    first_reader, unblock = asyncio.Event(), asyncio.Event()
    at_gate, continue_dispatch = threading.Event(), threading.Event()
    looked_up = []

    async def poll(self, tid, count):
        looked_up.append(tid)
        if len(looked_up) == 1:
            first_reader.set()
            await asyncio.wait_for(unblock.wait(), 45)
            item = dict(status="succeeded", charged=True)
        else:
            item = dict(status="failed", charged=False)
        return dict(code=0, data=[dict(id=tid, **item)])

    def pause(stage, batch_id, action_key, meta):
        if stage == gate and meta["kind"] == "video":
            at_gate.set()
            if not continue_dispatch.wait(45):
                raise TimeoutError("first poll never returned")

    register = eb._register_asset

    async def interrupt(db, pid, path, kind, mime):
        if path.name.startswith("vid-"):
            raise OSError("interrupt second registration")
        return await register(db, pid, path, kind, mime)

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    slow = asyncio.create_task(eb.resume_batch(*key))
    fast = None
    try:
        await asyncio.wait_for(first_reader.wait(), 20)
        with monkeypatch.context() as m:
            if gate == "lost_second":
                m.setattr(eb, "_register_asset", interrupt)
            m.setattr(eb, "_fault_hook", pause)
            async with legacy_retry_window(batch_env, bid):
                fast = asyncio.create_task(asyncio.to_thread(lambda: asyncio.run(eb.resume_batch(*key))))
                if gate == "lost_second":
                    assert (await fast)["status"] == "unverified"
                else:
                    assert await asyncio.to_thread(at_gate.wait, 25)
            unblock.set()
            with pytest.raises(eb.store.Conflict):
                await slow
            _, video, _, _, _ = await ledger(batch_env, bid)
            assert video.receipt["attempts"][0]["billing_proof"] == "conflict"
            assert video.receipt["history_billing_conflict"]
            assert not (await eb.quote_experiment(*ids(batch_env)))["can_confirm"]
            continue_dispatch.set()
            assert (await fast)["status"] == "unverified"
    finally:
        unblock.set()
        continue_dispatch.set()
        await asyncio.gather(*[x for x in (fast, slow) if x], return_exceptions=True)

    assert looked_up == [original, original]
    n = 2 if gate == "lost_second" else 1
    assert len(calls) == n
    if n == 2:
        assert calls[1][1].endswith("-a2")
    # Simulate an older ledger that lost the denormalized history flag.
    async with batch_env["sf"]() as db:
        stored = (await db.execute(select(ExperimentBatchAction).filter_by(
            batch_id=bid, kind="video", owner_label="B",
        ))).scalar_one()
        stored.receipt = {k: v for k, v in stored.receipt.items() if k != "history_billing_conflict"}
        await db.commit()
    assert not (await eb.quote_experiment(*ids(batch_env)))["can_confirm"]
    for _ in range(2):
        with pytest.raises(eb.store.Conflict, match="禁止重买"):
            await eb.resume_batch(*key)
    row, a, child, parent, spent = await ledger(batch_env, bid)
    assert row.status == "unverified" and a.state in ("released", "failed")
    assert len(calls) == n and a.receipt["attempts"][0]["billing_proof"] == "conflict"
    assert child.actions[0]["receipt"]["attempts"][0]["provider_task_id"] == original
    # A disputed archived purchase still consumes exactly one risk hold
    # even after the attempted replacement has been released.
    assert parent.status == "unverified"
    assert parent.amount_cny == Decimal("2.93") and spent == Decimal("3.20")
    assert row.unverified_cny == a.unverified_cny == Decimal("2.42")
    assert child.outcome["billing_status"] == "unverified"
    assert child.outcome["unverified_cny"] == 2.42

    async def reverse(self, tid, count):
        assert tid == original
        return dict(code=0, data=[dict(id=tid, status="failed", refunded=True)])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", reverse)
    recovered = await eb.resume_batch(*key)
    assert recovered["status"] == "completed" and recovered["conservation_ok"]
    assert len(calls) == n + 1 and calls[-1][1].endswith(f"-a{n+1}")
    assert recovered["settled_cny"] == 3.43
    receipt = action(recovered, "video", "B")["receipt"]
    assert not receipt.get("history_billing_conflict")
    assert receipt["attempts"][0]["billing_resolution"] == "refunded"
    assert receipt["provider_task_id"] == calls[-1][1]


@pytest.mark.parametrize("stop", ["review", "post"])
async def test_paid_clip_owned_by_other_partial_batch_is_not_rebought(batch_env, monkeypatch, stop):
    calls = record_dispatches(monkeypatch)
    old = await fail_at(batch_env, "B", "video")

    def fail(stage, bid, key, meta):
        if stage == "before_submit" and meta["owner"] == "B" and meta["kind"] == stop:
            raise RuntimeError("stop after video")

    with monkeypatch.context() as m:
        m.setattr(eb, "_fault_hook", fail)
        paid = await submit(batch_env, "paid")
    assert paid["status"] == "partial_failed"
    v = action(paid, "video", "B")
    assert v["state"] == "done" and v["settled_cny"] == 2.42
    assert v["action_key"] == action(old, "video", "B")["action_key"]
    existing = (await ledger(batch_env, old["id"]))[4]
    q = await eb.quote_experiment(*ids(batch_env))
    assert not q["can_confirm"] and any(paid["id"] in err for err in q["blockers"])
    with pytest.raises(eb.store.Conflict, match="禁止重买"):
        await submit(batch_env, "new", q)
    with pytest.raises(eb.store.Conflict, match="禁止重买"):
        await eb.resume_batch(*ids(batch_env), old["id"])
    assert (await ledger(batch_env, old["id"]))[4] == existing
    assert len((await eb.list_batches(*ids(batch_env)))["batches"]) == 2
    finished = await eb.resume_batch(*ids(batch_env), paid["id"])
    assert finished["status"] == "completed" and finished["conservation_ok"]
    assert calls == [(v["action_key"], v["receipt"]["provider_task_id"])]
    assert action(finished, "video", "B")["receipt"]["media"] == v["receipt"]["media"]


@pytest.mark.parametrize("late", [
    {"status": "failed", "charged": False}, {"status": "not_submitted", "charged": False},
    {"status": "cancelled"}, {"status": "failed", "refunded": True},
    {"status": "processing", "refunded": True},
])
async def test_free_delivery_survives_late_status_without_debit(batch_env, monkeypatch, late):
    calls = record_dispatches(monkeypatch)
    b = await with_registered_video(batch_env, monkeypatch)
    key = (*ids(batch_env), b["id"])
    async with batch_env["sf"]() as db:
        (await db.get(Workspace, "default")).monthly_budget_cny = Decimal("3.70")
        await db.commit()
    started, release = asyncio.Event(), asyncio.Event()

    async def poll(self, tid, count):
        if not started.is_set():
            started.set()
            await asyncio.wait_for(release.wait(), 45)
            return dict(code=0, data=[dict(id=tid, **late)])
        return dict(code=0, data=[dict(id=tid, status="succeeded", charged=False)])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    slow = asyncio.create_task(eb.resume_batch(*key))
    try:
        await asyncio.wait_for(started.wait(), 15)
        fast = await asyncio.to_thread(lambda: asyncio.run(eb.resume_batch(*key)))
        assert fast["status"] == "completed" and fast["settled_cny"] == 1.01
        assert fast["unverified_cny"] == 2.42
        with pytest.raises(usage.QuotaExceeded):
            await usage.reserve("independent", "r11", 2.42)
    finally:
        release.set()
        result = (await asyncio.gather(slow, return_exceptions=True))[0]
    assert isinstance(result, eb.store.Conflict)
    # Only after all readers have returned can another project use the release.
    await usage.reserve("independent", "r11", 2.42)
    row, a, child, parent, spent = await ledger(batch_env, b["id"])
    assert spent == Decimal("3.70") and parent.amount_cny == Decimal("1.01")
    assert row.status == child.status == "completed" and a.state == "done"
    assert a.settled_cny == a.unverified_cny == 0
    assert child.outcome["billing_status"] == ("refunded" if late.get("refunded") else "unbilled")
    assert a.receipt["late_receipts"][-1] == dict(id=calls[0][1], **late)
    assert len(calls) == 1



async def test_older_resumed_and_disputed_batches_are_not_truncated(batch_env):
    from datetime import datetime, timedelta, timezone

    pid, eid = ids(batch_env)
    started = datetime.now(timezone.utc)
    async with batch_env["sf"]() as db:
        for n in range(24):
            db.add(ExperimentBatch(
                id=f"batch{n:02d}", request_id=f"history-{n}", request_hash="a" * 64,
                quote_id="b" * 64, input_hash="c" * 64,
                workspace_id="default", project_id=pid, experiment_id=eid,
                rule_version=eb.RULE_VERSION, rate_version=eb.RATE_VERSION,
                status={0: "running", 1: "unverified"}.get(n, "cancelled"),
                total_limit_cny=0, confirmed_cny=0, quote_snapshot={}, actor="review",
                outcome={}, created_at=started + timedelta(minutes=n),
            ))
        await db.commit()
    rows = (await eb.list_batches(pid, eid))["batches"]
    assert len(rows) == 22
    assert rows[0]["id"] == "batch23"
    assert [(r["id"], r["status"]) for r in rows[-2:]] == [
        ("batch01", "unverified"), ("batch00", "running"),
    ]
