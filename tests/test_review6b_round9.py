"""Round 9. Independent offline regression cases for interrupted billing and demo publication."""
import asyncio
import errno
import os
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from db.models import Experiment, ExperimentBatchAction, WebAsset, WebProject
from scripts import experiment_batch_demo as demo
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import ids, submit
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_review6b_round5 import with_registered_video
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def video(env, bid):
    async with env["sf"]() as db:
        return (await db.execute(select(ExperimentBatchAction).filter_by(
            batch_id=bid, kind="video", owner_label="B"
        ))).scalar_one()


@pytest.mark.parametrize("scenario", ["charge_first", "free_first", "reversal"])
async def test_r9_authorization_needs_explicit_reversal(batch_env, monkeypatch, scenario):
    tasks, polls = [], []
    send = eb.FakeSceneProvider.submit

    def track(*args, **kwargs):
        response = send(*args, **kwargs)
        tasks.append(response["data"]["id"])
        return response

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", track)
    b = await missing_video_receipt(batch_env, monkeypatch)
    replies = [dict(status="processing", charged=True), dict(status="failed", charged=False)]
    if scenario != "charge_first":
        replies.insert(0, dict(status="processing", charged=False))
    if scenario == "reversal":
        replies[-1] = dict(status="failed", charged=True, refunded=True)

    async def poll(self, task_id, count):
        polls.append(task_id)
        return dict(code=0, data=[dict(id=task_id, **replies[len(polls) - 1])])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    for _ in replies:
        await eb.resume_batch(*ids(batch_env), b["id"])
    assert polls == [tasks[0]] * len(replies)
    row = await video(batch_env, b["id"])
    if scenario == "reversal":
        assert len(tasks) == 2 and tasks[0] != tasks[1]
        assert row.state == "done"
    else:
        assert len(tasks) == 1, "no refund/reversal was received"
        assert row.state == "unknown"
        assert row.unverified_cny == Decimal("2.42")


@pytest.mark.parametrize("answer", ["processing", "invalid", "timeout", "free", "refund_media", "live"])
async def test_r9_preserve_query_evidence_across_recovery(batch_env, monkeypatch, answer):
    b = await with_registered_video(batch_env, monkeypatch)
    bid = b["id"]
    gate, started, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    seen = []
    workers = []

    async def poll(self, tid, count):
        seen.append(tid)
        if len(seen) == 1:
            started.set()
            await asyncio.wait_for(gate.wait(), 10)
        if answer == "timeout":
            raise TimeoutError("poll interrupted")
        if answer == "invalid":
            return dict(code=503, data=[])
        item = dict(id=tid, status="succeeded")
        if answer == "processing":
            item["status"] = "processing"
        elif answer == "refund_media":
            item["refunded"] = True
        else:
            item["charged"] = False
        return dict(code=0, data=[item])

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    pending = asyncio.create_task(eb.resume_batch(*ids(batch_env), bid))
    try:
        await asyncio.wait_for(started.wait(), 5)
        await asyncio.wait_for(eb.recover(), 5)
        if answer == "refund_media":
            row = await video(batch_env, bid)
            async with batch_env["sf"]() as db:
                asset = await db.get(WebAsset, row.receipt["media"]["asset_id"])
                fp = batch_env["out_dir"] / asset.rel_path
                assert fp.is_file()
                fp.write_bytes(b"invalid while poll pending")
        if answer == "live":
            real, entered = eb._execute_batch_actions, asyncio.Event()

            async def hold(*a, **kw):
                entered.set()
                await asyncio.wait_for(release.wait(), 10)
                return await real(*a, **kw)

            monkeypatch.setattr(eb, "_execute_batch_actions", hold)
            await eb.resume_batch(*ids(batch_env), bid, execute_inline=False)
            workers.append(eb._batch_workers[bid])
            await asyncio.wait_for(entered.wait(), 5)
        gate.set()
        try:
            await pending
        except eb.store.Conflict:
            pass  # a stale writer may be fenced, but its exact task evidence must survive
    finally:
        gate.set()
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
        for worker in workers:
            await worker
    row = await video(batch_env, bid)
    assert seen == [row.receipt["provider_task_id"]]
    if answer in ("free", "live"):
        assert row.receipt.get("billing_proof") == "unbilled"
        assert row.settled_cny == 0 and row.released_cny == Decimal("2.42")
    elif answer == "refund_media":
        assert row.receipt.get("billing_proof") == "refunded"
        assert not row.settled_cny and row.state != "done"
    else:
        assert row.state == "unknown"
        assert not row.settled_cny and row.unverified_cny == Decimal("2.42")


async def test_r9_receipt_file_write_rejected_once(batch_env, monkeypatch):
    queries, sent, dropped = [], [], []
    original, publish = eb.FakeSceneProvider.submit, os.replace

    def submit_once(*a, **kw):
        response = original(*a, **kw)
        sent.append(response["data"]["id"])
        return response

    def write(a, b, *args, **kwargs):
        if not dropped and str(b).endswith(".receipt.json"):
            dropped.append(str(b))
            raise OSError(errno.ENOSPC, "one failed sidecar publish")
        return publish(a, b, *args, **kwargs)

    async def poll(self, tid, count):
        queries.append(tid)
        return dict(code=0, data=[dict(id=tid, status="processing")])

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", submit_once)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    monkeypatch.setattr(os, "replace", write)
    b = await submit(batch_env)
    assert dropped and len(sent) == 1
    await eb.recover()
    await eb.resume_batch(*ids(batch_env), b["id"])
    row = await video(batch_env, b["id"])
    assert len(sent) == 1 and row.receipt.get("provider_task_id") == sent[0]
    if row.state == "unknown":
        assert sent[0] in queries


@pytest.mark.parametrize("stage", ["base", "experiment"])
async def test_r9_db_commit_lost_reply_reuse(batch_env, monkeypatch, stage):
    pid = "CUP6R9ACK"
    sf = batch_env["sf"]
    hit = []
    cls = type(sf())
    commit = cls.commit

    async def lose_ack(db):
        await commit(db)
        if not hit:
            async with sf() as reader:
                project = await reader.get(WebProject, pid)
                eid = (await reader.execute(select(Experiment.id).filter_by(project_id=pid))).scalar_one_or_none()
            if project is not None and (stage == "base" and not eid or stage == "experiment" and eid):
                hit.append(eid)
                raise TimeoutError("committed but no acknowledgement")

    with monkeypatch.context() as m:
        m.setattr(cls, "commit", lose_ack)
        try:
            await demo.seed(pid)
        except (TimeoutError, SystemExit):
            pass
    assert len(hit) == 1
    async with sf() as reader:
        if stage == "experiment":
            assert await reader.get(Experiment, hit[0]) is not None
    try:
        retry = await demo.seed(pid)
    except SystemExit as exc:
        pytest.fail(f"retry blocked: {exc}")
    assert retry["experiment_id"]
    if stage == "experiment":
        assert retry["experiment_id"] == hit[0] and retry["reused"]


async def test_r9_bundle_rollback_preserves_other_writer(batch_env, monkeypatch):
    pid = "CUP6R9BUNDLE"
    folder = batch_env["out_dir"] / pid
    folder.mkdir()
    (folder / "f1.png").write_bytes(b"unrelated flat file")
    link = os.link
    injected = []

    def replace(src, dest, *a, **kw):
        r = link(src, dest, *a, **kw)
        f = Path(dest)
        if f.name == "R_final.mp4" and f.parent.parent == folder and f.parent.name.startswith("bundle_"):
            note = f.parent / "note.txt"
            note.write_bytes(b"third party")
            ext = folder / "incoming"
            ext.write_bytes(b"other video")
            os.replace(ext, f)
            injected.extend([f, note])
        return r

    monkeypatch.setattr(os, "link", replace)
    with pytest.raises(SystemExit):
        await demo.seed(pid)
    assert len(injected) == 2
    assert all(f.is_file() for f in injected), "rollback deleted another writer's files"
    assert [f.read_bytes() for f in injected] == [b"other video", b"third party"]
    assert (folder / "f1.png").read_bytes() == b"unrelated flat file"


# Use an independent process so no Python/asyncio lock is shared with the worker.
_PG_PROBE = """
import asyncio, asyncpg, json, os, sys
async def probe():
    bid, ws, kind, mode = sys.argv[1:]
    conn = await asyncpg.connect(os.environ['DATABASE_URL'].replace('+asyncpg', ''), timeout=5)
    try:
        async with conn.transaction():
            action = await conn.fetchrow('SELECT state,receipt FROM experiment_batch_actions '
                'WHERE batch_id=$1 AND workspace_id=$2 AND kind=$3', bid, ws, kind)
            assert action['state']=='submitted' and json.loads(action['receipt'])['local_task_id']
            try:
                raw = await conn.fetchval('SELECT outcome FROM experiment_batches '
                    'WHERE id=$1 AND workspace_id=$2 FOR UPDATE NOWAIT', bid, ws)
            except asyncpg.LockNotAvailableError:
                assert mode=='inflight'
                print('locked')
                return
            assert mode!='inflight'
            state = json.loads(raw)
            if mode=='cancel':
                state['cancel_requested'] = True
            else:
                state['lease']['token'] += 1
            assert await conn.execute('UPDATE experiment_batches SET outcome=$1 WHERE id=$2 AND workspace_id=$3',
                                      json.dumps(state), bid, ws)=='UPDATE 1'
            print(mode)
    finally:
        await conn.close()
asyncio.run(probe())
"""


@pytest.mark.pg
@pytest.mark.parametrize("mode,kind", [
    ("takeover", "voice"), ("takeover", "video"), ("cancel", "voice"), ("cancel", "video"),
    ("inflight", "video"),
])
async def test_r9_pg_dispatch_boundary(tmp_path, monkeypatch, mode, kind):
    import subprocess
    import sys
    from uuid import uuid4
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from config.settings import get_settings
    from db import connection
    from services.accounts import context

    url = os.getenv("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        pytest.skip("requires PostgreSQL")
    ws, pid = "r9_" + uuid4().hex[:10], "R9" + uuid4().hex[:10].upper()
    cfg = get_settings()
    for key in ("scene_graph_workspaces", "scene_studio_workspaces", "scene_render_workspaces", "experiment_workspaces"):
        monkeypatch.setattr(cfg, key, ws)
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("DEMO_WORKSPACE_ID", ws)
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setattr(cfg, "output_dir", tmp_path)
    monkeypatch.setattr(cfg, "project_budget_cny", 100.0)
    engine = create_async_engine(url)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(connection, "get_session_factory", lambda: sf)
    token = context.set_current(context.Principal(workspace_id=ws, user_id="demo6b", username="demo6b", is_admin=True))
    hits, probes, submits = [], [], []
    original = eb.FakeSceneProvider.submit

    def probe(bid):
        child = subprocess.run([sys.executable, "-c", _PG_PROBE, bid, ws, kind, mode],
                               timeout=15, text=True, capture_output=True)
        probes.append((child.returncode, child.stdout.strip(), child.stderr))

    def hook(stage, bid, key, meta):
        if stage == "after_submit_no_receipt" and meta.get("kind") == kind:
            hits.append(bid)
            if mode != "inflight":
                probe(bid)

    def send(*args, **kwargs):
        submits.append(True)
        if mode == "inflight":
            probe(hits[0])
        return original(*args, **kwargs)

    try:
        seed = await demo.seed(pid)
        eb.clear_tts_call_log()
        eb.set_fault_hook(hook)
        monkeypatch.setattr(eb.FakeSceneProvider, "submit", send)
        b = await submit({"project_id": pid, "exp_id": seed["experiment_id"]})
        assert hits == [b["id"]]
        assert probes == [(0, "locked" if mode == "inflight" else mode, "")]
        assert len(submits) == int(mode == "inflight")
        if kind == "voice":
            assert not eb.get_tts_call_log()
        if mode == "inflight":
            assert b["status"] == "completed"
            assert (await video({"sf": sf}, b["id"])).receipt["provider_task_id"]
    finally:
        eb.set_fault_hook(None)
        eb.clear_tts_call_log()
        context.reset_current(token)
        await engine.dispose()
