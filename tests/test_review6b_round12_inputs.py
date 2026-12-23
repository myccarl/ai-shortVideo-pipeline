"""Round 12: last dispatch checks and render identity across tail dependencies."""
import asyncio
import os
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from config.settings import get_settings
from db import connection
from db.models import ExperimentBatch, ExperimentBatchAction, SceneBranch, SceneRevision, Workspace
from scripts import experiment_batch_demo as demo
from services.accounts import context, store as accounts
from services.ecom import library
from services.generation import experiment_batch as eb, experiments, scene_graph as sg, scene_studio, subjects
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import fail_at, ids, submit
from tests.test_review6b_round11_inputs import _bind_product, _image, submitted  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("kind,change", [
    ("video", "image"), ("voice", "image"), ("video", "frame"),
    ("video", "disabled"), ("voice", "disabled"), ("video", "price"), ("voice", "suspending"),
])
async def test_inputs_changed_at_purchase_query(batch_env, submitted, monkeypatch, kind, change):
    """Change one fact after the duplicate query, before it returns to the worker."""
    token = None
    if change == "disabled":
        ws = (await accounts.create_workspace("派发前停用"))["id"]
        for name in ("experiment_workspaces", "scene_graph_workspaces", "scene_studio_workspaces", "scene_render_workspaces"):
            monkeypatch.setattr(get_settings(), name, ws)
        monkeypatch.setenv("DEMO_WORKSPACE_ID", ws)
        seed = await demo.seed("DISPATCH12")
        batch_env.update(seed, exp_id=seed["experiment_id"])
        token = context.set_current(context.Principal(workspace_id=ws, user_id="u", username="u", is_admin=True))
    try:
        pid, _ = await _bind_product(batch_env)
        quote = await eb.quote_experiment(*ids(batch_env))
        key = next(a["action_key"] for a in quote["actions"] if a["kind"] == kind)
        completed = eb._completed_purchases
        hits = []

        async def delay_query(db, owner, experiment, variants, keys, **kwargs):
            result = await completed(db, owner, experiment, variants, keys, **kwargs)
            if keys == {key} and kwargs.get("exclude_batch"):
                hits.append((len(submitted), len(eb.get_tts_call_log())))
                if change == "disabled":
                    await accounts.update_workspace(ws, {"disabled": True})
                elif change == "suspending":
                    async def contested(db, workspace_id):
                        return False

                    monkeypatch.setattr(eb, "lock_workspace_availability", contested)
                elif change == "frame":
                    (batch_env["out_dir"] / batch_env["project_id"] / "f1.png").write_bytes(b"changed")
                elif change == "image":
                    library.update_product(pid, {}, images=_image("red"))
                else:
                    library.update_product(pid, {"price": "128"})
            return result

        monkeypatch.setattr(eb, "_completed_purchases", delay_query)
        result = await submit(batch_env, q=quote)
        assert hits == [(0, int(kind == "video"))]
        assert result["conservation_ok"] and result["unverified_cny"] == result["frozen_cny"] == 0
        if change == "price":
            assert len(submitted) == 1 and result["status"] == "completed" and result["settled_cny"] == 3.43
        else:
            assert (len(submitted), len(eb.get_tts_call_log())) == hits[0]
            failed = next(a for a in result["actions"] if a["action_key"] == key)
            assert failed["state"] == "failed" and failed["receipt"]["phase"] == "pre_submit"
            assert failed["settled_cny"] == 0 and failed["released_cny"] == failed["limit_cny"]
            assert result["settled_cny"] == (0.26 if kind == "video" else 0)
    finally:
        if token is not None:
            context.reset_current(token)


async def _linked_baseline(env, *, hidden=False, linked=True):
    """Stage a previously rendered R with one recorded tail and an optional off-cut shot."""
    k1, k2, k3 = (env["shots"][f"shot{i}"] for i in range(1, 4))
    source = "upstream" if hidden else k1
    pid = library.create_product({"title": "蓝色手冲杯", "price": "99"}, _image("blue"))["id"]
    version = subjects.snapshots([pid])[0]["version"]
    async with env["sf"]() as db:
        branch = await db.get(SceneBranch, env["branch_r"])
        doc = deepcopy((await db.get(SceneRevision, (branch.id, branch.head))).snapshot)
        shots = doc["shots"]
        if hidden:
            shots[source] = deepcopy(shots[k3])
            shots[source]["clip_no"], shots[k2]["clip_no"], shots[k3]["clip_no"] = 2, 3, 4
            doc["scenes"][0]["members"] = [k1]
            doc["scenes"][1:1] = [
                dict(id="offcut", name="未入片", whole=None, members=[source], included=True),
                dict(id="consumer", name="接续", whole=None, members=[k2], included=True),
            ]
            scene_studio.wire(doc, scene_studio.Change(
                request_id="exclude", revision=1, action="disconnect", port="output", source="offcut", target="final",
            ), {})
        doc["subjects"][pid] = version
        shots[source]["refs"] = [pid]
        sg._take(shots[source])["subjects"] = {pid: version}
        if linked:
            shots[k2]["source"] = {"shot": source}
            sg._take(shots[k2]).update(source={"shot": source}, used_source=sg.binding(doc, k2))
        assert sg.cut_ready(doc, sg.analyze(doc, doc["subjects"], set()))
        rev, _ = await eb.store._stage_revision(
            db, branch, eb.store.CreateBranch(request_id="linked"), doc, "linked",
        )
        await db.commit()

    req = experiments.PreviewRequest(
        name="接续依赖", parent_branch_id=env["branch_r"], parent_revision=rev.revision,
        platform="douyin", account="demo-6b", traffic_type="organic", window_hours=72,
        primary_metric="completion_rate",
        variants=[
            experiments.VariantSpec(label="A", factor="hook", shot_id=k1, narration=demo.A_HOOK_NARRATION),
            experiments.VariantSpec(label="B", factor="opening_shot", shot_id=k1, visual=demo.B_OPENING_VISUAL),
            experiments.VariantSpec(label="C", factor="bgm", bgm=experiments.BgmSpec(
                filename=demo.C_BGM_FILENAME, in_sec=0, volume_ratio=0.3, fade_in_sec=0.5, fade_out_sec=0.5,
            )),
        ],
    )
    preview = await experiments.preview(env["project_id"], req)
    create = experiments.CreateExperimentRequest(
        **req.model_dump(), request_id="linked", preview_hash=preview["preview_hash"],
    )
    env["exp_id"] = (await experiments.create(env["project_id"], create))["id"]
    return source, k2, pid


@pytest.mark.parametrize("mode,count,amount", [
    ("product", 4, 11.44), ("missing", 3, 8.77), ("resume", 4, 11.44),
    ("hidden", 3, 8.77), ("hidden_price", 1, 3.43), ("unlinked", 1, 3.43),
])
async def test_chain_purchase_and_publication(batch_env, submitted, mode, count, amount):
    hidden, linked = mode in ("hidden", "hidden_price", "unlinked"), mode != "unlinked"
    parent, child, pid = await _linked_baseline(batch_env, hidden=hidden, linked=linked)
    if mode == "missing":
        (batch_env["out_dir"] / batch_env["project_id"] / "s1_2.mp4").unlink()
    elif mode == "hidden_price":
        library.update_product(pid, {"price": "135"})
    else:
        library.update_product(pid, {}, images=_image("red"))

    q = await eb.quote_experiment(*ids(batch_env))
    assert q["can_confirm"] and q["total_limit_cny"] == amount
    assert all(v["total_seconds"] == 12 for v in q["variants"].values())
    assert all((pid in v["subject_versions"]) == linked for v in q["variants"].values())
    videos = {a["action_key"]: a for a in q["actions"] if a["kind"] == "video"}
    children = [a for a in videos.values() if a["payload"]["shot_id"] == child]
    assert len(videos) == count
    assert [a["consumers"] for a in children] == (
        [] if count == 1 else [["A", "B", "C"]] if hidden else [["A", "C"], ["B"]]
    )
    for a in children:
        dep = a["payload"]["source_tail"]
        for label in a["consumers"]:
            tails = [item for item in q["variants"][label]["reused_items"] if item["kind"] == "tail_source"]
            assert bool(tails) == ("action_key" not in dep)
        if "action_key" in dep:
            upstream = videos[dep["action_key"]]
            assert upstream["seq"] < a["seq"] and upstream["consumers"] == a["consumers"]
        else:
            assert mode == "missing" and dep["asset_id"] and dep["sha256"]

    if mode == "resume":
        first = await fail_at(batch_env, "B", "post")
        assert first["status"] == "partial_failed" and len(submitted) == count
        before = list(submitted)
        result = await eb.resume_batch(*ids(batch_env), first["id"])
        assert submitted == before
    else:
        result = await submit(batch_env, q=q)
    assert result["status"] == "completed" and result["settled_cny"] == amount and result["conservation_ok"]
    assert len(set(submitted)) == len(submitted) == count and len(eb.get_tts_call_log()) == 1
    assert set(result["outcome"]["variants"]) == {"A", "B", "C"}
    async with batch_env["sf"]() as db:
        for label, out in result["outcome"]["variants"].items():
            doc = (await db.get(SceneRevision, (out["branch_id"], out["branch_revision"]))).snapshot
            assert sg.cut_ready(doc, sg.analyze(doc, doc["subjects"], set()))
            if children:
                take = sg._take(doc["shots"][child])
                binding = sg.binding(doc, child)
                assert take["used_source"] == binding and binding["shot"] == parent
                paid = next(a for a in result["actions"] if a["task_id"] == take["render_id"])
                assert label in paid["consumers"]
                assert paid["receipt"]["used_tail"] == {k: binding[k] for k in ("shot", "asset_id", "sha256")}


async def test_legacy_link_key_blocks_new_purchase(batch_env):
    """A paid pre-upgrade child without a published revision cannot be silently bought again."""
    _, child, _ = await _linked_baseline(batch_env)
    failed = await fail_at(batch_env, "B", "post")
    paid = next(a for a in failed["actions"] if a["target_node"] == f"shot:{child}" and a["kind"] == "video")
    assert paid["state"] == "done"
    spec = failed["quote"]["variants"]["B"]
    old_key = spec["legacy_video_keys"][paid["action_key"]]
    async with batch_env["sf"]() as db:
        row = await db.get(ExperimentBatchAction, paid["id"])
        row.action_key = old_key
        await db.commit()
        matches = await eb._completed_purchases(
            db, await db.get(ExperimentBatch, failed["id"]), batch_env["exp_id"], {"B": spec}, {paid["action_key"]},
        )
        assert [m.action_key for m in matches] == [old_key]
        assert old_key not in eb._purchase_keys({"B": spec}, {"other"})


async def test_tail_identity_is_verified_against_each_delivery(batch_env):
    parent, child, _ = await _linked_baseline(batch_env)
    async with batch_env["sf"]() as db:
        branch = await db.get(SceneBranch, batch_env["branch_r"])
        doc = (await db.get(SceneRevision, (branch.id, branch.head))).snapshot
    media = sg._take(doc["shots"][parent])["media"]
    docs = {"A": doc, "C": deepcopy(doc)}
    payload = {"shot_id": child, "source_tail": {"shot": parent, "action_key": "up"}}
    for produced in ({}, {"up": {**media, "tail": "wrong"}}, {"up": {**media, "asset_id": "wrong"}}):
        with pytest.raises(eb._BatchInputChanged):
            eb._checked_video_tail(docs, ["A", "C"], payload, produced)
    assert eb._checked_video_tail(docs, ["A", "C"], payload, {"up": media})["asset_id"] == media["asset_id"]
    sg._take(docs["C"]["shots"][parent])["media"]["tail"] = "wrong"
    with pytest.raises(eb._BatchInputChanged):
        eb._checked_video_tail(docs, ["A", "C"], payload, {"up": media})


async def test_unlinked_project_preserves_pre_upgrade_video_key(batch_env):
    q = await eb.quote_experiment(*ids(batch_env))
    sid = batch_env["shots"]["shot1"]
    branch = q["variants"]["B"]
    async with batch_env["sf"]() as db:
        rev = await db.get(SceneRevision, (branch["branch_id"], branch["branch_revision"]))
        shot = rev.snapshot["shots"][sid]
    expected = eb.fingerprint({
        "visual": shot["visual"], "seconds": shot["seconds"], "src": shot["source"], "subjects": {},
    })[:16]
    assert not branch["legacy_video_keys"]
    assert [a["action_key"] for a in q["actions"] if a["kind"] == "video"] == [f"vid:{sid}:{expected}"]


@pytest.mark.pg
async def test_pg_suspension_waits_for_dispatch_without_locking_budget(monkeypatch):
    url = os.getenv("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        pytest.skip("needs PostgreSQL")
    engine = create_async_engine(url, connect_args={"timeout": 5})
    sf = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(connection, "get_session_factory", lambda: sf)
    ws = None
    task = None
    try:
        ws = (await accounts.create_workspace(f"dispatch-{uuid4().hex[:10]}"))["id"]
        writer_started = asyncio.Event()
        writer_acquired = asyncio.Event()
        original = accounts.lock_workspace_availability

        async def observe(db, wid, *, writing=False):
            if writing:
                writer_started.set()
            result = await original(db, wid, writing=writing)
            if writing:
                writer_acquired.set()
            return result

        monkeypatch.setattr(accounts, "lock_workspace_availability", observe)
        async with sf() as db:
            assert await eb.lock_workspace_availability(db, ws)
            task = asyncio.create_task(accounts.update_workspace(ws, {"disabled": True}))
            await asyncio.wait_for(writer_started.wait(), timeout=2)
            changed = await accounts.update_workspace(ws, {"monthly_budget_cny": "15.35", "budget_version": 0})
            assert changed["monthly_budget_cny"] == 15.35 and not changed["disabled"]
            assert not task.done()
            await db.commit()
        assert (await task)["disabled"]
        assert (await accounts.get_workspace(ws))["monthly_budget_cny"] == 15.35

        # Opposite interleaving: the updater has the availability lock but
        # cannot write Workspace. Dispatch must back off without waiting, as
        # the reservation owner can still need the dispatcher's Batch lock.
        writer_acquired.clear()
        async with sf() as reservation, sf() as dispatch:
            await eb._lock_workspace(reservation, ws)
            task = asyncio.create_task(accounts.update_workspace(ws, {"disabled": False}))
            await asyncio.wait_for(writer_acquired.wait(), timeout=2)
            assert not await asyncio.wait_for(eb.lock_workspace_availability(dispatch, ws), timeout=1)
            assert not task.done()
            await reservation.rollback()
        assert not (await task)["disabled"]
    finally:
        if task:
            await asyncio.gather(task, return_exceptions=True)
        if ws:
            async with sf() as db:
                await db.delete(await db.get(Workspace, ws))
                await db.commit()
        await engine.dispose()
