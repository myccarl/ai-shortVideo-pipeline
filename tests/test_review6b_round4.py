"""Phase 6b independent fourth review. Use only isolated fake-model fixtures."""
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
import errno
import os
import shutil

import pytest
from sqlalchemy import select

from db.models import WebAsset, ExperimentBatch, SceneOrder, UsageCharge, Workspace
from scripts import experiment_batch_demo as demo
from services.accounts import usage
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import ids, submit, action
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def rollover_retry(env, ws, monkeypatch, tight):
    calls = []
    original = eb.FakeSceneProvider.submit

    def counted(*args, **kwargs):
        calls.append("submit")
        return original(*args, **kwargs)

    async def confirmed_unsent(self, task_id, count):
        return {"code": 0, "data": [{"id": task_id, "status": "not_submitted", "outputs": []}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", counted)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", confirmed_unsent)
    b = await missing_video_receipt(env, monkeypatch)
    assert len(calls) == 1
    async with env["sf"]() as db:
        model = await db.get(ExperimentBatch, b["id"])
        charge = await db.get(UsageCharge, model.usage_charge_id)
        charge.created_at = usage.month_start() - timedelta(days=1)
        await db.flush()
        prior_earned = model.settled_cny
        expected_delta = model.released_cny + model.unverified_cny
        before = await usage._spent(db, ws)
        cap = before + (model.released_cny if tight else Decimal("100"))
        (await db.get(Workspace, ws)).monthly_budget_cny = cap
        await db.commit()
    try:
        result = await eb.resume_batch(*ids(env), b["id"])
    except usage.QuotaExceeded:
        assert tight and len(calls) == 1
        return
    async with env["sf"]() as db:
        after = await usage._spent(db, ws)
        rows = (await db.execute(select(UsageCharge).filter_by(ref_id=b["id"]))).scalars().all()
        print("R4 retry month", ws, "cap", cap, "spent", before, after, "expected delta", expected_delta,
              "submits", len(calls), result["status"], [(x.status, float(x.amount_cny)) for x in rows])
        if tight:
            assert len(calls) == 1, "current month cannot cover the new provider submission"
        else:
            assert after - before == expected_delta
            assert sum(r.amount_cny for r in rows if r.created_at.replace(tzinfo=usage.month_start().tzinfo) < usage.month_start()) == prior_earned


@pytest.mark.parametrize("tight", [True, False])
async def test_new_submission_uses_new_month_budget(batch_env, monkeypatch, tight):
    await rollover_retry(batch_env, "default", monkeypatch, tight)


async def test_startup_does_not_override_nonterminal_poll(batch_env, monkeypatch):
    def interrupt(*args, **kwargs):
        raise TimeoutError("interrupted after media registration")

    async def processing(self, task_id, count):
        return {"code": 0, "data": [{"id": task_id, "status": "processing", "outputs": []}]}

    with monkeypatch.context() as m:
        m.setattr(eb, "_apply_video_media_to_docs", interrupt)
        b = await submit(batch_env)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", processing)
    verified = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(verified, "video", "B")
    assert v["state"] == "unknown" and v["receipt"]["provider_poll_status"] == "processing"
    await eb.recover()
    latest = (await eb.list_batches(*ids(batch_env)))["batches"][0]
    vid = action(latest, "video", "B")
    print("R4 pending poll", v["state"], verified["unverified_cny"], "after restart",
          vid["state"], latest["unverified_cny"], vid["receipt"].get("provider_poll_status"))
    assert vid["state"] == "unknown"
    assert latest["unverified_cny"] == verified["unverified_cny"]


async def test_rollback_preserves_concurrent_replacement(batch_env, monkeypatch):
    folder = batch_env["out_dir"] / "CUP4REPLACE"
    foreign = folder / "f1.png"
    data = b"not part of this demo"
    link = os.link
    swapped = []

    def replace_after_link(source, dest, *args, **kwargs):
        link(source, dest, *args, **kwargs)
        if Path(dest) == foreign:
            new = folder / "incoming"
            new.write_bytes(data)
            os.replace(new, dest)
            swapped.append(True)
            (folder / "f2.png").write_bytes(b"second writer")

    monkeypatch.setattr(os, "link", replace_after_link)
    with pytest.raises(SystemExit):
        await demo.seed(folder.name)
    assert swapped and (folder / "f2.png").read_bytes() == b"second writer"
    print("R4 replacement preserved", foreign.exists())
    assert foreign.exists() and foreign.read_bytes() == data


async def test_failed_fallback_copy_leaves_no_partial(batch_env, monkeypatch):
    folder = batch_env["out_dir"] / "CUP4NOSPACE"
    dest = folder / "f1.png"
    link = os.link
    copy = shutil.copyfileobj
    interrupted = []

    def no_link(src, dst, *args, **kwargs):
        if Path(dst) == dest:
            raise OSError(errno.EXDEV, "link unsupported")
        return link(src, dst, *args, **kwargs)

    def no_space(src, dst, *args, **kwargs):
        if getattr(dst, "name", "") == str(dest):
            dst.write(src.read(5))
            interrupted.append(True)
            raise OSError(errno.ENOSPC, "insufficient storage")
        return copy(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "link", no_link)
    monkeypatch.setattr(shutil, "copyfileobj", no_space)
    with pytest.raises((OSError, SystemExit)):
        await demo.seed(folder.name)
    assert interrupted
    print("R4 partial copy bytes", dest.stat().st_size if dest.exists() else 0)
    assert not dest.exists()




@pytest.mark.pg
async def test_round4_pg_new_month_budget(monkeypatch, tmp_path):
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
        print("R4 real PG rollover", ws, pid)
        await rollover_retry(env, ws, monkeypatch, True)
    finally:
        eb.set_fault_hook(None)
        context.reset_current(token)
        await engine.dispose()


async def test_render_uses_duration_selected_by_quote(batch_env):
    from services.generation.fakes import _synthesize_speech_like_tts

    pid = batch_env["project_id"]
    name = batch_env["out_dir"] / pid / "later-six.mp3"
    _synthesize_speech_like_tts(demo.SHOT1_NARRATION, str(name), target_duration_sec=6.0)
    async with batch_env["sf"]() as db:
        first = (await db.execute(select(SceneOrder).filter_by(branch_id=batch_env["branch_r"]))).scalar_one()
        dry = first.outcome["dry_voices"][0]
        assert dry["duration"] == 4.0
        six = WebAsset(id="LATER6DV", project_id=pid, kind="scene_audio", title=name.name,
                       mime_type="audio/mpeg", rel_path=name.relative_to(batch_env["out_dir"]).as_posix())
        db.add(six)
        db.add(SceneOrder(id="LATER6ORD", workspace_id=first.workspace_id, project_id=pid,
                          branch_id=first.branch_id, revision=first.revision, request_id="later6",
                          request_hash="a" * 64, status="completed", quote=first.quote, actions=[],
                          created_at=first.created_at + timedelta(seconds=10),
                          outcome={"settled_cny": 0.01, "dry_voices": [
                              {**dry, "duration": 6.0, "asset_id": six.id, "sha256": eb.store._hash(name)}]}))
        await db.commit()
    q = await eb.quote_experiment(*ids(batch_env))
    for label in "BC":
        assert any(x.get("asset_id") == dry["asset_id"] for x in q["variants"][label]["reused_items"])
    b = await submit(batch_env, q=q)
    print("R4 window", dry["asset_id"], b["status"], b["settled_cny"], b["unverified_cny"],
          [(k, v.get("error", v.get("status"))) for k, v in b["outcome"]["variants"].items()])
    assert b["status"] == "completed"
    for label in "BC":
        used = action(b, "post", label)["receipt"]["dry_voices"]
        assert any(dv["asset_id"] == dry["asset_id"] for dv in used)


@pytest.mark.parametrize("reply", [{"code": 503, "data": {}}, {"code": 0, "data": {}}])
async def test_submit_without_acceptance_never_settles_video(batch_env, monkeypatch, reply):
    def incomplete(self, payload, key):
        return reply

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", incomplete)
    b = await submit(batch_env)
    v = action(b, "video", "B")
    print("R4 incomplete submission", reply["code"], v["state"], v["settled_cny"],
          v["receipt"].get("provider_task_id"), b["outcome"]["variants"]["B"].get("status"))
    assert v["state"] != "done"
    assert b["outcome"]["variants"]["B"].get("status") != "completed"


async def test_local_encoder_failure_before_submit_remains_retryable(batch_env, monkeypatch):
    calls = []
    submit_video = eb.FakeSceneProvider.submit

    def count(*args, **kwargs):
        calls.append("submit")
        return submit_video(*args, **kwargs)

    def fail_local(*args, **kwargs):
        raise OSError("local encoder failed before any provider call")

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", count)
    with monkeypatch.context() as m:
        m.setattr(eb, "_make_offline_video", fail_local)
        first = await submit(batch_env)
    assert not calls
    await eb.recover()
    resumed = await eb.resume_batch(*ids(batch_env), first["id"])
    print("R4 encoder failure", first["status"], first["unverified_cny"], "after resume",
          resumed["status"], resumed["unverified_cny"], len(calls))
    assert resumed["status"] == "completed" and len(calls) == 1


@pytest.mark.parametrize("state", ["failed", "cancelled"])
async def test_terminal_without_billing_proof_does_not_blindly_resubmit(batch_env, monkeypatch, state):
    calls = []
    submit_video = eb.FakeSceneProvider.submit

    def count(*args, **kwargs):
        result = submit_video(*args, **kwargs)
        calls.append(result["data"]["id"])
        return result

    async def ambiguous(self, task_id, count):
        return {"code": 0, "data": [{"id": task_id, "status": state, "outputs": []}]}

    def interrupt(*args, **kwargs):
        raise TimeoutError("ack lost after registering media")

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", count)
    with monkeypatch.context() as m:
        m.setattr(eb, "_apply_video_media_to_docs", interrupt)
        first = await submit(batch_env)
    original = action(first, "video", "B")
    assert len(calls) == 1 and original["receipt"]["media"]["asset_id"]
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", ambiguous)
    result = await eb.resume_batch(*ids(batch_env), first["id"])
    latest = action(result, "video", "B")
    print("R4 conflicting", state, "submits", len(calls), "state", latest["state"], "media",
          original["receipt"]["media"]["asset_id"], latest["receipt"]["media"]["asset_id"])
    assert len(calls) == 1, "contradictory receipt and registered media need a billing decision"
