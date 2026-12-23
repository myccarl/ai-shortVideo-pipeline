"""Offline regressions for the post-review accounting and delivery boundaries."""
import asyncio
import socket
import subprocess
import sys
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from db.models import ExperimentBatch, SceneBranch, SceneRevision
from services.generation import experiment_batch as eb, scene_compare
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, fail_at, ids, submit
from tests.test_review6b_round2 import derive
from tests.test_review6b_round5 import with_registered_video
from tests.test_review6b_round10 import ledger
from tests.test_review6b_round13 import legacy_dispute, pg_batch_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def test_lease_probe_does_not_signal_live_worker_and_detects_exit():
    with subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(0 if input() == 'done' else 1)"],
                          stdin=subprocess.PIPE) as child:
        outcome = {"lease": dict(owner="remote", host=socket.gethostname(), pid=child.pid,
                                 expires_at=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat())}
        assert eb._is_lease_alive("other", outcome)
        child.communicate(input=b"done\n", timeout=15)
        assert child.returncode == 0
        assert not eb._is_lease_alive("other", outcome)


async def test_history_dispute_is_not_known_total(batch_env):
    bid = await legacy_dispute(batch_env)
    await eb.recover()
    batch, video, child, *_ = await ledger(batch_env, bid)
    assert child.outcome["additional_risk_cny"] == 2.42
    summary = scene_compare._cost_summary([child], [child], [], [])
    assert summary["additional_risk_cny"] == summary["branch_additional_risk_cny"] == 2.42
    assert summary["paid_cny"] is None and summary["known_paid_cny"] == 2.42
    assert "历史尝试" in summary["unverified_items"][0]["reason"]
    _, env = await derive(batch_env, batch.outcome["variants"]["B"])
    quote = await eb.quote_experiment(*ids(env))
    assert quote["known_history_subtotal_cny"] >= 2.42
    assert quote["history_paid_cny"] is None


@pytest.mark.parametrize("resume", [False, True])
async def test_paid_frame_is_consumed_and_revision_is_traceable(batch_env, monkeypatch, resume):
    sid = batch_env["shots"]["shot1"]
    async with batch_env["sf"]() as db:
        b = await db.get(SceneBranch, batch_env["branch_r"])
        doc = deepcopy((await db.get(SceneRevision, (b.id, b.head))).snapshot)
        shot = doc["shots"][sid]
        shot.update(frames={}, source={})
        eb.sg._take(shot).update(source={}, used_source={})
        rev, _ = await eb.store._stage_revision(db, b, eb.store.CreateBranch(request_id="auto-frame"), doc, "fixture")
        await db.commit()
    _, env = await derive(batch_env, dict(branch_id=b.id, branch_revision=rev.revision))
    calls, send = [], eb.FakeSceneProvider.submit

    def track(self, payload, *args):
        calls.append(deepcopy(payload))
        return send(self, payload, *args)

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", track)
    if resume:
        paused = await fail_at(env, "B", "video")
        result = await eb.resume_batch(*ids(env), paused["id"])
    else:
        result = await submit(env)
    assert result["status"] == "completed"
    frame = action(result, "image", "B")["receipt"]["media"]
    assert calls[0]["source_frame"] == action(result, "video", "B")["receipt"]["used_frame"] == frame
    item = result["outcome"]["variants"]["B"]
    async with env["sf"]() as db:
        delivered = await db.get(SceneRevision, (item["branch_id"], item["branch_revision"]))
        shot = delivered.snapshot["shots"][sid]
        assert shot["frames"][shot["source"]["frame"]] == frame
        assert eb.sg._take(shot)["used_source"] == {"frame": frame}


@pytest.mark.parametrize("cleanup", ["startup", "explicit"])
async def test_interrupted_read_before_explicit_refund_retires(batch_env, monkeypatch, cleanup):
    result = await with_registered_video(batch_env, monkeypatch)
    key = (*ids(batch_env), result["id"])
    calls = []

    async def poll(self, tid, count):
        calls.append(tid)
        if len(calls) == 1:
            raise asyncio.CancelledError
        return dict(code=0, data=[dict(id=tid, status="succeeded", refunded=True)])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    with pytest.raises(asyncio.CancelledError):
        await eb.resume_batch(*key)
    assert (await eb.resume_batch(*key))["settled_cny"] == 1.01
    async with batch_env["sf"]() as db:
        row = await db.get(ExperimentBatch, result["id"])
        reader, = row.outcome["billing_readers"]
        row.outcome = {**row.outcome, "billing_readers": [dict(reader, until=0)]}
        await db.commit()
    if cleanup == "startup":
        await eb.recover()
    else:
        await eb.resume_batch(*key)
    item, = (await eb.list_batches(*ids(batch_env)))["batches"]
    assert not item["needs_reconciliation"] and len(calls) == 2
    assert not (await ledger(batch_env, result["id"]))[0].outcome["billing_readers"]
    assert not list(batch_env["out_dir"].rglob("poll-*.json"))


@pytest.mark.pg
async def test_pg_listing_uses_one_statement_for_financial_snapshot(pg_batch_env):
    env = pg_batch_env
    await submit(env)
    projections = []

    def observe(ctx):
        if ctx.is_select:
            entities = [col.get("entity") for col in ctx.statement.column_descriptions if col["expr"] is col.get("entity")]
            if ExperimentBatch in entities:
                projections.append(entities)

    event.listen(Session, "do_orm_execute", observe)
    try:
        row, = (await eb.list_batches(*ids(env)))["batches"]
    finally:
        event.remove(Session, "do_orm_execute", observe)
    assert row["conservation_ok"] and row["actions"]
    assert projections == [[ExperimentBatch, eb.ExperimentBatchAction]]


async def test_delayed_thread_does_not_refresh_old_file_observation(batch_env, monkeypatch):
    await submit(batch_env)
    thread = asyncio.to_thread
    seen, release = asyncio.Event(), asyncio.Event()

    async def delayed(fn, *args, **kwargs):
        result = await thread(fn, *args, **kwargs)
        if fn is eb._inspect_delivery and not seen.is_set():
            seen.set()
            await release.wait()
        return result

    monkeypatch.setattr(asyncio, "to_thread", delayed)
    old = asyncio.create_task(eb.list_batches(*ids(batch_env)))
    try:
        await asyncio.wait_for(seen.wait(), 5)
        monkeypatch.setattr(eb, "_verify_hydrated_media", lambda *args: False)
        latest = await eb.list_batches(*ids(batch_env))
    finally:
        release.set()
    before = next(iter((await old)["batches"][0]["outcome"]["variants"].values()))
    after = next(iter(latest["batches"][0]["outcome"]["variants"].values()))
    assert before["deliverable"] and not after["deliverable"]
    assert before["delivery_checked_at"] < after["delivery_checked_at"]
