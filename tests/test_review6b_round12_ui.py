"""Cross-check batch selection and delivery independently of purchase state."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from db.models import ExperimentBatch, ExperimentBatchAction, WebAsset
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, fail_at, ids
from tests.test_review6b_round10 import record_dispatches
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _older_than_page(env):
    """Fill the page with empty cancellations like a sequence of early aborts."""
    pid, eid = ids(env)
    now = datetime.now(timezone.utc)
    async with env["sf"]() as db:
        for i in range(21):
            db.add(ExperimentBatch(
                id=f"empty{i}", request_id=f"abort-{i}", request_hash="a" * 64,
                workspace_id="default", project_id=pid, experiment_id=eid,
                rule_version=eb.RULE_VERSION, rate_version=eb.RATE_VERSION,
                quote_id="b" * 64, input_hash="c" * 64, quote_snapshot={}, actor="review",
                status="cancelled", confirmed_cny=0, total_limit_cny=0, outcome={},
                created_at=now + timedelta(minutes=i + 1),
            ))
        await db.commit()


async def test_paid_owner_survives_pagination_and_lost_file_is_a_read_projection(batch_env, monkeypatch):
    calls = record_dispatches(monkeypatch)
    first = await fail_at(batch_env, "B", "post")
    args = ids(batch_env)
    assert first["status"] == "partial_failed"
    assert action(first, "video", "B")["settled_cny"] > 0
    await _older_than_page(batch_env)

    async def original():
        rows = (await eb.list_batches(*args))["batches"]
        assert len(rows) == 21 and rows[-1]["id"] == first["id"]
        assert all(b["status"] == "cancelled" for b in rows[:-1])
        return rows[-1]

    quote = await eb.quote_experiment(*args)
    assert not quote["can_confirm"] and first["id"] in " ".join(quote["blockers"])
    assert (await original())["status"] == "partial_failed"
    done = await eb.resume_batch(*args, first["id"])
    assert done["status"] == "completed"
    ready = await original()
    aid = ready["outcome"]["variants"]["A"]["asset_id"]
    async with batch_env["sf"]() as db:
        path = batch_env["out_dir"] / (await db.get(WebAsset, aid)).rel_path
    away = path.with_suffix(".missing")
    path.rename(away)
    try:
        lost = await original()
    finally:
        away.rename(path)
    back = await original()
    assert [row["status"] for row in (ready, lost, back)] == [
        "completed", "delivery_unavailable", "completed"
    ]
    assert len(calls) == 1
    assert len({row["updated_at"] for row in (ready, lost, back)}) == 1
    checks = [row["outcome"]["variants"]["A"]["delivery_checked_at"] for row in (ready, lost, back)]
    assert checks[0] < checks[1] < checks[2]
    assert len({row["settled_cny"] for row in (ready, lost, back)}) == 1
    async with batch_env["sf"]() as db:
        stored = await db.get(ExperimentBatch, first["id"])
        assert "delivery_checked_at" not in stored.outcome["variants"]["A"]


async def test_completed_legacy_conflict_reachable_without_repurchase(batch_env, monkeypatch):
    calls = record_dispatches(monkeypatch)
    first = await fail_at(batch_env, "B", "post")
    args = ids(batch_env)
    done = await eb.resume_batch(*args, first["id"])
    assert done["status"] == "completed"
    async with batch_env["sf"]() as db:
        v = (await db.execute(select(ExperimentBatchAction).filter_by(
            batch_id=first["id"], kind="video", owner_label="B",
        ))).scalar_one()
        v.receipt = {**v.receipt, "attempt_no": 2, "attempts": [{
            "attempt_no": 1, "local_task_id": "old-local", "provider_task_id": "old-provider",
            "billing_proof": "conflict", "billing_confirmed_charged": True,
        }]}
        await db.commit()
    await _older_than_page(batch_env)
    row = (await eb.list_batches(*args))["batches"][-1]
    assert row["id"] == first["id"] and row["status"] == "completed"
    assert row["needs_reconciliation"] and action(row, "video", "B")["receipt"]["history_billing_conflict"]
    assert not (await eb.quote_experiment(*args))["can_confirm"]
    polled = []

    async def refund(self, task, count):
        polled.append(task)
        return dict(code=0, data=[dict(id=task, status="failed", refunded=True)])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", refund)
    clean = await eb.resume_batch(*args, first["id"], execute_inline=False)
    assert polled == ["old-provider"] and len(calls) == 1
    assert clean["status"] == "completed" and not clean["needs_reconciliation"]
    assert clean["settled_cny"] == done["settled_cny"] and clean["conservation_ok"]
