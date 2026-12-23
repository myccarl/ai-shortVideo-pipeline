"""Offline round 6 checks. Use private output and disposable local DB only."""
from datetime import timedelta
from decimal import Decimal
import errno
import os
from pathlib import Path

import pytest

from db.models import ExperimentBatch, UsageCharge, Workspace
from scripts import experiment_batch_demo as demo
from services.accounts import usage
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import ids, action
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_review6b_round5 import with_registered_video
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("fallback", [False, True])
async def test_rollback_preserves_foreign_after_last_stat(batch_env, monkeypatch, fallback):
    folder = batch_env["out_dir"] / "CUPR6CLEAN"
    dest = folder / "f1.png"
    data = b"other process output"
    link = os.link
    unlink = Path.unlink
    swapped = []

    def align(src, target, *args, **kwargs):
        if Path(target) == folder / "f2.png":
            Path(target).write_bytes(b"conflict")
        if fallback and Path(target) == dest:
            raise OSError(errno.EXDEV, "cross-volume copy fallback")
        return link(src, target, *args, **kwargs)

    def last_window(path, *args, **kwargs):
        if path == dest and not swapped:
            incoming = folder / "incoming"
            incoming.write_bytes(data)
            os.replace(incoming, path)
            assert path.read_bytes() == data
            swapped.append(True)
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "link", align)
        m.setattr(Path, "unlink", last_window)
        with pytest.raises(SystemExit):
            await demo.seed(folder.name)
    print("R6 rollback", fallback, "swapped", swapped, "survived", dest.exists())
    assert not swapped or (dest.exists() and dest.read_bytes() == data)


async def test_blank_timeout_message_is_still_a_failed_poll(batch_env, monkeypatch):
    async def poll(*args):
        raise TimeoutError()

    b = await with_registered_video(batch_env, monkeypatch)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    held = await eb.resume_batch(*ids(batch_env), b["id"])
    assert action(held, "video", "B")["state"] == "unknown"
    await eb.recover()
    after = (await eb.list_batches(*ids(batch_env)))["batches"][0]
    v = action(after, "video", "B")
    print("R6 timeout", repr(v["receipt"].get("provider_poll_error")), v["state"],
          held["unverified_cny"], after["unverified_cny"])
    assert v["state"] == "unknown" and after["unverified_cny"] == 2.42


async def test_retry_cannot_reuse_previous_provider_identity(batch_env, monkeypatch):
    tasks, polls = [], []
    submit = eb.FakeSceneProvider.submit

    def record(self, payload, key):
        reply = submit(self, payload, key)
        tasks.append(reply["data"]["id"])
        return reply

    async def query(self, tid, count):
        polls.append(tid)
        # A delayed copy of the first response, addressed ONLY to the first task.
        return {"code": 0, "data": [{"id": tasks[0], "status": "not_submitted"}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", record)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", query)
    b = await missing_video_receipt(batch_env, monkeypatch)
    register = eb._register_asset

    async def interrupt(db, pid, path, kind, mime):
        if path.name.startswith("vid-"):
            raise OSError("lost after second acceptance")
        return await register(db, pid, path, kind, mime)

    with monkeypatch.context() as m:
        m.setattr(eb, "_register_asset", interrupt)
        second = await eb.resume_batch(*ids(batch_env), b["id"])
    assert len(tasks) == 2 and action(second, "video", "B")["state"] == "unknown"
    end = await eb.resume_batch(*ids(batch_env), b["id"])
    print("R6 attempts", tasks, polls, end["status"], end["unverified_cny"])
    assert len(tasks) == 2 and tasks[0] != tasks[1] and end["unverified_cny"] == 2.42


@pytest.mark.parametrize("evidence", [{"charged": False}, {"refunded": True}])
async def test_unbilled_success_must_not_be_booked_at_full_price(batch_env, monkeypatch, evidence):
    async def poll(self, tid, count):
        return {"code": 0, "data": [{"id": tid, "status": "succeeded", **evidence}]}

    b = await with_registered_video(batch_env, monkeypatch)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    end = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(end, "video", "B")
    print("R6 succeeded", evidence, v["state"], v["settled_cny"], end["settled_cny"])
    assert v["state"] == "unknown" or v["settled_cny"] == 0


async def test_quota_denial_must_not_erase_already_charged_evidence(batch_env, monkeypatch):
    await check_poll_rollback(batch_env, monkeypatch, "default")


async def check_poll_rollback(batch_env, monkeypatch, ws):
    calls = []
    first = True
    submit = eb.FakeSceneProvider.submit

    def count(*args, **kwargs):
        calls.append(1)
        return submit(*args, **kwargs)

    async def poll(self, tid, count):
        nonlocal first
        item = {"status": "failed", "charged": True} if first else {"status": "not_submitted"}
        first = False
        return {"code": 0, "data": [{"id": tid, **item}]}

    def fail_a(stage, bid, key, meta):
        if stage == "before_submit" and meta["kind"] == "voice" and meta["owner"] == "A":
            raise RuntimeError("A local preflight failure")

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", count)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    eb.set_fault_hook(fail_a)
    try:
        b = await missing_video_receipt(batch_env, monkeypatch)
    finally:
        eb.set_fault_hook(None)
    async with batch_env["sf"]() as db:
        (await db.get(Workspace, ws)).monthly_budget_cny = Decimal("3.00")
        await db.commit()
    with pytest.raises(usage.QuotaExceeded):
        await eb.resume_batch(*ids(batch_env), b["id"])
    assert not first and len(calls) == 1
    async with batch_env["sf"]() as db:
        (await db.get(Workspace, ws)).monthly_budget_cny = Decimal("100")
        await db.commit()
    end = await eb.resume_batch(*ids(batch_env), b["id"])
    print("R6 poll charged then quota rejection", len(calls), end["status"], end["unverified_cny"])
    assert len(calls) == 1 and end["unverified_cny"] == 2.42

async def test_settled_current_charge_is_not_unverified_for_a_previous_period(batch_env, monkeypatch):
    async def poll(self, tid, count):
        return {"code": 0, "data": [{"id": tid, "status": "processing"}]}

    def fail_a(stage, bid, key, meta):
        if stage == "before_submit" and meta["kind"] == "voice" and meta["owner"] == "A":
            raise RuntimeError("A unstarted")

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    eb.set_fault_hook(fail_a)
    try:
        b = await missing_video_receipt(batch_env, monkeypatch)
    finally:
        eb.set_fault_hook(None)
    async with batch_env["sf"]() as db:
        model = await db.get(ExperimentBatch, b["id"])
        old = await db.get(UsageCharge, model.usage_charge_id)
        old.created_at = usage.month_start() - timedelta(days=1)
        old_id = old.id
        await db.commit()
    r = await eb.resume_batch(*ids(batch_env), b["id"])
    assert r["unverified_cny"] == 2.42
    assert action(r, "video", "B")["receipt"]["billing_charge_id"] == old_id
    new_id = action(r, "voice", "A")["receipt"]["billing_charge_id"]
    assert new_id != old_id
    async with batch_env["sf"]() as db:
        a = await db.get(UsageCharge, new_id)
        old = await db.get(UsageCharge, old_id)
        print("R6 charge states", old.amount_cny, old.status, a.amount_cny, a.status)
        assert old.status == "unverified" and a.amount_cny == Decimal("0.26")
        assert a.status == "settled"


@pytest.mark.pg
async def test_pg_refusal_cannot_discard_charged_receipt(monkeypatch, tmp_path):
    """A quota denial for A must preserve the charged response for B."""
    import os
    from urllib.parse import urlparse
    from uuid import uuid4

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from config.settings import get_settings
    from db import connection
    from services.accounts import context

    url = os.environ.get("DATABASE_URL", "")
    parsed = urlparse(url)
    if parsed.scheme != "postgresql+asyncpg" or os.environ.get("REVIEW_ISOLATED") != "1":
        pytest.skip("requires disposable local PostgreSQL and REVIEW_ISOLATED=1")
    assert parsed.hostname in {"127.0.0.1", "localhost", "::1"} and parsed.port not in (55432, None)
    assert parsed.path.strip("/") not in {"postgres", "myaivideos", "template0", "template1", ""}
    assert os.environ["WEB_FAKE_PIPELINE"] == "1"
    ws = "rr6b_" + uuid4().hex[:8]
    pid = "CUP6" + uuid4().hex[:8].upper()
    engine = create_async_engine(url)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(connection, "get_session_factory", lambda: sf)
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("DEMO_WORKSPACE_ID", ws)
    cfg = get_settings()
    monkeypatch.setattr(cfg, "output_dir", tmp_path)
    for name in ("scene_graph_workspaces", "scene_render_workspaces", "scene_studio_workspaces", "experiment_workspaces"):
        monkeypatch.setattr(cfg, name, ws)
    monkeypatch.setattr(cfg, "project_budget_cny", 100.0)
    token = context.set_current(context.Principal(workspace_id=ws, user_id="offline", username="offline", is_admin=True))
    try:
        seed = await demo.seed(pid)
        env = dict(project_id=pid, exp_id=seed["experiment_id"], sf=sf, ws=ws)
        print("R6 real PG poll conflict", ws, pid)
        await check_poll_rollback(env, monkeypatch, ws)
    finally:
        eb.set_fault_hook(None)
        context.reset_current(token)
        await engine.dispose()


async def test_private_link_count_does_not_identify_shared_destination(batch_env, monkeypatch):
    """An unrelated hard link keeps nlink>=2 even after the original destination is replaced."""
    folder = batch_env["out_dir"] / "CUP6B6MULTI"
    dest = folder / "f1.png"
    backup = folder / "snapshot"
    data = b"unrelated writer"
    link, lstat = os.link, Path.lstat
    events = []

    def on_link(src, target, *args, **kwargs):
        if Path(target) == folder / "f2.png":
            Path(target).write_bytes(b"conflict")
            link(dest, backup)
            events.append("backup")
        return link(src, target, *args, **kwargs)

    def replace_after_lstat(path, *args, **kwargs):
        st = lstat(path, *args, **kwargs)
        if path == dest and events == ["backup"]:
            incoming = folder / "incoming"
            incoming.write_bytes(data)
            os.replace(incoming, dest)
            events.append("replaced")
            print("R6 other link retained", backup.stat().st_nlink)
        return st

    with monkeypatch.context() as m:
        m.setattr(os, "link", on_link)
        m.setattr(Path, "lstat", replace_after_lstat)
        with pytest.raises(SystemExit):
            await demo.seed(folder.name)
    print("R6 backup test", events, dest.exists())
    assert "replaced" not in events or (dest.exists() and dest.read_bytes() == data)
