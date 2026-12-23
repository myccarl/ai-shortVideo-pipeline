"""Stage 6b independent third review. Offline temporary fixtures only."""
import asyncio
from copy import deepcopy
from datetime import timedelta

import pytest
from sqlalchemy import select

from db.models import ExperimentBatch, SceneOrder, UsageCharge, WebProject
from scripts import experiment_batch_demo as demo
from services.accounts import usage
from services.generation import experiment_batch as eb, scene_store as store
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import ids, submit, fail_at, action
from tests.test_review6b_round2 import derive
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def missing_video_receipt(env, monkeypatch):
    old_register = eb._register_asset

    async def interrupt(db, pid, path, kind, mime):
        if path.name.startswith("vid-"):
            raise OSError("offline registration interrupted")
        return await old_register(db, pid, path, kind, mime)

    with monkeypatch.context() as m:
        m.setattr(eb, "_register_asset", interrupt)
        b = await submit(env)
    a = action(b, "video", "B")
    assert a["state"] == "unknown" and a["receipt"].get("provider_task_id")
    return b


async def test_original_provider_poll_signature(batch_env, monkeypatch):
    # Do not replace FakeSceneProvider.poll: poll(task_id, count) requires a count.
    b = await missing_video_receipt(batch_env, monkeypatch)
    check = await eb.resume_batch(*ids(batch_env), b["id"])
    r = action(check, "video", "B")["receipt"]
    print("R3 provider", r.get("provider_task_id"), r.get("provider_poll_error"),
          r.get("provider_poll_status"), check["status"], check["unverified_cny"])
    assert not r.get("provider_poll_error")
    assert r.get("provider_poll_status") in ("succeeded", "completed") or check["status"] == "completed"


async def test_unrelated_provider_result_cannot_trigger_repurchase(batch_env, monkeypatch):
    submitted = []
    old_submit = eb.FakeSceneProvider.submit

    def count(self, payload, key):
        submitted.append(key)
        return old_submit(self, payload, key)

    async def wrong_id(self, task_id, count=1):
        return {"code": 0, "data": [{"id": "unrelated", "status": "failed", "outputs": []}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", count)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", wrong_id)
    b = await missing_video_receipt(batch_env, monkeypatch)
    check = await eb.resume_batch(*ids(batch_env), b["id"])
    print("R3 unrelated failed task", submitted, check["status"], check["unverified_cny"])
    assert len(submitted) == 1
    assert check["unverified_cny"] == b["unverified_cny"]


async def test_cross_month_recovery_releases_unused_hold(batch_env):
    await check_rollover(batch_env, "default")


async def check_rollover(env, ws):
    with pytest.raises(asyncio.CancelledError):
        await fail_at(env, "B", "video", asyncio.CancelledError, "before_submit")
    async with env["sf"]() as db:
        b = (await db.execute(select(ExperimentBatch).filter_by(project_id=env["project_id"]))).scalar_one()
        bid = b.id
        uc = await db.get(UsageCharge, b.usage_charge_id)
        uc.created_at = usage.month_start() - timedelta(days=1)
        await db.commit()
    await eb.recover()
    await eb.recover()
    async with env["sf"]() as db:
        b = await db.get(ExperimentBatch, bid)
        old = (await db.execute(select(UsageCharge).filter_by(ref_id=bid))).scalars().all()
        before = await usage._spent(db, ws)
        held = sum(row.amount_cny for row in old)
        due = b.settled_cny + b.unverified_cny
        released = b.released_cny
        print("R3 prior month interrupted", b.status, due, released, [(x.status, float(x.amount_cny)) for x in old])
    try:
        result = await eb.resume_batch(*ids(env), bid)
    except store.Conflict:
        assert held == due
        return
    async with env["sf"]() as db:
        after = await usage._spent(db, ws)
        charges = (await db.execute(select(UsageCharge).filter_by(ref_id=bid))).scalars().all()
        print("R3 resumed in new month", result["status"], before, after, "expected_delta", released,
              [(x.status, float(x.amount_cny)) for x in charges], result["conservation_ok"])
        assert held == due
        if result["status"] == "completed":
            assert after - before == released


async def test_narrated_baseline_does_not_drop_paid_voice(batch_env):
    b = await submit(batch_env)
    a = b["outcome"]["variants"]["A"]
    voice = action(b, "voice", "A")
    post = action(b, "post", "A")
    assert voice["receipt"]["dry_voice"]["asset_id"] in {d["asset_id"] for d in post["receipt"]["dry_voices"]}
    _, derived = await derive(batch_env, a)
    q = await eb.quote_experiment(*ids(derived))
    minimum = eb.to_cents(voice["settled_cny"]) + eb.to_cents(post["settled_cny"])
    print("R3 A voice and post", voice["settled_cny"], post["settled_cny"], q["history_paid_cny"],
          q["known_history_subtotal_cny"])
    assert eb.to_cents(q["known_history_subtotal_cny"]) >= minimum


async def test_compatible_shorter_dry_voice_still_available(batch_env):
    async with batch_env["sf"]() as db:
        order = (await db.execute(select(SceneOrder).filter_by(branch_id=batch_env["branch_r"]))).scalar_one()
        d = order.outcome["dry_voices"][0]
        wrong = deepcopy(order)
        wrong.id = "LATER"
        wrong.created_at = order.created_at + timedelta(seconds=1)
        wrong.outcome = {"dry_voices": [{**d, "duration": float(d["duration"]) + 2}]}
        assets = {a.id: a for a in await store._assets(db, order.project_id)}
        cache = eb._dry_voice_index([order, wrong], assets)
        voice = eb._find_dry_voice(cache, d["shot_id"], demo.SHOT1_NARRATION, d["voice"], float(d["duration"]))
        print("R3 4s dry voice followed by 6s", bool(voice))
        assert voice and voice["source_order_id"] == order.id


async def test_duplicate_dry_receipts_are_not_three_shots(batch_env):
    async with batch_env["sf"]() as db:
        order = (await db.execute(select(SceneOrder).filter_by(branch_id=batch_env["branch_r"]))).scalar_one()
        dry = order.outcome["dry_voices"]
        order.outcome = {**order.outcome, "dry_voices": [dry[0], dry[1], dry[0]]}
        await db.commit()
    with pytest.raises(SystemExit):
        result = await demo.seed(batch_env["project_id"])
        print("R3 two distinct dry voices reused", result["reused"])


async def test_demo_db_abort_leaves_no_unreferenced_outputs(batch_env, monkeypatch):
    folder = batch_env["out_dir"] / "CUPCOMMIT"
    session_type = type(batch_env["sf"]())
    original = session_type.commit

    async def reject(session):
        if (folder / "R_final.mp4").exists():
            raise RuntimeError("database transaction rejected before commit")
        return await original(session)

    with monkeypatch.context() as m:
        m.setattr(session_type, "commit", reject)
        with pytest.raises((RuntimeError, SystemExit)):
            await demo.seed(folder.name)
    async with batch_env["sf"]() as db:
        assert await db.get(WebProject, folder.name) is None
    files = sorted(f.name for f in folder.glob("*") if f.is_file())
    print("R3 DB rejected commit, project missing, files", len(files))
    assert not files


async def test_demo_cleanup_keeps_unowned_file(batch_env, monkeypatch):
    folder = batch_env["out_dir"] / "CUPOTHER"
    foreign = folder / "note.txt"

    def interrupt(*args, **kwargs):
        foreign.write_text("written by another process after directory creation")
        raise RuntimeError("interrupted late")

    monkeypatch.setattr(eb.comp, "compose_with_audio", interrupt)
    with pytest.raises((RuntimeError, SystemExit)):
        await demo.seed(folder.name)
    print("R3 unowned concurrent file retained", foreign.is_file())
    assert foreign.is_file() and foreign.read_text().startswith("written by another")


async def test_reconcile_post_after_commit_with_lost_ack_and_live_worker(batch_env, monkeypatch):
    from db.models import SceneRevision, WebAsset
    session_type = type(batch_env["sf"]())
    original = session_type.commit
    disconnected = []

    async def lost_commit_response(session):
        revisions = [r for r in getattr(session, "_session", session).identity_map.values()
                     if isinstance(r, SceneRevision) and (r.request_id or "").startswith("batch:")
                     and r.request_id.endswith(":A")]
        await original(session)
        if revisions and not disconnected:
            disconnected.append(revisions[0].request_id)
            raise TimeoutError("database accepted this transaction but the reply was lost")

    with monkeypatch.context() as m:
        m.setattr(session_type, "commit", lost_commit_response)
        first = await submit(batch_env)
    assert disconnected == [f"batch:{first['id']}:A"]
    await eb.recover()
    final = await eb.resume_batch(*ids(batch_env), first["id"])
    async with batch_env["sf"]() as db:
        rev = (await db.execute(select(SceneRevision).filter_by(request_id=disconnected[0]))).scalar_one()
        media = rev.snapshot["final"]
        asset = await db.get(WebAsset, media["asset_id"])
        assert store._hash(batch_env["out_dir"] / asset.rel_path) == media["sha256"]
        print("R3 post commit timeout, durable", rev.revision, media["asset_id"], "before", first["status"],
              "after", final["status"], action(final, "post", "A")["state"], final["unverified_cny"])
        assert action(final, "post", "A")["state"] == "done"
        assert final["outcome"]["variants"]["A"]["asset_id"] == media["asset_id"]


async def test_unverified_receipt_media_requires_file_verification(batch_env, monkeypatch):
    from db.models import WebAsset

    def interrupt(*args, **kwargs):
        raise TimeoutError("cut after persisting video receipt")

    with monkeypatch.context() as m:
        m.setattr(eb, "_apply_video_media_to_docs", interrupt)
        first = await submit(batch_env)
    video = action(first, "video", "B")
    assert video["state"] == "unknown"
    async with batch_env["sf"]() as db:
        asset = await db.get(WebAsset, video["receipt"]["media"]["asset_id"])
        (batch_env["out_dir"] / asset.rel_path).write_bytes(b"corrupt offline sample")

    async def success(self, task_id, count=1):
        return {"code": 0, "data": [{"id": task_id, "status": "succeeded", "outputs": []}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", success)
    try:
        final = await eb.resume_batch(*ids(batch_env), first["id"])
    except store.Conflict:
        return
    a = action(final, "video", "B")
    print("R3 corrupt original media", a["state"], a["settled_cny"], final["status"], final["unverified_cny"])
    if a["state"] == "done":
        async with batch_env["sf"]() as db:
            assets = {x.id: x for x in await store._assets(db, batch_env["project_id"])}
            assert eb._verify_hydrated_media(a["receipt"]["media"], assets)


@pytest.mark.pg
async def test_round3_pg_rollover(monkeypatch, tmp_path):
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
        print("R3 real PG rollover", ws, pid)
        await check_rollover(env, ws)
    finally:
        eb.set_fault_hook(None)
        context.reset_current(token)
        await engine.dispose()
