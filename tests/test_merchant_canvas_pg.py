"""C02/C05: exercise 038, separate PG connections and conflicting receipts."""
import asyncio
import hashlib
import multiprocessing
import os
from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from config.settings import get_settings
from db import connection
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from db.models import (
    CommercialEvent, CommercialSource, ConversationState, DeliveryVersion, GraphEdge, GraphNode,
    GraphVersion, UserAccount, WebAsset, WebProject, WebProjectEvent,
)
from services.accounts.context import Principal
from services.merchant import canvas
from tests.test_merchant_brief_pg import _arrange, _write
from tests.test_merchant_canvas import film
from tests.test_merchant_pg import _engine, migrated, shop  # noqa: F401

pytestmark = [pytest.mark.pg, pytest.mark.asyncio]


def _migrate(conn, direction):
    revision = import_module("db.migrations.versions.038_commercial_sources")
    assert revision.down_revision == "037"
    with Operations.context(MigrationContext.configure(conn)):
        getattr(revision, direction)()


def _init(conn):
    tables = (WebProject, WebProjectEvent, WebAsset, ConversationState, GraphNode, GraphEdge, GraphVersion)
    WebProject.metadata.create_all(conn, tables=[t.__table__ for t in tables])
    for direction in ("upgrade", "downgrade", "upgrade"):
        _migrate(conn, direction)


async def test_pg_038_concurrent_users_and_replays(shop, monkeypatch, tmp_path):
    _, engine, client, scope = shop
    url, view = await _arrange(client, engine, scope)
    saved = await client.post(url, json=_write(view))
    assert saved.status_code == 201, saved.text
    ws, oid = scope["workspace_id"], view["order_id"]
    monkeypatch.setattr(get_settings(), "ecom_canvas_workspaces", ws)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path / "private")
    async with engine.begin() as conn:
        await conn.run_sync(_init)
        await conn.execute(UserAccount.__table__.insert().values(
            id="other", workspace_id=ws, username="operator8", password_hash="unused"
        ))
    path = tmp_path / "real.mp4"
    sha = hashlib.sha256(film(path, seconds=15)).hexdigest()
    args = []
    for user in (scope["actor_id"], "other"):
        actor = Principal(ws, user_id=user)
        target = canvas.FileInput(workspace_id=ws, actor_id=user, brief_version=1, expected_revision=2,
                                  grant_id=view["draft"]["existing_grant_id"], parent_version=0)
        checked = await canvas.transfer(actor, oid, target, upload=path, upload_digest=sha)
        args.append((actor, oid, target, canvas.Confirm(request_id="replay-1", preview_hash=checked["preview_hash"]),
                     path, sha))
    # Deliberately use the same request id for two users, plus simultaneous retries.
    results = await asyncio.gather(*(canvas.transfer(*a) for a in args * 2))
    assert {v["version"] for v in results} == {1}
    assert {v["actor_id"] for v in results} == {scope["actor_id"], "other"}
    assert len({v["project_id"] for v in results}) == 1
    pid = results[0]["project_id"]
    async with engine.begin() as conn:
        for table in (CommercialSource, CommercialEvent, DeliveryVersion, WebProject, WebAsset, ConversationState):
            assert await conn.scalar(select(func.count()).select_from(table)) == (2 if table == CommercialEvent else 1)
        with pytest.raises(RuntimeError, match="frozen"):
            await conn.run_sync(_migrate, "downgrade")
    with pytest.raises(IntegrityError):
        async with engine.begin() as conn:
            await conn.execute(delete(WebProject).where(WebProject.id == pid))
    assert (await canvas.project(args[1][0], pid))["media_sha256"] == sha


def _crash_writer(schema, folder, args, committed):
    """Exit in a separate interpreter before or after the real database COMMIT."""
    class Crash(AsyncSession):
        async def commit(self):
            if committed:
                await super().commit()
            os._exit(42)

    async def run():
        cfg = get_settings()
        cfg.data_dir = folder
        cfg.ecom_canvas_workspaces = cfg.merchant_workspaces = args[0].workspace_id
        engine = _engine(schema)
        connection._session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=Crash)
        await canvas.transfer(*args)

    asyncio.run(run())


async def test_pg_restart_before_and_after_commit_reuses_exact_copy(shop, monkeypatch, tmp_path):
    schema, engine, client, scope = shop
    url, view = await _arrange(client, engine, scope)
    assert (await client.post(url, json=_write(view))).status_code == 201
    ws, oid = scope["workspace_id"], view["order_id"]
    folder = tmp_path / "private"
    monkeypatch.setattr(get_settings(), "ecom_canvas_workspaces", ws)
    monkeypatch.setattr(get_settings(), "data_dir", folder)
    async with engine.begin() as conn:
        await conn.run_sync(_init)
    path = tmp_path / "crash.mp4"
    sha = hashlib.sha256(film(path, seconds=15)).hexdigest()
    actor = Principal(ws, user_id=scope["actor_id"])
    target = canvas.FileInput(**scope, brief_version=1, expected_revision=2,
                              grant_id=view["draft"]["existing_grant_id"], parent_version=0)
    checked = await canvas.transfer(actor, oid, target, upload=path, upload_digest=sha)
    confirm = canvas.Confirm(request_id="crash-01", preview_hash=checked["preview_hash"])
    args = (actor, oid, target, confirm, path, sha)
    copies = []
    for committed in (False, True):
        proc = multiprocessing.get_context("spawn").Process(target=_crash_writer, args=(schema, folder, args, committed))
        proc.start()
        try:
            await asyncio.to_thread(proc.join, 45)
            assert proc.exitcode == 42
        finally:
            if proc.is_alive():
                proc.kill()
                proc.join(5)
        receipt = await canvas.receipt(actor, oid, confirm.request_id)
        assert receipt["found"] is committed
        async with engine.connect() as conn:
            for table in (CommercialSource, CommercialEvent, DeliveryVersion, WebProject, WebAsset, ConversationState):
                assert await conn.scalar(select(func.count()).select_from(table)) == int(committed)
        files = [p for p in folder.rglob("*") if p.is_file()]
        assert len(files) == 1 and hashlib.sha256(files[0].read_bytes()).hexdigest() == sha
        copies.append(files[0].stat().st_ino)
    assert copies[0] == copies[1]
    assert (await canvas.transfer(*args))["project_id"] == receipt["project_id"]


async def test_pg_revocation_can_commit_while_copying_and_prevents_binding(shop, monkeypatch, tmp_path):
    import threading
    from fastapi import HTTPException
    from services.merchant import canvas_files

    _, engine, client, scope = shop
    url, view = await _arrange(client, engine, scope)
    assert (await client.post(url, json=_write(view))).status_code == 201
    ws, oid = scope["workspace_id"], view["order_id"]
    monkeypatch.setattr(get_settings(), "ecom_canvas_workspaces", ws)
    folder = tmp_path / "private"
    monkeypatch.setattr(get_settings(), "data_dir", folder)
    async with engine.begin() as conn:
        await conn.run_sync(_init)
    path = tmp_path / "permission.mp4"
    sha = hashlib.sha256(film(path, seconds=15)).hexdigest()
    actor = Principal(ws, user_id=scope["actor_id"])
    gid = view["draft"]["existing_grant_id"]
    target = canvas.FileInput(**scope, brief_version=1, expected_revision=2, grant_id=gid, parent_version=0)
    checked = await canvas.transfer(actor, oid, target, upload=path, upload_digest=sha)
    confirm = canvas.Confirm(request_id="stop-copy", preview_hash=checked["preview_hash"])
    copy = canvas_files._copy_verified
    entered, proceed = threading.Event(), threading.Event()

    def slow(*args):
        copy(*args)
        entered.set()
        assert proceed.wait(30)

    monkeypatch.setattr(canvas_files, "_copy_verified", slow)
    write = asyncio.create_task(canvas.transfer(actor, oid, target, confirm, path, sha))
    try:
        assert await asyncio.to_thread(entered.wait, 30)
        revoke = client.post(url.removesuffix("/briefs") + f"/grants/{gid}/revoke", json={
            **scope, "request_id": "stop-use", "expected_revision": 2, "purposes": ["production"], "reason": "停止",
        })
        assert (await asyncio.wait_for(revoke, timeout=10)).status_code == 200
    finally:
        proceed.set()
    with pytest.raises(HTTPException) as err:
        await write
    assert err.value.status_code == 409
    assert not any(p.is_file() for p in folder.rglob("*"))
    async with engine.connect() as conn:
        assert await conn.scalar(select(func.count()).select_from(WebProject)) == 0
    assert not (await canvas.receipt(actor, oid, confirm.request_id))["found"]


async def test_pg_same_final_web_and_file_race_has_one_provenance(shop, monkeypatch, tmp_path):
    """An independent upload and a priced Web job must not both claim the same movie."""
    from fastapi import HTTPException

    from tests.test_canvas_source import make_job
    from tests.test_merchant import FIELDS
    from tests.test_merchant_briefs import _input

    _, engine, client, scope = shop
    url, _ = await _arrange(client, engine, scope)
    updated = await client.patch(url.removesuffix("/briefs"), json=dict(
        **scope, expected_revision=2, request_id="authorize-card", fields=FIELDS,
    ))
    assert updated.status_code == 200
    job_id = "web-cup77"
    grant_id = next(g["id"] for g in updated.json()["grants"] if g["selected"])
    view = (await client.get(url)).json()
    view["draft"].update(path="existing", shots=[], existing_ref=job_id, existing_verified=True,
                         existing_grant_id=grant_id, existing_duration_ms=15000, mode="local_store",
                         cta="欢迎到店", unit="杯", conditions="仅本店", price_type="regular")
    view = (await client.post(url + "/preview", json=_input(view))).json()
    assert (await client.post(url, json=_write(view))).status_code == 201
    monkeypatch.setattr(get_settings(), "ecom_canvas_workspaces", scope["workspace_id"])
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path / "private")
    async with engine.begin() as conn:
        await conn.run_sync(_init)
    actor = Principal(scope["workspace_id"], user_id=scope["actor_id"])
    path = make_job(tmp_path, job_id, scope["workspace_id"]) / "final_card_test.mp4"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    common = dict(**scope, expected_revision=3, brief_version=1)
    # Even preflighting the independent upload now fails once its Web
    # rendition is known. Simulate an older valid preview acquired before
    # the job was published. Both confirmations must recheck at write time.
    staged = tmp_path / "staged"
    path.parent.rename(staged)
    upload = staged / path.name
    file = canvas.FileInput(**common, parent_version=0, grant_id=grant_id)
    checked = await canvas.transfer(actor, view["order_id"], file, upload=upload, upload_digest=digest)
    stale = canvas.Confirm(request_id="cross-source-1", preview_hash=checked["preview_hash"])
    staged.rename(path.parent)
    with pytest.raises(HTTPException) as blocked:
        await canvas.transfer(actor, view["order_id"], file, upload=path, upload_digest=digest)
    assert blocked.value.status_code == 409
    web = canvas.WebInput(**common, job_id=job_id, variant="card")
    fresh = await canvas.transfer(actor, view["order_id"], web)
    valid = canvas.Confirm(request_id="cross-source-0", preview_hash=fresh["preview_hash"])
    calls = [(actor, view["order_id"], web, valid), (actor, view["order_id"], file, stale, path, digest)]
    results = await asyncio.gather(*(canvas.transfer(*args) for args in calls * 3), return_exceptions=True)
    rejects = [r for r in results if isinstance(r, HTTPException)]
    successes = [r for r in results if isinstance(r, dict)]
    assert len(rejects) == 3 and all(r.status_code == 409 for r in rejects)
    assert len(successes) == 3 and len({r["project_id"] for r in successes}) == 1
    assert all(isinstance(r, dict) and r["job_id"] == job_id for r in results[::2])
    async with engine.connect() as conn:
        for model in (CommercialSource, CommercialEvent, DeliveryVersion, WebProject):
            assert await conn.scalar(select(func.count()).select_from(model)) == 1
