"""Additional independent offline regressions against fef5d8c. No network or paid models."""
import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from db.models import ExperimentBatch, SceneOrder, SceneRevision, UsageCharge, WebAsset
from scripts import experiment_batch_demo as demo
from services.accounts import usage
from services.generation import experiment_batch as eb, scene_store as store, experiments as exp
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401
from tests.test_review6b_independent import ids, submit, fail_at, action

pytestmark = pytest.mark.asyncio


async def derive(env, parent):
    pid = env["project_id"]
    sid = env["shots"]["shot1"]
    p = exp.PreviewRequest(
        name="Next experiment", parent_branch_id=parent["branch_id"], parent_revision=parent["branch_revision"],
        platform="douyin", account="offline", traffic_type="organic", window_hours=72, primary_metric="completion_rate",
        variants=[
            exp.VariantSpec(label="A", factor="hook", shot_id=sid, narration="蓝杯冲煮的小秘诀"),
            exp.VariantSpec(label="B", factor="opening_shot", shot_id=sid, visual="俯拍白色咖啡滤纸"),
            exp.VariantSpec(label="C", factor="bgm", bgm=exp.BgmSpec(filename="chill_warm_pad.mp3",
                            in_sec=0.0, volume_ratio=0.18, fade_in_sec=0.5, fade_out_sec=0.5)),
        ],
    )
    preview = await exp.preview(pid, p)
    e = await exp.create(pid, exp.CreateExperimentRequest(
        **p.model_dump(), preview_hash=preview["preview_hash"], request_id="next-1"))
    return preview, {**env, "exp_id": e["id"]}


async def test_new_experiment_traces_batch_orders(batch_env):
    b = await submit(batch_env)
    origin = b["outcome"]["variants"]["B"]
    pre, new = await derive(batch_env, origin)
    q = await eb.quote_experiment(*ids(new))
    baseline = pre["baseline"]
    print("AUDIT traced B", pre["is_simulated"], baseline["source_revision"], baseline["shots"][0]["narration"],
          q["known_history_subtotal_cny"])
    assert pre["is_simulated"] and baseline["final"]["provenance"]["traced"]
    assert baseline["shots"][0]["narration_provenance"]["traced"]
    assert q["known_history_subtotal_cny"] >= action(b, "video", "B")["settled_cny"]


async def test_inherited_music_reaches_actual_mix(batch_env):
    b = await submit(batch_env)
    source = b["outcome"]["variants"]["C"]
    assert source["bgm"]
    pre, child_env = await derive(batch_env, source)
    for v in pre["variants"]:
        if v["label"] in ("A", "B"):
            assert any(x["kind"] == "bgm" for x in v["reused_items"])
    new = await submit(child_env, req_id="next-confirm")
    assert new["status"] == "completed"
    masks = [bool(action(new, "post", l)["receipt"].get("bgm")) for l in ("A", "B", "C")]
    print("AUDIT inherited music applied A B C", masks)
    assert masks == [True, True, True]


async def test_released_actions_close_child_orders(batch_env):
    b = await fail_at(batch_env, "B", "video")
    assert b["status"] == "partial_failed"
    active = []
    async with batch_env["sf"]() as db:
        for a in b["actions"]:
            if a["state"] == "released" and a["order_id"]:
                order = await db.get(SceneOrder, a["order_id"])
                if order.status in ("running", "queued", "pending"):
                    active.append((a["kind"], order.status, a["released_cny"]))
    print("AUDIT released actions with active children", active)
    assert not active


async def test_legacy_scene_selector_does_not_crash_on_batch_child(batch_env):
    b = await submit(batch_env)
    o = b["outcome"]["variants"]["B"]
    branch = o["branch_id"]
    path = f"/api/v1/web/projects/{batch_env['project_id']}/branches/{branch}"
    c = batch_env["client"]
    visible = (await c.get(path + "/renders")).json()["orders"]
    parents = [row for row in visible if row["quote"].get("parent_hold")]
    print("AUDIT completed batch children in legacy history", [row["quote"]["mode"] for row in parents])
    if not parents:
        return
    res = await c.post(path + "/select", json={"request_id": "legacy-try", "revision": o["branch_revision"],
                                              "order_id": parents[0]["order_id"]})
    print("AUDIT legacy select response", res.status_code, res.text[:70])
    assert res.status_code in (200, 404, 409, 422)
    assert res.status_code == 200 or res.json()["detail"] != "'scene_id'"


async def test_failed_resume_checks_lost_reused_video_before_submitting(batch_env):
    b = await fail_at(batch_env, "B", "video")
    original = action(b, "video", "B")
    assert original["state"] == "failed"
    (batch_env["out_dir"] / batch_env["project_id"] / "s1_2.mp4").unlink()
    called = []
    def hook(event, bid, key, meta):
        if event == "before_submit":
            called.append(key)
    eb.set_fault_hook(hook)
    try:
        result = await eb.resume_batch(*ids(batch_env), b["id"])
    except (store.Conflict, ValueError):
        assert not called
        return
    finally:
        eb.set_fault_hook(None)
    print("AUDIT resume missing shot 2", result["status"], called,
          action(result, "video", "B")["settled_cny"], result["unverified_cny"])
    assert not called


async def test_resume_funds_reserved_in_current_month(batch_env):
    await _check_month(batch_env)


async def _check_month(batch_env):
    b = await fail_at(batch_env, "B", "video")
    assert b["status"] == "partial_failed"
    async with batch_env["sf"]() as db:
        uc = await db.get(UsageCharge, b["usage_charge_id"])
        uc.created_at = usage.month_start() - timedelta(days=2)
        await db.commit()
        before = await usage._spent(db, batch_env.get("ws", "default"))
    try:
        result = await eb.resume_batch(*ids(batch_env), b["id"])
    except store.Conflict:
        return
    async with batch_env["sf"]() as db:
        after = await usage._spent(db, batch_env.get("ws", "default"))
        print("AUDIT month rollover spent before, after, delta expected", before, after,
              b["released_cny"], result["status"])
        if result["status"] == "completed":
            assert after - before == Decimal(str(b["released_cny"]))


async def test_pre_submit_worker_crash_can_retry_unsubmitted(batch_env):
    with pytest.raises(asyncio.CancelledError):
        await fail_at(batch_env, "B", "video", asyncio.CancelledError, "before_submit")
    await eb.recover()
    async with batch_env["sf"]() as db:
        b = (await db.execute(select(ExperimentBatch))).scalar_one()
        bid = b.id
    result = await eb.resume_batch(*ids(batch_env), bid)
    v = action(result, "video", "B")
    print("AUDIT before submit crash after resume", result["status"], v["task_id"], v["unverified_cny"])
    assert result["status"] == "completed" and v["state"] == "done"


async def test_recover_post_after_revision_commit(batch_env, monkeypatch):
    class ProcessGone(BaseException):
        pass

    session_type = type(batch_env['sf']())
    original_commit = session_type.commit

    async def exit_after_write(session):
        renders = [r for r in getattr(session, "_session", session).identity_map.values() if isinstance(r, SceneRevision)
                   and (r.request_id or "").startswith("batch:") and r.request_id.endswith(":A")]
        await original_commit(session)
        if renders:
            raise ProcessGone()

    with monkeypatch.context() as m:
        m.setattr(session_type, "commit", exit_after_write)
        with pytest.raises(ProcessGone):
            await submit(batch_env)
    await eb.recover()
    await eb.recover()
    async with batch_env["sf"]() as db:
        b = (await db.execute(select(ExperimentBatch))).scalar_one()
        rev = (await db.execute(select(SceneRevision).filter_by(request_id=f"batch:{b.id}:A"))).scalar_one()
        final = rev.snapshot["final"]
        asset = await db.get(WebAsset, final["asset_id"])
        assert store._hash(batch_env["out_dir"] / asset.rel_path) == final["sha256"]
        a = b.outcome["variants"]["A"]
        print("AUDIT post persistence gap", rev.revision, final["asset_id"], b.status, a["status"], b.unverified_cny)
        assert a["status"] == "completed" and a["asset_id"] == final["asset_id"]


async def test_demo_protects_all_existing_outputs(batch_env):
    folder = batch_env["out_dir"] / "CUPSAFE2"
    folder.mkdir()
    original = b"pre-existing user contents"
    for name in ("captions.srt", "speech.wav"):
        (folder / name).write_bytes(original)
    try:
        await demo.seed(folder.name)
    except SystemExit:
        pass
    overwritten = [name for name in ("captions.srt", "speech.wav") if (folder / name).read_bytes() != original]
    print("AUDIT demo overwritten", overwritten)
    assert not overwritten


async def test_demo_detects_changed_source(batch_env):
    path = batch_env["out_dir"] / batch_env["project_id"] / "dry_voice_2.mp3"
    path.write_bytes(b"damaged audio")
    with pytest.raises(SystemExit):
        result = await demo.seed(batch_env["project_id"])
        print("AUDIT corrupt dry audio still reused", result["reused"])


async def test_scene_budget_recheck_keeps_non_batch_spend(batch_env, monkeypatch):
    await _check_shared_budget(batch_env, monkeypatch)


async def _check_shared_budget(batch_env, monkeypatch):
    from config.settings import get_settings
    from db.models import ConversationState, WebProject
    from services.generation import take_budget
    pid = batch_env["project_id"]
    monkeypatch.setattr(get_settings(), "project_budget_cny", 7.0)
    review = dict(spent_cny=3.00, final_version=1, enriched_clips=[
        dict(duration_sec=4, scene_summary="蓝杯", narration_segment="杯子", versions=[])])
    async with batch_env["sf"]() as db:
        proj = await db.get(WebProject, pid)
        proj.status = "completed"
        db.add(ConversationState(conversation_id=proj.conversation_id, payload={"completed_review": review}))
        await db.commit()
    args = (pid, review, 0, "regenerate", "", 1, 0)
    stale = await take_budget.quote(*args)
    assert stale["affordable"]
    # A concurrent batch from another process commits between taking the plan and entering the reserve transaction.
    paid = await submit(batch_env)
    assert paid["status"] == "completed"
    live = await take_budget.quote(*args)
    assert not live["affordable"]
    try:
        await take_budget.reserve(proj, stale, "buy-after-batch", "a" * 64, stale["total_cny"])
    except (usage.QuotaExceeded, take_budget.Changed):
        return
    async with batch_env["sf"]() as db:
        actual = await eb.budget.funds(db, await db.get(WebProject, pid))
    print("AUDIT 4c stale plan", live["spent_cny"], stale["total_cny"],
          actual["history_cny"], actual["reserved_cny"], "cap", 7)
    assert actual["history_cny"] + actual["reserved_cny"] <= 7


async def test_recorded_task_can_reconcile_original_provider_submission(batch_env, monkeypatch):
    submitted = []
    checked = []
    original = eb.FakeSceneProvider.submit

    def submit_spy(self, *args, **kwargs):
        response = original(self, *args, **kwargs)
        submitted.append(response["data"]["id"])
        return response

    async def poll_spy(self, task_id, *args, **kwargs):
        checked.append(task_id)
        return {"code": 0, "data": [{"id": task_id, "status": "failed", "outputs": []}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", submit_spy)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll_spy)
    original_register = eb._register_asset

    async def break_once(db, pid, path, kind, mime):
        if path.name.startswith("vid-"):
            raise OSError("process lost acknowledgement during asset registration")
        return await original_register(db, pid, path, kind, mime)

    with monkeypatch.context() as m:
        m.setattr(eb, "_register_asset", break_once)
        b = await submit(batch_env)
    assert len(submitted) == 1
    v = action(b, "video", "B")
    assert v["state"] == "unknown"
    again = await eb.resume_batch(*ids(batch_env), b["id"])
    print("AUDIT provider id vs recorded, poll, status", submitted, v["task_id"], checked, again["status"])
    assert submitted[0] in checked or again["status"] != "unverified"


async def test_demo_rolls_back_media_on_late_failure(batch_env, monkeypatch):
    folder = batch_env["out_dir"] / "CUPLATE"
    def stop(*args, **kwargs):
        raise RuntimeError("offline composition interrupted")
    from services.generation import scene_composition as comp
    monkeypatch.setattr(comp, "compose_with_audio", stop)
    try:
        await demo.seed(folder.name)
    except (RuntimeError, SystemExit):
        pass
    files = sorted(p.name for p in folder.glob("*") if p.is_file())
    print("AUDIT demo late failure remaining files", len(files))
    assert not files


async def test_dry_index_does_not_hide_compatible_older_voice(batch_env):
    from copy import deepcopy
    async with batch_env["sf"]() as db:
        order = (await db.execute(select(SceneOrder).filter_by(branch_id=batch_env["branch_r"]))).scalar_one()
        d = order.outcome["dry_voices"][0]
        wrong = deepcopy(order)
        wrong.id = "NEWER"
        wrong.created_at = order.created_at + timedelta(seconds=2)
        wrong.outcome = {"dry_voices": [{**d, "voice_version": "other-version"}]}
        assets = {a.id: a for a in await store._assets(db, order.project_id)}
        cache = eb._dry_voice_index([order, wrong], assets)
        voice = eb._find_dry_voice(cache, d["shot_id"], demo.SHOT1_NARRATION, d["voice"], float(d["duration"]))
        print("AUDIT existing compatible dry voice returned", bool(voice))
        assert voice and voice["source_order_id"] == order.id


@pytest.mark.pg
@pytest.mark.parametrize("scenario", ["month", "cross_version"])
async def test_round2_postgres_quota(scenario, monkeypatch, tmp_path):
    """Repeat the two quota interleavings with real PG locks and real rows."""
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
        print("AUDIT PG", scenario, ws, pid)
        if scenario == "month":
            await _check_month(env)
        else:
            await _check_shared_budget(env, monkeypatch)
    finally:
        eb.set_fault_hook(None)
        context.reset_current(token)
        await engine.dispose()
