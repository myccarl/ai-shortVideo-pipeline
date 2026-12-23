"""Stage 6b: purchase evidence and reservations under independent writers."""
import asyncio
import os
from copy import deepcopy
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from db import connection
from db.models import Base, ExperimentBatch, ExperimentBatchAction, SceneBranch, SceneRevision, WebAsset, Workspace
from scripts import experiment_batch_demo, scene_compare_demo
from services.accounts import store as accounts, usage
from services.ecom import library
from services.generation import experiment_batch as eb, subjects
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, fail_at, ids, submit
from tests.test_review6b_round2 import derive
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_review6b_round5 import with_registered_video
from tests.test_review6b_round10 import ledger, record_dispatches
from tests.test_review6b_round11_inputs import _image
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def set_cap(env, amount="3.70"):
    async with env["sf"]() as db:
        (await db.get(Workspace, "default")).monthly_budget_cny = Decimal(amount)
        await db.commit()


@pytest.mark.parametrize("first,status,cap", [
    ("not_submitted", "succeeded", "3.70"), ("not_submitted", "completed", "3.70"),
    ("not_submitted", "succeeded", "100"), ("not_submitted", "not_submitted", "3.70"),
    ("failed", "succeeded", "100"), ("cancelled", "completed", "100"),
    ("failed", "failed", "100"), ("cancelled", "cancelled", "100"),
])
async def test_late_delivery_without_price_cannot_authorize_retry(batch_env, monkeypatch, first, status, cap):
    await check_late_delivery(batch_env, monkeypatch, first, status, cap)


@pytest.mark.pg
@pytest.mark.parametrize("first", ["failed", "cancelled"])
async def test_pg_late_delivery_cannot_authorize_retry(pg_batch_env, monkeypatch, first):
    await check_late_delivery(pg_batch_env, monkeypatch, first, "succeeded", "100")


async def check_late_delivery(batch_env, monkeypatch, first, status, cap):
    calls = record_dispatches(monkeypatch)
    b = await missing_video_receipt(batch_env, monkeypatch)
    await set_cap(batch_env, cap)
    key = (*ids(batch_env), b["id"])
    started, release = asyncio.Event(), asyncio.Event()

    async def poll(self, tid, count):
        if not started.is_set():
            started.set()
            await release.wait()
            return dict(code=0, data=[dict(id=tid, status=status)])
        facts = {} if first == "not_submitted" else {"charged": False}
        return dict(code=0, data=[dict(id=tid, status=first, **facts)])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    slow = asyncio.create_task(eb.resume_batch(*key))
    try:
        await asyncio.wait_for(started.wait(), 10)
        with pytest.raises(eb.store.Conflict, match="禁止重买"):
            await asyncio.to_thread(lambda: asyncio.run(eb.resume_batch(*key)))
        assert len(calls) == 1
    finally:
        release.set()
        result = (await asyncio.gather(slow, return_exceptions=True))[0]
    if status == first:
        assert result["status"] == "completed" and len(calls) == 2
        return
    assert isinstance(result, eb.store.Conflict)
    assert not (await eb.quote_experiment(*ids(batch_env)))["can_confirm"]
    with pytest.raises(eb.store.Conflict):
        await eb.resume_batch(*key)
    row, video, child, parent, spent = await ledger(batch_env, b["id"])
    old = video.receipt["attempts"][0]
    assert old["billing_conflict"] and not old["billing_confirmed_charged"]
    assert old["late_receipts"][0] == {"id": calls[0][1], "status": status}
    assert child.actions[0]["receipt"]["attempts"] == [old]
    assert row.status == parent.status == "unverified" and row.unverified_cny == Decimal("2.42")
    assert spent <= Decimal("3.70") and len(calls) == 1


async def test_reverse_delivery_conflict_survives_intermediate_status():
    def reply(status, receipt, **facts):
        return eb._reconcile_provider_poll_response(
            dict(code=0, data=[dict(id="original", status=status, **facts)]), "original", receipt, {},
        )

    _, receipt = reply("succeeded", {})
    _, receipt = reply("processing", receipt)
    for status in ("not_submitted", "failed"):
        result, receipt = reply(status, receipt, charged=False)
        assert result is None and receipt["billing_conflict"]
    result, receipt = reply("not_submitted", receipt, refunded=True)
    assert result == "not_submitted" and receipt["billing_proof"] == "refunded"


@pytest.mark.parametrize("mode", ["concurrent", "already_full", "refunded", "still_free"])
async def test_media_recheck_requires_room_before_poll(batch_env, monkeypatch, mode):
    calls = record_dispatches(monkeypatch)
    b = await with_registered_video(batch_env, monkeypatch)
    await set_cap(batch_env)
    key = (*ids(batch_env), b["id"])
    asset_id = action(b, "video", "B")["receipt"]["media"]["asset_id"]
    async with batch_env["sf"]() as db:
        path = batch_env["out_dir"] / (await db.get(WebAsset, asset_id)).rel_path
    content = path.read_bytes()
    path.write_bytes(b"damaged")
    observed = []

    async def poll(self, tid, count):
        observed.append((await ledger(batch_env, b["id"]))[4])
        if len(observed) == 1:
            facts = {"refunded": True} if mode == "refunded" else {"charged": False}
        else:
            facts = {} if mode == "still_free" else {"charged": True}
            if mode == "concurrent":
                with pytest.raises(usage.QuotaExceeded):
                    await usage.reserve("other", "parallel", 2.92)
        return dict(code=0, data=[dict(id=tid, status="succeeded", **facts)])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    assert (await eb.resume_batch(*key))["unverified_cny"] == 0
    path.write_bytes(content)
    if mode == "already_full":
        await usage.reserve("other", "earlier", 2.92)
        with pytest.raises(usage.QuotaExceeded):
            await eb.resume_batch(*key)
        assert len(observed) == 1
        assert not (await ledger(batch_env, b["id"]))[0].outcome["billing_readers"]
    else:
        result = await eb.resume_batch(*key)
        assert observed[1:] == [Decimal("0.78" if mode == "refunded" else "3.20")]
        if mode == "concurrent":
            assert result["unverified_cny"] == 2.42
            assert action(result, "video", "B")["receipt"]["billing_proof"] == "conflict"
        else:
            assert result["status"] == "completed" and result["unverified_cny"] == 0
            await usage.reserve("other", "safe", 2.42)
    assert (await ledger(batch_env, b["id"]))[4] <= Decimal("3.70") and len(calls) == 1


async def test_durable_receipt_outlives_reader_and_fences_late_writer(batch_env, monkeypatch):
    calls = record_dispatches(monkeypatch)
    b = await with_registered_video(batch_env, monkeypatch)
    await set_cap(batch_env)
    key = (*ids(batch_env), b["id"])
    persisted = asyncio.Event()
    stage = eb._stage_poll_proof
    answers = [{"charged": True}, {"charged": False}, {"refunded": True}]

    async def poll(self, tid, count):
        return dict(code=0, data=[dict(id=tid, status="succeeded", **answers.pop(0))])

    async def notify(*args):
        await stage(*args)
        persisted.set()

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    monkeypatch.setattr(eb, "_stage_poll_proof", notify)
    async with usage.reservation_lock:
        paused = asyncio.create_task(eb.resume_batch(*key))
        await asyncio.wait_for(persisted.wait(), 10)
        fast = await asyncio.to_thread(lambda: asyncio.run(eb.resume_batch(*key)))
        assert fast["unverified_cny"] == 2.42
        async with batch_env["sf"]() as db:
            row = await db.get(ExperimentBatch, b["id"])
            reader, = row.outcome["billing_readers"]
            assert reader["proof"]["charged"] is True
            row.outcome = {**row.outcome, "billing_readers": [{**reader, "until": 0}]}
            await db.commit()
        takeover = await asyncio.to_thread(lambda: asyncio.run(eb.resume_batch(*key)))
        assert takeover["status"] == "unverified" and len(answers) == 1
        with pytest.raises(usage.QuotaExceeded):
            await asyncio.to_thread(lambda: asyncio.run(usage.reserve("other", "parallel", 2.42)))
    with pytest.raises(eb.store.Conflict, match="接管"):
        await paused
    row, video, _, _, spent = await ledger(batch_env, b["id"])
    assert spent == Decimal("3.70") and not row.outcome["billing_readers"]
    assert video.receipt["billing_proof"] == "conflict"
    assert (await eb.resume_batch(*key))["unverified_cny"] == 0
    await usage.reserve("other", "safe", 2.42)
    assert len(calls) == 1


@pytest.mark.parametrize("crash", [False, True])
async def test_debit_before_staging_survives_expiry(batch_env, monkeypatch, crash):
    await check_debit_before_staging(batch_env, monkeypatch, crash)


@pytest.mark.pg
@pytest.mark.parametrize("crash", [False, True])
async def test_pg_debit_before_staging_survives_expiry(pg_batch_env, monkeypatch, crash):
    await check_debit_before_staging(pg_batch_env, monkeypatch, crash)


async def check_debit_before_staging(batch_env, monkeypatch, crash):
    calls = record_dispatches(monkeypatch)
    b = await with_registered_video(batch_env, monkeypatch)
    await set_cap(batch_env)
    key = (*ids(batch_env), b["id"])
    received, release = asyncio.Event(), asyncio.Event()
    original = eb._stage_poll_proof
    answers = [{"charged": True}, {"charged": False}]

    async def poll(self, tid, count):
        return dict(code=0, data=[dict(id=tid, status="succeeded", **answers.pop(0))])

    async def pause(*args):
        if not received.is_set():
            assert args[-1]["data"][0]["charged"]
            received.set()
            await release.wait()
        await original(*args)

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    monkeypatch.setattr(eb, "_stage_poll_proof", pause)
    slow = asyncio.create_task(eb.resume_batch(*key))
    try:
        await asyncio.wait_for(received.wait(), 10)
        if crash:
            slow.cancel()
            with pytest.raises(asyncio.CancelledError):
                await slow
        async with batch_env["sf"]() as db:
            row = await db.get(ExperimentBatch, b["id"])
            reader, = row.outcome["billing_readers"]
            assert "proof" not in reader
            row.outcome = {**row.outcome, "billing_readers": [{**reader, "until": 0}]}
            await db.commit()
        fast = await asyncio.to_thread(lambda: asyncio.run(eb.resume_batch(*key)))
        if crash:
            assert len(answers) == 1 and fast["settled_cny"] == 3.43
        else:
            assert not answers and fast["unverified_cny"] == 2.42
        with pytest.raises(usage.QuotaExceeded):
            await usage.reserve("other", "parallel", 2.42)
    finally:
        release.set()
        result, = await asyncio.gather(slow, return_exceptions=True)
    if not crash:
        assert isinstance(result, eb.store.Conflict)
    row, video, _, _, spent = await ledger(batch_env, b["id"])
    assert video.receipt["billing_ever_charged"] and video.receipt["billing_proof"] == ("charged" if crash else "conflict")
    assert not row.outcome["billing_readers"] and spent == Decimal("3.70")
    assert len(calls) == 1 and not list(batch_env["out_dir"].rglob("poll-*.json"))


async def test_failed_journal_sync_still_stages_debit(batch_env, monkeypatch):
    b = await with_registered_video(batch_env, monkeypatch)
    key = (*ids(batch_env), b["id"])
    staged = eb._stage_poll_proof
    failures = []

    async def poll(self, tid, count):
        return dict(code=0, data=[dict(id=tid, status="succeeded", charged=True)])

    def no_sync(fd):
        failures.append(fd)
        raise OSError("failed to sync receipt")

    async def verify_stage(*args):
        await staged(*args)
        row, *_ = await ledger(batch_env, b["id"])
        reader, = row.outcome["billing_readers"]
        assert reader["proof"]["charged"] is True

    original = eb._write_poll_journal

    def fail_sync(stream, proof):
        with monkeypatch.context() as m:
            m.setattr(eb.os, "fsync", no_sync)
            original(stream, proof)

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    monkeypatch.setattr(eb, "_write_poll_journal", fail_sync)
    monkeypatch.setattr(eb, "_stage_poll_proof", verify_stage)
    result = await eb.resume_batch(*key)
    assert failures and result["settled_cny"] == 3.43


@pytest.mark.parametrize("damage", [b"{", b"", b'{"id":"wrong"}'])
async def test_damaged_poll_journal_cannot_release_hold(batch_env, monkeypatch, damage):
    b = await with_registered_video(batch_env, monkeypatch)
    await set_cap(batch_env)
    key = (*ids(batch_env), b["id"])
    looked_up = []

    async def poll(self, tid, count):
        looked_up.append(tid)
        return dict(code=0, data=[dict(id=tid, status="succeeded", charged=True)])

    async def crash(*args):
        raise asyncio.CancelledError

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    with monkeypatch.context() as m:
        m.setattr(eb, "_stage_poll_proof", crash)
        with pytest.raises(asyncio.CancelledError):
            await eb.resume_batch(*key)
    async with batch_env["sf"]() as db:
        row = await db.get(ExperimentBatch, b["id"])
        reader, = row.outcome["billing_readers"]
        row.outcome = {**row.outcome, "billing_readers": [{**reader, "until": 0}]}
        await db.commit()
    path, = batch_env["out_dir"].rglob("poll-*.json")
    path.write_bytes(damage)
    with pytest.raises(eb.store.Conflict, match="核对凭据"):
        await eb.resume_batch(*key)
    assert len(looked_up) == 1
    with pytest.raises(usage.QuotaExceeded):
        await usage.reserve("other", "parallel", 2.42)


async def legacy_dispute(env):
    b = await submit(env)
    async with env["sf"]() as db:
        row = await db.get(ExperimentBatch, b["id"])
        row.outcome = {k: v for k, v in row.outcome.items() if k != "additional_risk_cny"}
        video = await db.get(ExperimentBatchAction, action(b, "video", "B")["id"])
        video.receipt = {**video.receipt, "attempt_no": 2, "attempts": [
            dict(attempt_no=1, provider_task_id="prior", local_task_id="old", billing_proof="conflict"),
        ]}
        await db.commit()
    return b["id"]


async def assert_recovery_guard(env, bid):
    with pytest.raises(usage.QuotaExceeded, match="额度不够"):
        await usage.reserve("other", "new", 3.43)
    # No server restart needed. The first affordable reservation also
    # commits the projection; subsequent recovery cannot charge it twice.
    await usage.reserve("other", "small", 1.28)
    assert (await ledger(env, bid))[4] == Decimal("7.40")
    for _ in range(2):
        await eb.recover()
        assert (await ledger(env, bid))[4] == Decimal("7.40")
        with pytest.raises(usage.QuotaExceeded, match="额度不够"):
            await usage.reserve("other", "new", 3.43)


async def test_prior_dispute_blocks_new_money_until_projected(batch_env):
    bid = await legacy_dispute(batch_env)
    await set_cap(batch_env, "7.40")
    await assert_recovery_guard(batch_env, bid)


@pytest.mark.parametrize("mode", ["unreferenced", "offcut", "independent", "legacy"])
async def test_whole_scene_purchase_ignores_unrelated_catalogue_changes(batch_env, monkeypatch, request, mode):
    # Use the offline 5e seed with a native whole opening and an independent S2.
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{batch_env['out_dir']}/whole.db")
    monkeypatch.setenv("DEMO_WORKSPACE_ID", "default")
    request.addfinalizer(eb.get_settings.cache_clear)
    pid = "CUPR13WHOLE"
    seed = await scene_compare_demo.seed_demo(pid)
    product = library.create_product({"title": "非整场商品", "price": "55"}, _image("blue"))["id"]
    version = subjects.snapshots([product])[0]["version"]
    async with batch_env["sf"]() as db:
        branch = await db.get(SceneBranch, seed["branch_b_id"])
        doc = deepcopy((await db.get(SceneRevision, (branch.id, branch.head))).snapshot)
        first = doc["scenes"][0]["members"][0]
        doc["subjects"][product] = version
        if mode in ("offcut", "independent"):
            shot = doc["shots"][doc["scenes"][1]["members"][0]]
            if mode == "offcut":
                shot = doc["shots"]["extra"] = deepcopy(shot)
                shot["clip_no"] = 4
                doc["scenes"].append(dict(id="extra", members=["extra"], whole=None, included=False, name="未入片"))
            shot["refs"] = [product]
            eb.sg._take(shot)["subjects"] = {product: version}
        rev, _ = await eb.store._stage_revision(
            db, branch, eb.store.CreateBranch(request_id="extra-product"), doc, "fixture")
        await db.commit()
    _, env = await derive({**batch_env, "project_id": pid, "shots": {"shot1": first}},
                          {"branch_id": branch.id, "branch_revision": rev.revision})
    calls = record_dispatches(monkeypatch)
    original = await fail_at(env, "B", "post")
    paid = action(original, "video", "B")
    assert paid["state"] == "done" and paid["action_key"].startswith("vid_whole:")
    if mode == "legacy":
        async with env["sf"]() as db:
            batch = await db.get(ExperimentBatch, original["id"])
            quote = deepcopy(batch.quote_snapshot)
            spec = quote["variants"]["B"]
            spec.pop("whole_subject_ids")
            snapshot = (await db.get(SceneRevision, (spec["branch_id"], spec["branch_revision"]))).snapshot
            scene = snapshot["scenes"][0]
            old_hash = eb.fingerprint({
                "members": scene["members"], "subjects": doc["subjects"],
                "visuals": [snapshot["shots"][k]["visual"] for k in scene["members"]],
            })
            old_key = f"vid_whole:{scene['id']}:{old_hash[:16]}"
            spec["action_keys"] = [k.replace(paid["action_key"], old_key) for k in spec["action_keys"]]
            for item in quote["actions"]:
                if item["action_key"] in (paid["action_key"], "rev:" + paid["action_key"]):
                    item["action_key"] = item["action_key"].replace(paid["action_key"], old_key)
                    if item["kind"] == "review":
                        item["payload"]["review_of"] = old_key
            for row in (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=batch.id))).scalars():
                row.action_key = row.action_key.replace(paid["action_key"], old_key)
            batch.quote_snapshot = quote
            await db.commit()
    library.update_product(product, {}, images=_image("red"))
    q = await eb.quote_experiment(*ids(env))
    assert paid["action_key"] in q["variants"]["B"]["action_keys"]
    assert not q["can_confirm"] and original["id"] in str(q["blockers"])
    with pytest.raises(eb.store.Conflict):
        await submit(env, "duplicate", q)
    if mode in ("unreferenced", "legacy"):
        resumed = await eb.resume_batch(*ids(env), original["id"])
        assert resumed["status"] == "completed"
    assert len(calls) == 1


async def test_paid_default_hold_cannot_bypass_timeout(monkeypatch):
    async def timeout(_):
        raise TimeoutError("workspace row busy")

    monkeypatch.setattr(usage, "_with_db", timeout)
    with pytest.raises(usage.QuotaExceeded) as denied:
        await usage.reserve("other", "timeout", 3.43, workspace_id="default")
    assert isinstance(denied.value.__cause__, TimeoutError)
    await usage.reserve("other", "free", 0, workspace_id="default")


@pytest_asyncio.fixture
async def pg_batch_env(web_env, monkeypatch, tmp_path):
    url = os.getenv("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        pytest.skip("needs PostgreSQL")
    schema = f"review_{uuid4().hex}"
    # The other poller uses a separate event loop; never share loop-bound connections.
    engine = create_async_engine(url, poolclass=NullPool, execution_options={"schema_translate_map": {None: schema}})
    sf = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(connection, "get_session_factory", lambda: sf)
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(eb.get_settings(), "output_dir", tmp_path)
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setenv("DEMO_WORKSPACE_ID", "default")
    for field in ("experiment_workspaces", "scene_graph_workspaces", "scene_studio_workspaces", "scene_render_workspaces"):
        monkeypatch.setattr(eb.get_settings(), field, "default")
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema))
            await conn.run_sync(Base.metadata.create_all)
        pid = "CUP6BR13"
        seed = await experiment_batch_demo.seed(pid)
        yield dict(project_id=pid, exp_id=seed["experiment_id"], sf=sf, out_dir=tmp_path)
    finally:
        async with engine.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True, if_exists=True))
        await engine.dispose()


@pytest.mark.pg
async def test_pg_busy_upgrade_fails_closed(pg_batch_env, monkeypatch):
    env = pg_batch_env
    bid = await legacy_dispute(env)
    await set_cap(env, "7.40")
    async with env["sf"]() as blocker:
        await blocker.execute(select(ExperimentBatch).filter_by(id=bid).with_for_update())
        await asyncio.wait_for(eb.recover(), timeout=5)
        with pytest.raises(usage.QuotaExceeded, match="历史计费争议"):
            await asyncio.wait_for(usage.reserve("other", "busy", 3.43), timeout=3)
        # The workspace row itself may block before require_projected_risk.
        await blocker.execute(select(Workspace).filter_by(id="default").with_for_update())
        monkeypatch.setattr(usage, "DB_TIMEOUT_SEC", 0.4)
        with pytest.raises(usage.QuotaExceeded) as denied:
            await asyncio.wait_for(usage.reserve("other", "timeout", 3.43), timeout=3)
        assert isinstance(denied.value.__cause__, TimeoutError)
        assert (await ledger(env, bid))[4] == Decimal("3.70")
    await assert_recovery_guard(env, bid)


@pytest.mark.pg
async def test_pg_budget_edit_competes_with_delayed_clear(pg_batch_env):
    await set_cap(pg_batch_env, "3.70")
    version = (await accounts.get_workspace("default"))["budget_version"]
    stale = {"monthly_budget_cny": None, "budget_version": version}
    await accounts.update_workspace("default", {**stale, "monthly_budget_cny": 3.69})
    with pytest.raises(accounts.BudgetConflict):
        await accounts.update_workspace("default", stale)
    with pytest.raises(usage.QuotaExceeded):
        await usage.reserve("other", "limited", 3.43)
    # Two simultaneous writers starting from the same snapshot get just one success.
    results = await asyncio.gather(*(
        accounts.update_workspace("default", {"budget_version": version + 1, "monthly_budget_cny": limit})
        for limit in (None, 7.40)
    ), return_exceptions=True)
    assert sum(isinstance(r, accounts.BudgetConflict) for r in results) == 1
    winner, = (r for r in results if isinstance(r, dict))
    final = await accounts.get_workspace("default")
    assert final["budget_version"] == winner["budget_version"] == version + 2
    assert final["monthly_budget_cny"] == winner["monthly_budget_cny"]
