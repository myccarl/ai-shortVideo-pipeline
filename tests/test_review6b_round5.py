"""Independent 6b round 5 checks. Offline fake generation and private fixtures only."""
import asyncio
import os
from pathlib import Path
from threading import Event

import pytest
from sqlalchemy import select

from db.models import ExperimentBatch
from scripts import experiment_batch_demo as demo
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import ids, action, submit, fail_at
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def with_registered_video(env, monkeypatch):
    def stop(*args, **kwargs):
        raise TimeoutError("lost reply after video registration")

    with monkeypatch.context() as m:
        m.setattr(eb, "_apply_video_media_to_docs", stop)
        b = await submit(env)
    v = action(b, "video", "B")
    assert v["state"] == "unknown" and v["receipt"]["media"]["asset_id"]
    return b


async def test_restart_after_poll_timeout_cannot_infer_billing(batch_env, monkeypatch):
    async def timeout(*args, **kwargs):
        raise TimeoutError("offline receipt lookup timed out")

    b = await with_registered_video(batch_env, monkeypatch)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", timeout)
    r = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(r, "video", "B")
    assert v["state"] == "unknown" and v["receipt"]["provider_poll_error"]
    await eb.recover()
    after = (await eb.list_batches(*ids(batch_env)))["batches"][0]
    v2 = action(after, "video", "B")
    print("R5 poll timeout", v["state"], r["unverified_cny"], v2["state"],
          after["unverified_cny"], v2["receipt"].get("provider_poll_error"))
    assert v2["state"] == "unknown" and after["unverified_cny"] == r["unverified_cny"]


@pytest.mark.parametrize("prior", [False, True])
async def test_not_submitted_cannot_erase_billing_evidence(batch_env, monkeypatch, prior):
    sent = []
    original = eb.FakeSceneProvider.submit
    evidence = [{"status": "not_submitted", "charged": True}]
    if prior:
        evidence = [{"status": "failed", "charged": True}, {"status": "not_submitted"}]

    def record(*args, **kwargs):
        sent.append("submit")
        return original(*args, **kwargs)

    async def poll(self, task_id, count):
        return {"code": 0, "data": [{"id": task_id, **evidence.pop(0)}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", record)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    b = await missing_video_receipt(batch_env, monkeypatch)
    if prior:
        first = await eb.resume_batch(*ids(batch_env), b["id"])
        assert action(first, "video", "B")["receipt"]["billing_confirmed_charged"]
    latest = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(latest, "video", "B")
    print("R5 conflicting billing", prior, len(sent), v["state"], latest["unverified_cny"],
          v["receipt"].get("billing_confirmed_charged"), v["receipt"].get("provider_poll_status"))
    assert len(sent) == 1 and v["state"] == "unknown"


async def test_attempt_one_cannot_authorize_retry_of_attempt_two(batch_env, monkeypatch):
    sent, polled = [], []
    original = eb.FakeSceneProvider.submit

    def record(*args, **kwargs):
        sent.append("submit")
        if len(sent) == 2:
            raise TimeoutError("second submit sent, acknowledgement lost")
        return original(*args, **kwargs)

    async def poll(self, task_id, count):
        polled.append(task_id)
        return {"code": 0, "data": [{"id": task_id, "status": "not_submitted"}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", record)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    b = await missing_video_receipt(batch_env, monkeypatch)
    tid = action(b, "video", "B")["receipt"]["provider_task_id"]
    attempt2 = await eb.resume_batch(*ids(batch_env), b["id"])
    assert len(sent) == 2 and action(attempt2, "video", "B")["state"] == "unknown"
    latest = await eb.resume_batch(*ids(batch_env), b["id"])
    print("R5 attempts", len(sent), "queries of first ID", polled.count(tid), latest["status"])
    assert len(sent) == 2, "no new task ID or evidence for the ambiguous second submission"


async def test_cancel_while_encoding_blocks_future_submission(batch_env, monkeypatch):
    entered, proceed = Event(), Event()
    sent = []
    encode, send = eb._make_offline_video, eb.FakeSceneProvider.submit

    def paused(*args, **kwargs):
        entered.set()
        assert proceed.wait(15)
        return encode(*args, **kwargs)

    def record(*args, **kwargs):
        sent.append("submit")
        return send(*args, **kwargs)

    monkeypatch.setattr(eb, "_make_offline_video", paused)
    monkeypatch.setattr(eb.FakeSceneProvider, "submit", record)
    task = asyncio.create_task(submit(batch_env))
    try:
        assert await asyncio.to_thread(entered.wait, 25)
        async with batch_env["sf"]() as db:
            bid = (await db.execute(select(ExperimentBatch.id))).scalar_one()
        cancel = await eb.cancel_batch(*ids(batch_env), bid)
        assert not sent and cancel["outcome"]["cancel_requested"]
    finally:
        proceed.set()
    latest = await task
    v = action(latest, "video", "B")
    print("R5 cancel during preparation", latest["status"], len(sent), v["state"], latest["settled_cny"])
    assert not sent and not v["settled_cny"]


async def test_cancel_after_unsubmitted_process_loss_is_retryable(batch_env):
    class ProcessGone(BaseException):
        pass

    with pytest.raises(ProcessGone):
        await fail_at(batch_env, "B", "video", ProcessGone, "before_submit")
    async with batch_env["sf"]() as db:
        bid = (await db.execute(select(ExperimentBatch.id))).scalar_one()
    cancelled = await eb.cancel_batch(*ids(batch_env), bid)
    await eb.recover()
    latest = await eb.resume_batch(*ids(batch_env), bid)
    v = action(latest, "video", "B")
    print("R5 cancel after crash", cancelled["status"], latest["status"], v["state"],
          v["receipt"].get("phase"), v["task_id"], latest["unverified_cny"])
    assert latest["status"] == "completed" and v["state"] == "done"


async def test_foreign_replacement_at_rollback_is_not_unlinked(batch_env, monkeypatch):
    folder = batch_env["out_dir"] / "CUPR5CLEAN"
    dest = folder / "f1.png"
    private = b"created by another writer"
    linked, swapped = [], []
    link, lstat = os.link, Path.lstat

    def align(src, target, *args, **kwargs):
        if Path(target) == folder / "f2.png":
            (folder / "f2.png").write_bytes(b"conflict")
            linked.append(True)
        return link(src, target, *args, **kwargs)

    def swap_after_stat(path, *args, **kwargs):
        st = lstat(path, *args, **kwargs)
        if path == dest and linked and not swapped:
            incoming = folder / "incoming"
            incoming.write_bytes(private)
            os.replace(incoming, dest)
            swapped.append(True)
        return st

    with monkeypatch.context() as m:
        m.setattr(os, "link", align)
        m.setattr(Path, "lstat", swap_after_stat)
        with pytest.raises(SystemExit):
            await demo.seed(folder.name)
    print("R5 rollback late replacement", bool(swapped), dest.exists())
    assert swapped and dest.exists() and dest.read_bytes() == private


async def staged_resume(env, ws, monkeypatch, tight):
    from datetime import timedelta
    from decimal import Decimal
    from db.models import UsageCharge, Workspace
    from services.accounts import usage

    sent = []
    original = eb.FakeSceneProvider.submit
    states = ["processing", "not_submitted"]

    def record(*args, **kwargs):
        sent.append("submit")
        return original(*args, **kwargs)

    async def poll(self, task_id, count):
        return {"code": 0, "data": [{"id": task_id, "status": states.pop(0), "outputs": []}]}

    def pause_a(stage, bid, key, meta):
        if stage == "before_submit" and meta["owner"] == "A" and meta["kind"] == "voice":
            raise RuntimeError("A failed locally before submit")

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", record)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    eb.set_fault_hook(pause_a)
    try:
        b = await missing_video_receipt(env, monkeypatch)
    finally:
        eb.set_fault_hook(None)
    assert b["settled_cny"] == 0.25 and b["unverified_cny"] == 2.42
    async with env["sf"]() as db:
        row = await db.get(ExperimentBatch, b["id"])
        old = await db.get(UsageCharge, row.usage_charge_id)
        old.created_at = usage.month_start() - timedelta(days=1)
        (await db.get(Workspace, ws)).monthly_budget_cny = Decimal("3.44" if tight else "100.00")
        await db.commit()
        old_id = old.id
    mid = await eb.resume_batch(*ids(env), b["id"])
    assert mid["outcome"]["variants"]["A"]["status"] == "completed" and len(sent) == 1
    async with env["sf"]() as db:
        spent = await usage._spent(db, ws)
        print("R5 first resume", ws, "old", (await db.get(UsageCharge, old_id)).amount_cny, "current", spent)
        assert spent == Decimal("0.53"), "baseline 0.27 and A 0.26"
    try:
        last = await eb.resume_batch(*ids(env), b["id"])
    except usage.QuotaExceeded:
        assert tight and len(sent) == 1
        return
    async with env["sf"]() as db:
        current = await usage._spent(db, ws)
        old_cost = (await db.get(UsageCharge, old_id)).amount_cny
        print("R5 second resume", ws, "tight", tight, "submits", len(sent), "old", old_cost,
              "current", current, "expected 3.45", last["status"], last["conservation_ok"])
        if tight:
            assert len(sent) == 1, "3.44 is one cent short, must not buy B"
        else:
            assert old_cost == Decimal("0.25") and current == Decimal("3.45")


@pytest.mark.parametrize("tight", [True, False])
async def test_two_resumes_do_not_backdate_current_month_actions(batch_env, monkeypatch, tight):
    await staged_resume(batch_env, "default", monkeypatch, tight)


@pytest.mark.pg
async def test_pg_budget_with_two_resumes(monkeypatch, tmp_path):
    """Verify held and released amounts across month rollover with real PG locks and real rows."""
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
        print("R5 real PG two resumptions", ws, pid)
        await staged_resume(env, ws, monkeypatch, True)
    finally:
        eb.set_fault_hook(None)
        context.reset_current(token)
        await engine.dispose()


async def test_resume_respects_original_dry_id_not_newer_exact_window(batch_env):
    from datetime import timedelta
    import subprocess
    from db.models import SceneOrder, WebAsset

    pid = batch_env["project_id"]
    q = await eb.quote_experiment(*ids(batch_env))
    frozen = next(item for item in q["variants"]["B"]["reused_items"]
                  if item.get("kind") == "dry_voice" and item["shot_id"] == batch_env["shots"]["shot1"])
    b = await fail_at(batch_env, "B", "video")
    assert action(b, "video", "B")["state"] == "failed"
    async with batch_env["sf"]() as db:
        order = (await db.execute(select(SceneOrder).filter_by(branch_id=batch_env["branch_r"]))).scalar_one()
        dry = next(x for x in order.outcome["dry_voices"] if x["shot_id"] == frozen["shot_id"])
        assert frozen["asset_id"] == dry["asset_id"]
        src = batch_env["out_dir"] / (await db.get(WebAsset, dry["asset_id"])).rel_path
        target = src.with_name("same-text-other-take.mp3")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(src), "-af", "volume=0.5",
                        str(target)], check=True)
        sha = eb.store._hash(target)
        assert sha != frozen["sha256"]
        alt = WebAsset(id="NEW4SDRY", project_id=pid, kind="scene_audio", title=target.name,
                       mime_type="audio/mpeg", rel_path=target.relative_to(batch_env["out_dir"]).as_posix())
        db.add(alt)
        db.add(SceneOrder(id="NEW4SORDER", workspace_id=order.workspace_id, project_id=pid,
                          branch_id=order.branch_id, revision=order.revision, request_id="new4s",
                          request_hash="b" * 64, status="completed", quote=order.quote, actions=[],
                          created_at=order.created_at + timedelta(seconds=60),
                          outcome={"settled_cny": 0.01, "dry_voices": [
                              {**dry, "asset_id": alt.id, "sha256": sha}]}))
        await db.commit()
    try:
        latest = await eb.resume_batch(*ids(batch_env), b["id"])
    except eb.store.Conflict:
        unchanged = (await eb.list_batches(*ids(batch_env)))["batches"][0]
        assert unchanged["settled_cny"] == b["settled_cny"]
        return
    used = next(x for x in action(latest, "post", "B")["receipt"]["dry_voices"]
                if x["shot_id"] == frozen["shot_id"])
    print("R5 pinned dry", frozen["asset_id"], frozen["sha256"][:12], "used", used["asset_id"],
          used["sha256"][:12], latest["status"])
    assert used["asset_id"] == frozen["asset_id"] and used["sha256"] == frozen["sha256"]
