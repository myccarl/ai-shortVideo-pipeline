"""B02/B04. The same workspace lock fences intake, brief approval and withdrawal."""
from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select, update

from db.models import AssetGrant, BriefVersion, CommercialOrder, MerchantProfile
from tests.test_merchant import FIELDS, TERMS
from tests.test_merchant_briefs import _input, _write
from tests.test_merchant_pg import ORDERS, _prepare, _race, migrated, shop  # noqa: F401

pytestmark = [pytest.mark.pg, pytest.mark.asyncio]


def _migrate(conn, direction):
    module = import_module("db.migrations.versions.037_merchant_briefs")
    assert module.down_revision == "036"
    with Operations.context(MigrationContext.configure(conn)):
        getattr(module, direction)()


async def _arrange(client, engine, scope):
    body = await _prepare(client, scope)
    body["fields"] = {**FIELDS, "price_cny": ""}
    order = (await client.post(ORDERS, json=body)).json()
    path = ORDERS + "/" + order["id"]
    grant = (await client.post(path + "/grants", json={
        **scope, "expected_revision": 1, "request_id": "scope-01", "grant": TERMS,
    })).json()["grants"][0]
    async with engine.begin() as conn:
        await conn.run_sync(_migrate, "upgrade")
        await conn.run_sync(_migrate, "downgrade")
        await conn.run_sync(_migrate, "upgrade")
        assert await conn.scalar(select(CommercialOrder.revision)) == 2
        assert await conn.scalar(select(AssetGrant.id)) == grant["id"]
    url = path + "/briefs"
    v = (await client.get(url)).json()
    draft = dict(path="existing", shots=[], existing_ref="READY-01", existing_grant_id=grant["id"],
                 existing_duration_ms=15000, existing_verified=True)
    preview = (await client.post(url + "/preview", json=_input(v, draft))).json()
    assert preview["can_confirm"]
    return url, preview


async def test_identical_confirmation_race_then_cancel_competes_with_revision(shop):
    schema, engine, client, scope = shop
    url, p = await _arrange(client, engine, scope)
    confirm = _write(p)
    results = await _race(schema, engine, "POST", url, [confirm, confirm])
    assert [code for code, _ in results] == [201, 201]
    a, b = (data for _, data in results)
    assert a == b and a["version"] == 1 and a["status"] == "confirmed"
    cancel = _write(a, "cancel")
    a["draft"]["opinions"] = "改片尾"
    edit = _write((await client.post(url + "/preview", json=_input(a))).json(), "save")
    replies = await _race(schema, engine, "POST", url, [edit, cancel])
    assert sorted(code for code, _ in replies) == [201, 409]
    live = (await client.get(url)).json()
    assert live["version"] == 2 and live["status"] in {"draft", "cancelled"}
    assert (await client.post(url, json=confirm)).json()["receipt"]["version"] == 1
    async with engine.begin() as conn:
        with pytest.raises(RuntimeError, match="brief versions"):
            await conn.run_sync(_migrate, "downgrade")
        assert await conn.scalar(select(func.count()).select_from(BriefVersion)) == 2


async def test_approval_waiting_for_profile_update_must_recheck_under_lock(shop):
    schema, engine, client, scope = shop
    url, p = await _arrange(client, engine, scope)

    async def mutate(gate):
        await gate.execute(update(MerchantProfile).values(revision=2))
    replies = await _race(schema, engine, "POST", url, [_write(p), _write(p)], before_unlock=mutate)
    assert [code for code, _ in replies] == [409, 409]
    assert (await client.get(url)).json()["version"] == 0
