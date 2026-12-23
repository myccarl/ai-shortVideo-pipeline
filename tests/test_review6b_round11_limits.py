"""Guard 6b purchase ceilings against fractional-cent spend and stale estimates."""
import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from config.settings import get_settings
from db.models import ConversationState, ExperimentBatch, UsageCharge, WebProject, Workspace
from services.accounts import usage
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import fail_at, ids
from tests.test_web_api import web_env  # noqa: F401


def _body(quote, maximum):
    return dict(
        request_id="fractional-budget",
        maximum_cny=maximum,
        **{k: quote[k] for k in ("quote_id", "input_hash", "rule_version", "rate_version")},
    )


async def _spent(sf, project_history):
    async with sf() as db:
        return await usage._spent(db, "default") + project_history


async def _batch_counts(sf):
    async with sf() as db:
        batches = (await db.execute(select(func.count()).select_from(ExperimentBatch))).scalar_one()
        charges = (await db.execute(select(func.count()).select_from(UsageCharge).filter_by(
            kind="experiment_batch"
        ))).scalar_one()
        return batches, charges


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["project", "workspace"])
@pytest.mark.parametrize("mode", ["confirm", "resume"])
@pytest.mark.parametrize("other", ["0.0100", "0.0101", "0.0141", "0.0151"])
async def test_fractional_balance_at_quote_and_locked_admission(batch_env, monkeypatch, scope, mode, other):
    """The exact fit buys once. All shortages, even 0.0001, leave the ledger intact."""
    sf, client, base = batch_env["sf"], batch_env["client"], batch_env["base"]
    cap = Decimal("3.71")
    if scope == "project":
        monkeypatch.setattr(get_settings(), "project_budget_cny", float(cap))
    else:
        async with sf() as db:
            (await db.get(Workspace, "default")).monthly_budget_cny = cap
            await db.commit()

    if mode == "resume":
        first = await fail_at(batch_env, "B", "video")
        assert first["status"] == "partial_failed"
        required = Decimal(str(first["released_cny"]))
        assert required == Decimal("2.92")
        body = {"batch_id": first["id"]}
    else:
        # A client can legitimately have a quote issued before the other job settled.
        initial = (await client.post(base + "/quote", json={})).json()
        assert initial["affordable"]
        required = Decimal(str(initial["total_limit_cny"]))
        assert required == Decimal("3.43")
        body = _body(initial, 3.43)

    history = Decimal(0)
    if scope == "project":
        history = Decimal(other)
        async with sf() as db:
            owner = await db.get(WebProject, batch_env["project_id"])
            owner.status = "completed"
            db.add(ConversationState(
                conversation_id=owner.conversation_id,
                payload={"completed_review": {"spent_cny": float(history), "final_version": 1}},
            ))
            await db.commit()
    else:
        await usage.reserve("ecom", "other-job", 0.02, workspace_id="default")
        await usage.settle("ecom", "other-job", float(other))

    before = await _spent(sf, history)
    authorized = cap - before >= required
    expected_balance = 0.01 * int((cap - before) * 100)
    async with sf() as db:
        owner = await db.get(WebProject, batch_env["project_id"])
        shown = (await eb.budget.funds(db, owner))[f"{scope}_remaining_cny"]
        assert shown == pytest.approx(expected_balance)
        assert Decimal(str(shown)) <= cap - before
    if mode == "confirm":
        current = (await client.post(base + "/quote", json={})).json()
        assert current["affordable"] is authorized
        assert current[f"{scope}_remaining_cny"] == shown

    submitted = []
    original = eb.FakeSceneProvider.submit

    def track(*args, **kwargs):
        submitted.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", track)
    counts = await _batch_counts(sf)
    response = await client.post(base + "/" + mode, json=body)
    if response.status_code == 200:
        bid = response.json()["id"]
        pending = eb._batch_workers.get(bid)
        if pending:
            await asyncio.wait_for(pending, timeout=60)
    after = await _spent(sf, history)
    assert after <= cap
    if authorized:
        assert response.status_code == 200 and len(submitted) == 1
        assert after == cap
        assert await _batch_counts(sf) == (1, 1)
        async with sf() as db:
            assert (await db.get(ExperimentBatch, bid)).status == "completed"
    else:
        assert response.status_code == 402 and not submitted
        assert after == before and await _batch_counts(sf) == counts
        if scope == "workspace" and mode == "confirm":
            # A sub-cent shortage must not read as "¥3.43 left, ¥3.43 needed".
            detail = response.json()["detail"]
            assert f"已用 ¥{before:.4f}" in detail
            assert f"剩 ¥{cap - before:.4f}" in detail


@pytest.mark.asyncio
@pytest.mark.parametrize("maximum", [3.42, 3.4249, 3.425, 3.4299, 3.435])
async def test_user_maximum_never_rounded_up(batch_env, maximum):
    sf, client, base = batch_env["sf"], batch_env["client"], batch_env["base"]
    quote = await eb.quote_experiment(*ids(batch_env))
    response = await client.post(base + "/confirm", json=_body(quote, maximum))
    if maximum < quote["total_limit_cny"]:
        assert response.status_code == 402
        assert await _batch_counts(sf) == (0, 0)
        assert await _spent(sf, 0) == Decimal("0.27")
        return
    assert response.status_code == 200
    bid = response.json()["id"]
    pending = eb._batch_workers.get(bid)
    if pending:
        await asyncio.wait_for(pending, timeout=60)
    async with sf() as db:
        batch = await db.get(ExperimentBatch, bid)
        assert batch.status == "completed"
        assert batch.settled_cny == batch.confirmed_cny == Decimal("3.43") <= Decimal(str(maximum))
