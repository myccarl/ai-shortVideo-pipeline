"""Raw monetary authorizations, account balances and Stage 6b purchase boundaries."""
import asyncio
import json
from decimal import Decimal

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from api import account_api
from db.models import ExperimentBatch, UsageCharge
from services.accounts import store, usage
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401


BASE = "/api/v1/web"
ADMIN = BASE + "/admin/workspaces"
HEADERS = {"Content-Type": "application/json"}


def _confirm(quote, request_id, raw_limit):
    body = {k: quote[k] for k in ("quote_id", "input_hash", "rule_version", "rate_version")}
    payload = json.dumps(dict(body, request_id=request_id, maximum_cny="LIMIT"))
    return payload.replace('"LIMIT"', raw_limit)


async def _counts(sf):
    async with sf() as db:
        batches = (await db.execute(select(func.count()).select_from(ExperimentBatch))).scalar_one()
        holds = (await db.execute(select(func.count()).select_from(UsageCharge).filter_by(kind="experiment_batch"))).scalar_one()
        return batches, holds, await usage._spent(db, "default")


@pytest.mark.asyncio
async def test_raw_authorization_never_rounds_or_overflows_and_valid_retry_is_idempotent(batch_env, web_env, monkeypatch):
    app = web_env["app"]
    sf = batch_env["sf"]
    base = batch_env["base"]
    calls = []
    submit = eb.FakeSceneProvider.submit

    def count(*args, **kwargs):
        calls.append(True)
        return submit(*args, **kwargs)

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", count)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                                 base_url="http://testserver") as client:
        q = (await client.post(base + "/quote", json={})).json()
        before = await _counts(sf)
        assert before == (0, 0, Decimal("0.27"))
        for amount in (
            "3.42999999999999994", "342999999999999994e-17", "100000000", "99999999.9999",
            "1e400", "NaN", "Infinity", '"3.43"', "true", "null", '3.42,"maximum_cny":3.43',
        ):
            response = await client.post(base + "/confirm", headers=HEADERS,
                                         content=_confirm(q, "same", amount))
            assert response.status_code == 422, (amount, response.status_code)
            assert not calls and await _counts(sf) == before
        for amount in ("3.4299", "3.425"):
            response = await client.post(base + "/confirm", headers=HEADERS,
                                         content=_confirm(q, "same", amount))
            assert response.status_code == 402
            assert not calls and await _counts(sf) == before

        response = await client.post(base + "/confirm", headers=HEADERS,
                                     content=_confirm(q, "same", "3.4300"))
        assert response.status_code == 200
        bid = response.json()["id"]
        worker = eb._batch_workers.get(bid)
        if worker:
            await asyncio.wait_for(worker, 90)
        for amount, expected in (("3.43", 200), ("3.42999999999999994", 422), ("3.44", 409)):
            r = await client.post(base + "/confirm", headers=HEADERS, content=_confirm(q, "same", amount))
            assert r.status_code == expected
        assert len(calls) == 1 and await _counts(sf) == (1, 1, Decimal("3.70"))


@pytest.mark.asyncio
async def test_account_edits_keep_exact_limits_until_explicit_clear(batch_env, web_env):
    c, sf, base = batch_env["client"], batch_env["sf"], batch_env["base"]
    web_env["app"].include_router(account_api.router)
    url = ADMIN + "/default"
    patch = await c.patch(url, json={"monthly_budget_cny": 3.69, "budget_version": 0})
    assert patch.status_code == 200 and patch.json()["budget_version"] == 1
    # A clear sent before navigation/timeout must not undo a subsequently
    # confirmed cap, even when the admin re-saved exactly the same amount.
    confirmed = await c.patch(url, json={"monthly_budget_cny": 3.69, "budget_version": 1})
    assert confirmed.json()["budget_version"] == 2
    for version in (0, 1):
        late = await c.patch(url, json={"monthly_budget_cny": None, "budget_version": version})
        assert late.status_code == 409
    assert (await c.patch(url, json={"monthly_budget_cny": None})).status_code == 428
    for invalid in (-1, True, "2", 2.0):
        assert (await c.patch(url, json={"monthly_budget_cny": None, "budget_version": invalid})).status_code == 422
    for i, amount in enumerate(("3.699", "3.694", "3.69999999999999999", "true", '"3,69"', "1e400",
                                "1000000.01", '3.69,"monthly_budget_cny":null')):
        payload = '{"name":"test' + str(i) + '","budget_version":2,"monthly_budget_cny":' + amount + '}'
        patch = await c.patch(url, headers=HEADERS, content=payload)
        assert patch.status_code == 422, (amount, patch.status_code)
        create = await c.post(ADMIN, headers=HEADERS, content=payload)
        assert create.status_code == 422, (amount, create.status_code)
        assert (await usage.summary("default"))["budget_cny"] == 3.69
    q = (await c.post(base + "/quote", json={})).json()
    assert not q["affordable"]
    blocked = await c.post(base + "/confirm", headers=HEADERS, content=_confirm(q, "tight", "3.43"))
    assert blocked.status_code == 402 and await _counts(sf) == (0, 0, Decimal("0.27"))
    # Unrelated updates leave the original limit untouched, whereas JSON null clears it.
    assert (await c.patch(url, json={"name": "renamed"})).json()["monthly_budget_cny"] == 3.69
    assert (await c.patch(url, json={"monthly_budget_cny": None, "budget_version": 2})).json()["monthly_budget_cny"] is None
    assert (await c.post(base + "/quote", json={})).json()["workspace_remaining_cny"] is None
    for version, amount in enumerate((0, 0.01, 1000000), start=3):
        assert (await c.patch(url, json={"monthly_budget_cny": amount, "budget_version": version})).json()["monthly_budget_cny"] == amount
    assert (await c.post(ADMIN, json={"name": "bounded", "monthly_budget_cny": 12.34})).status_code == 201


@pytest.mark.asyncio
async def test_fractional_account_snapshot_matches_quote_and_admin(batch_env, web_env):
    c, base = batch_env["client"], batch_env["base"]
    web_env["app"].include_router(account_api.router)
    await store.update_workspace("default", {"monthly_budget_cny": 3.71, "budget_version": 0})
    await usage.reserve("ecom", "r12", 0.02)
    for spent, expected in ((0.0141, 3.42), (0.0101, 3.42), (0.01, 3.43)):
        await usage.settle("ecom", "r12", spent)
        q = (await c.post(base + "/quote", json={})).json()
        assert q["workspace_remaining_cny"] == expected
        for endpoint in (BASE + "/usage", BASE + "/auth/me", ADMIN + "/default/charges"):
            result = (await c.get(endpoint)).json()["usage"]
            assert result["remaining_cny"] == expected, endpoint
        assert q["affordable"] is (expected == 3.43)


def test_direct_service_amount_limits():
    for invalid in (3.699, True, -0.001, "3,69", "NaN", "Infinity", 1000000.01):
        with pytest.raises(store.AccountError):
            store.clean_budget(invalid)

    data = dict(request_id="id", quote_id="a" * 64, input_hash="b" * 64,
                rule_version="rule", rate_version="rate")
    for invalid in (3.42999, Decimal("3.42999999999999994"), 100000000):
        with pytest.raises(ValidationError):
            eb.BatchConfirmRequest(**data, maximum_cny=invalid)
    assert eb.BatchConfirmRequest(**data, maximum_cny=99999999.99).maximum_cny == 99999999.99
