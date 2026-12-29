"""7a. Exercise the migrated schema and separate API processes against disposable PG."""
from __future__ import annotations

import asyncio
import multiprocessing
import os
from importlib import import_module
from urllib.parse import unquote, urlparse
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from sqlalchemy import func, inspect, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from config.settings import get_settings
from db import connection
from db.models import CommercialOrder, MerchantProfile, MerchantRequest, UserAccount, Workspace
from services.accounts import context

pytestmark = [pytest.mark.pg, pytest.mark.asyncio]
ROOT = "/api/v1/web"
ORDERS = ROOT + "/commercial/orders"
TABLES = {"merchant_profiles", "commercial_orders", "asset_grants", "merchant_requests"}


def _engine(schema):
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://") or os.environ.get("REVIEW_ISOLATED") != "1":
        pytest.skip("needs isolated PostgreSQL")
    db = urlparse(url)
    assert os.environ.get("WEB_FAKE_PIPELINE") == "1"
    assert db.hostname in {"127.0.0.1", "localhost", "::1"} and db.port not in {None, 55432}
    assert not db.query and not db.fragment
    assert unquote(db.path).strip("/") not in {"", "postgres", "myaivideos", "template0", "template1"}
    return create_async_engine(url, connect_args={"server_settings": {
        "search_path": schema, "application_name": schema,
    }})


def _client(scope, lose_reply=False):
    from api.merchant_api import router
    from api.web_api import require_web_auth

    async def actor():
        token = context.set_current(context.Principal(
            workspace_id=scope["workspace_id"], user_id=scope["actor_id"]
        ))
        try:
            yield context.current()
        finally:
            context.reset_current(token)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_web_auth] = actor

    async def serve(request, receive, send):
        async def transmit(message):
            if lose_reply and message["type"] == "http.response.start" and 200 <= message["status"] < 300:
                os._exit(42)  # No headers or body reach the caller.
            await send(message)

        await app(request, receive, transmit)

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=serve), base_url="http://localhost")


def _worker(schema, method, url, body, pipe):
    """A fresh interpreter, pool and event loop per competing writer."""
    async def run():
        engine = _engine(schema)
        connection._session_factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with _client(body, lose_reply=pipe is None) as client:
                result = await client.request(method, url, json=body)
                if pipe is None:
                    pytest.fail(f"Expected crash before sending response, got {result.status_code} {result.text}")
                pipe.send((result.status_code, result.json()))
        finally:
            await engine.dispose()

    asyncio.run(run())


def _migrate(conn, direction):
    revision = import_module("db.migrations.versions.036_merchant_intake")
    assert revision.down_revision == "035"
    with Operations.context(MigrationContext.configure(conn)):
        getattr(revision, direction)()


@pytest_asyncio.fixture
async def migrated(tmp_path, monkeypatch):
    schema = "merchant_" + uuid4().hex
    engine = _engine(schema)
    scope = {"workspace_id": "shop7", "actor_id": "producer"}
    monkeypatch.setenv("MERCHANT_WORKSPACES", scope["workspace_id"])
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(get_settings(), "merchant_workspaces", scope["workspace_id"])
    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(connection, "_session_factory", factory)
    created = False
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema))
            assert await conn.scalar(text("SELECT current_schema()")) == schema
            await conn.run_sync(Workspace.__table__.create)
            await conn.run_sync(UserAccount.__table__.create)
            await conn.execute(Workspace.__table__.insert().values(id="shop7", name="桂花拿铁"))
            await conn.execute(UserAccount.__table__.insert().values(
                id="producer", workspace_id="shop7", username="operator7", password_hash="unused"
            ))
            await conn.run_sync(_migrate, "upgrade")
        created = True
        yield schema, engine, scope
    finally:
        if created:
            async with engine.begin() as conn:
                await conn.execute(DropSchema(schema, cascade=True))
        await engine.dispose()


@pytest_asyncio.fixture
async def shop(migrated):
    schema, engine, scope = migrated
    async with _client(scope) as client:
        yield schema, engine, client, scope


async def _prepare(client, scope):
    saved = await client.patch(ROOT + "/merchant", json={
        **scope, "request_id": "profile-1", "expected_revision": 0,
        "profile": {"name": "咖啡店", "industry": "餐饮", "audience": "附近居民", "tone": "亲切",
                    "cta": "visit", "forbidden": "", "brand_id": "", "asset_scope": ""},
    })
    assert saved.status_code == 200, saved.text
    return {
        **scope, "request_id": "create-01", "expected_revision": saved.json()["revision"],
        "fields": {"assignee_id": scope["actor_id"], "product": "桂花拿铁", "goal": "到店"},
    }


async def test_036_preserves_accounts_and_guards_nonempty_downgrade(migrated):
    schema, engine, scope = migrated

    def tables(db):
        return set(inspect(db).get_table_names(schema=schema))

    async with engine.begin() as conn:
        assert TABLES <= await conn.run_sync(tables)
        await conn.run_sync(_migrate, "downgrade")
        assert not TABLES.intersection(await conn.run_sync(tables))
        await conn.run_sync(_migrate, "upgrade")
        assert await conn.scalar(select(UserAccount.username)) == "operator7"

        await conn.execute(MerchantProfile.__table__.insert().values(
            workspace_id=scope["workspace_id"], profile={"name": "咖啡店"}, revision=1, brand_digest=""
        ))
    async with engine.begin() as conn:
        with pytest.raises(RuntimeError, match="merchant data"):
            await conn.run_sync(_migrate, "downgrade")
        assert TABLES <= await conn.run_sync(tables)
        assert await conn.scalar(select(MerchantProfile.profile)) == {"name": "咖啡店"}


async def _race(schema, engine, method, path, bodies, *, before_unlock=None):
    ctx = multiprocessing.get_context("spawn")
    workers, readers = [], []
    try:
        # Hold a real row lock until BOTH independent writers are demonstrably blocked.
        async with engine.begin() as gate:
            await gate.execute(select(Workspace.id).where(Workspace.id == "shop7").with_for_update())
            for body in bodies:
                reader, writer = ctx.Pipe(duplex=False)
                proc = ctx.Process(target=_worker, args=(schema, method, path, body, writer))
                proc.start()
                writer.close()
                workers.append(proc)
                readers.append(reader)
            async with engine.connect() as monitor:
                async with asyncio.timeout(30):
                    while True:
                        blocked = await monitor.scalar(text("""
                            SELECT count(*) FROM pg_stat_activity
                            WHERE application_name = :tag AND wait_event_type = 'Lock'
                              AND query ILIKE '%workspaces%'
                        """), {"tag": schema})
                        await monitor.rollback()  # Discard this transaction's statistics snapshot.
                        if blocked == len(workers):
                            break
                        assert all(w.is_alive() for w in workers), "writer exited before lock contention"
                        await asyncio.sleep(0.03)
            if before_unlock:
                await before_unlock(gate)

        for proc in workers:
            await asyncio.to_thread(proc.join, 15)
            assert proc.exitcode == 0
        return [reader.recv() for reader in readers]
    finally:
        for reader in readers:
            reader.close()
        for proc in workers:
            if proc.is_alive():
                proc.kill()
                proc.join()


async def test_waiting_replay_and_new_order_both_recheck_workspace_after_suspension(shop):
    schema, engine, client, scope = shop
    body = await _prepare(client, scope)
    original = (await client.post(ORDERS, json=body)).json()
    writes = [body, {**body, "request_id": "create-02"}]

    async def suspend(gate):
        await gate.execute(update(Workspace).where(Workspace.id == scope["workspace_id"]).values(disabled=True))

    replies = await _race(schema, engine, "POST", ORDERS, writes, before_unlock=suspend)
    assert all(code in {401, 404} and original["id"] not in str(data) for code, data in replies), replies
    async with engine.connect() as db:
        assert await db.scalar(select(func.count()).select_from(CommercialOrder)) == 1
        assert await db.scalar(select(func.count()).select_from(MerchantRequest)) == 2


async def test_same_request_and_competing_revisions_across_processes(shop):
    schema, engine, client, scope = shop
    body = await _prepare(client, scope)
    created = await _race(schema, engine, "POST", ORDERS, [body, body])
    assert all(code in (200, 201) for code, _ in created), created
    order = created[0][1]
    assert created[1][1] == order
    assert (await client.get(ORDERS)).json()["orders"] == [order]
    path = ORDERS + "/" + order["id"]
    edits = [{**body, "expected_revision": order["revision"], "request_id": f"order-edit-{i}",
              "fields": {**body["fields"], "goal": goal}}
             for i, goal in enumerate(("到店自提", "新品预热"))]
    responses = await _race(schema, engine, "PATCH", path, edits)
    assert sorted(code for code, _ in responses) == [200, 409], responses
    winner = next(data for code, data in responses if code == 200)
    assert winner["revision"] == order["revision"] + 1
    assert (await client.get(path)).json() == winner
    replay = (await client.post(ORDERS, json=body)).json()
    assert replay == {**winner, "receipt": {
        "request_id": body["request_id"], "order_id": order["id"], "revision": order["revision"],
    }}
    assert (await client.get(ORDERS)).json()["orders"] == [winner]


async def test_process_exit_after_commit_before_reply_can_replay_once(shop):
    schema, _, client, scope = shop
    body = await _prepare(client, scope)
    proc = multiprocessing.get_context("spawn").Process(target=_worker, args=(schema, "POST", ORDERS, body, None))
    proc.start()
    try:
        await asyncio.to_thread(proc.join, 30)
        assert proc.exitcode == 42
    finally:
        if proc.is_alive():
            proc.kill()
            proc.join()
    # Prove the commit independently BEFORE replay, so a rollback + fresh insert cannot pass.
    [original] = (await client.get(ORDERS)).json()["orders"]
    assert (await client.post(ORDERS, json=body)).json() == original
    conflict = {**body, "fields": {**body["fields"], "product": "桂花拿铁大杯"}}
    assert (await client.post(ORDERS, json=conflict)).status_code == 409
    assert (await client.get(ORDERS)).json()["orders"] == [original]


async def test_concurrent_revoke_records_once_and_stale_edit_cannot_restore_grant(shop):
    schema, engine, client, scope = shop
    new = await _prepare(client, scope)
    order = (await client.post(ORDERS, json=new)).json()
    path = ORDERS + "/" + order["id"]
    permission = {
        **scope, "request_id": "grant-01", "expected_revision": order["revision"],
        "grant": {
            "kind": "manual", "source_id": "IMG-01", "owner": "门店", "evidence_ref": "DOC-01",
            "expires_on": "2099-01-01", "production": True, "services": [],
            "reviewers": [], "showcase": True,
        },
    }
    before = (await client.post(path + "/grants", json=permission)).json()
    [asset] = before["grants"]
    assert set(asset["effective"]) == {"production", "showcase"}
    revoke = {
        **scope, "request_id": "withdraw-01", "expected_revision": before["revision"],
        "purposes": ["showcase"], "reason": "撤回案例展示",
    }
    endpoint = f"{path}/grants/{asset['id']}/revoke"
    replies = await _race(schema, engine, "POST", endpoint, [revoke, revoke])
    assert all(code == 200 for code, _ in replies), replies
    assert replies[0][1] == replies[1][1]
    stale = {**new, "request_id": "older-edit", "expected_revision": before["revision"]}
    assert (await client.patch(path, json=stale)).status_code == 409
    # Old receipts keep their original identity, but must not restore a revoked permission.
    replay = (await client.post(path + "/grants", json=permission)).json()
    assert replay["receipt"] == {
        "request_id": permission["request_id"], "order_id": order["id"], "revision": before["revision"],
    }
    assert replay["grants"][0]["id"] == asset["id"]
    assert "showcase" not in replay["grants"][0]["effective"]
    after = (await client.get(path)).json()
    assert after["revision"] == before["revision"] + 1
    assert replay == {**after, "receipt": replay["receipt"]}
    [asset] = after["grants"]
    assert asset["revoked"] == ["showcase"] and asset["effective"] == ["production"]
    assert len(asset["withdrawals"]) == 1 and asset["withdrawals"][0]["actor_id"] == scope["actor_id"]


async def test_waiting_grant_rechecks_product_bytes_after_lock(shop):
    from services.ecom import library
    from tests.test_ecom_web import _png

    schema, engine, client, scope = shop
    token = context.set_current(context.Principal(scope["workspace_id"], user_id=scope["actor_id"]))
    try:
        product = library.create_product({"title": "桂花拿铁"}, [("cup.png", _png())])
        photo = library.product_image_path(product["id"], 0)
    finally:
        context.reset_current(token)
    body = await _prepare(client, scope)
    order = (await client.post(ORDERS, json=body)).json()
    path = ORDERS + "/" + order["id"]
    [source] = (await client.get(ROOT + "/merchant")).json()["sources"]
    terms = {
        "kind": "product", "source_id": product["id"], "source_digest": source["digest"],
        "owner": "门店", "evidence_ref": "DOC-02", "expires_on": "2099-01-01", "production": True,
    }
    permission = {**scope, "request_id": "grant-02", "expected_revision": order["revision"], "grant": terms}

    async def replace_photo(_gate):
        # The product ID, name, file name and all metadata stay unchanged.
        photo.write_bytes(_png((190, 120, 70)))

    replies = await _race(schema, engine, "POST", path + "/grants", [permission, permission],
                          before_unlock=replace_photo)
    [changed] = (await client.get(ROOT + "/merchant")).json()["sources"]
    assert changed["digest"] != source["digest"]
    assert [code for code, _ in replies] == [409, 409], replies
    assert (await client.get(path)).json() == order


async def test_concurrent_detach_and_replay_preserve_the_order_and_its_ledger(shop):
    """Concurrent removals commit once and older retries see current withdrawals."""
    schema, engine, client, scope = shop
    new = await _prepare(client, scope)
    new["fields"].update(approver_code="M1", channel="店铺", seconds=15, due_date="2030-01-01",
                         fee_mode="free", rounds=1, budget_cny="0", request_text="保留实拍")
    order = (await client.post(ORDERS, json=new)).json()
    path = ORDERS + "/" + order["id"]
    grant = {**scope, "request_id": "first-img", "expected_revision": 1, "grant": {
        "kind": "manual", "source_id": "IN-USE", "owner": "商家", "evidence_ref": "SIGNED",
        "expires_on": "2099-12-31", "production": True,
    }}
    saved = (await client.post(path + "/grants", json=grant)).json()
    assert saved["status"] == "production"
    mistake = {**scope, "request_id": "extra-img", "expected_revision": 2,
               "grant": {"kind": "manual", "source_id": "NOT-NEEDED"}}
    before = (await client.post(path + "/grants", json=mistake)).json()
    assert before["status"] == "materials"
    used, extra = before["grants"]
    endpoint = f"{path}/grants/{extra['id']}/detach"
    detach = {**scope, "request_id": "detach-extra", "expected_revision": 3}
    replies = await _race(schema, engine, "POST", endpoint, [detach, detach])
    assert [code for code, _ in replies] == [200, 200]
    now = (await client.get(path)).json()
    assert replies[0][1] == replies[1][1] == now
    assert now["revision"] == 4 and now["status"] == "production"
    assert now["grants"][0] == used and not now["grants"][1]["selected"]
    assert len(now["history"]) == 4
    assert (await client.patch(path, json={**new, "expected_revision": 3, "request_id": "old-edit"})).status_code == 409
    revoke = {**scope, "request_id": "stop-use", "expected_revision": 4,
              "purposes": ["production"], "reason": "停止"}
    assert (await client.post(f"{path}/grants/{used['id']}/revoke", json=revoke)).status_code == 200
    current = (await client.get(path)).json()
    assert current["revision"] == 5 and current["status"] == "materials"
    assert not any(g["effective"] for g in current["grants"])
    for target, cmd in ((endpoint, detach), (path + "/grants", mistake), (path + "/grants", grant)):
        replay = (await client.post(target, json=cmd)).json()
        assert replay == {**current, "receipt": {
            "request_id": cmd["request_id"], "order_id": order["id"], "revision": cmd["expected_revision"] + 1,
        }}
    async with engine.connect() as db:
        assert await db.scalar(select(func.count()).select_from(MerchantRequest)) == 6
        selected = (await db.scalar(select(MerchantRequest.snapshot).where(
            MerchantRequest.request_id == "detach-extra")))["selected_grants"]
        assert selected == [used["id"]]
