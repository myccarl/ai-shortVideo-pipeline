"""Approved product versions, workspace suspension, and current deliverability."""
from copy import deepcopy
from io import BytesIO

import pytest
from PIL import Image

from config.settings import get_settings
from db.models import ExperimentBatch, SceneBranch, SceneRevision, WebAsset
from scripts import experiment_batch_demo as demo
from services.accounts import context, store
from services.ecom import library
from services.generation import experiment_batch as eb, experiments, subjects
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, fail_at, ids, submit
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


def _image(color):
    buf = BytesIO()
    Image.new("RGB", (32, 32), color).save(buf, format="PNG")
    return [("cup.png", buf.getvalue())]


@pytest.fixture
def submitted(monkeypatch):
    calls = []
    original = eb.FakeSceneProvider.submit

    def track(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(result["data"]["id"])
        return result

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", track)
    return calls


async def _bind_product(env):
    product = library.create_product({"title": "蓝色手冲杯", "details": "釉面蓝", "price": "99"}, _image("blue"))
    pid = product["id"]
    version = subjects.snapshots([pid])[0]["version"]
    sid = env["shots"]["shot1"]
    async with env["sf"]() as db:
        branch = await db.get(SceneBranch, env["branch_r"])
        current = await db.get(SceneRevision, (branch.id, branch.head))
        doc = deepcopy(current.snapshot)
        doc["subjects"][pid] = version
        doc["shots"][sid]["refs"] = [pid]
        doc["shots"][sid]["takes"]["1"]["subjects"] = {pid: version}
        rev, _ = await eb.store._stage_revision(
            db, branch, eb.store.CreateBranch(request_id="add-prod"), doc, "prod",
        )
        await db.commit()

    req = experiments.PreviewRequest(
        name="蓝杯商品版本对照", parent_branch_id=env["branch_r"], parent_revision=rev.revision,
        platform="douyin", account="demo-6b", traffic_type="organic", window_hours=72,
        primary_metric="completion_rate",
        variants=[
            experiments.VariantSpec(label="A", factor="hook", shot_id=sid, narration=demo.A_HOOK_NARRATION),
            experiments.VariantSpec(label="B", factor="opening_shot", shot_id=sid, visual=demo.B_OPENING_VISUAL),
            experiments.VariantSpec(
                label="C", factor="bgm",
                bgm=experiments.BgmSpec(
                    filename=demo.C_BGM_FILENAME, in_sec=0, volume_ratio=0.3, fade_in_sec=0.5, fade_out_sec=0.5,
                ),
            ),
        ],
    )
    preview = await experiments.preview(env["project_id"], req)
    create = experiments.CreateExperimentRequest(
        **req.model_dump(), request_id="exp-with-subject", preview_hash=preview["preview_hash"],
    )
    env["exp_id"] = (await experiments.create(env["project_id"], create))["id"]
    return pid, version


@pytest.mark.parametrize("drift", ["image", "video", "price", "title", "deletion"])
async def test_subject_drift(batch_env, monkeypatch, submitted, drift):
    pid, version = await _bind_product(batch_env)
    quote = await eb.quote_experiment(*ids(batch_env))
    assert all(s["subject_versions"] == {pid: version} for s in quote["variants"].values())
    run = eb._execute_batch_actions
    changed = []

    async def change_input(*args, **kwargs):
        def fault(event, batch_id, key, meta):
            if event == "before_submit" and meta["kind"] == "video":
                library.update_product(pid, {}, images=_image("red"))
                changed.append("video")

        if drift == "video":
            eb.set_fault_hook(fault)
        else:
            if drift == "deletion":
                library.delete_product(pid)
            elif drift == "title":
                library.update_product(pid, {"title": "另一只杯子"})
            else:
                images = _image("red") if drift == "image" else None
                library.update_product(pid, {"price": "199"}, images=images)
            changed.append(drift)
        await run(*args, **kwargs)

    monkeypatch.setattr(eb, "_execute_batch_actions", change_input)
    b = await submit(batch_env, q=quote)
    assert changed == [drift]
    assert b["conservation_ok"] and b["unverified_cny"] == b["frozen_cny"] == 0
    if drift == "price":
        assert len(submitted) == 1 and b["status"] == "completed" and b["settled_cny"] == 3.43
        return
    assert not submitted and b["settled_cny"] == (0.26 if drift == "video" else 0)
    assert len(eb.get_tts_call_log()) == int(drift == "video")
    target = action(b, "video", "B") if drift == "video" else action(b, "voice", "A")
    assert target["state"] == "failed" and "商品" in target["receipt"]["error"]


@pytest.mark.parametrize("drift", ["media", "price", "subject", "legacy"])
async def test_reuse_paid_video(batch_env, submitted, drift):
    pid, version = await _bind_product(batch_env)
    first = await fail_at(batch_env, "B", "post")
    vid = action(first, "video", "B")
    media = vid["receipt"]["media"]
    assert vid["state"] == "done" and len(submitted) == 1
    async with batch_env["sf"]() as db:
        path = batch_env["out_dir"] / (await db.get(WebAsset, media["asset_id"])).rel_path
        if drift == "legacy":
            batch = await db.get(ExperimentBatch, first["id"])
            old = deepcopy(batch.quote_snapshot)
            del old["variants"]["B"]["subject_versions"]
            batch.quote_snapshot = old
            await db.commit()

    if drift == "media":
        original = path.read_bytes()
        path.write_bytes(b"invalid")
        with pytest.raises(eb.store.Conflict):
            await eb.resume_batch(*ids(batch_env), first["id"])
        path.write_bytes(original)
    elif drift == "price":
        library.update_product(pid, {"price": "299"})
    else:
        if drift == "subject":
            library.update_product(pid, {}, images=_image("red"))
        with pytest.raises(eb.store.Conflict, match="商品"):
            await eb.resume_batch(*ids(batch_env), first["id"])
        snapshot = (await eb.list_batches(*ids(batch_env)))["batches"][0]
        assert snapshot["settled_cny"] == first["settled_cny"] and len(submitted) == 1
        assert snapshot["frozen_cny"] == 0
        if drift == "legacy":
            return
        library.update_product(pid, {}, images=_image("blue"))

    result = await eb.resume_batch(*ids(batch_env), first["id"])
    assert result["status"] == "completed" and result["conservation_ok"]
    v = result["outcome"]["variants"]["B"]
    async with batch_env["sf"]() as db:
        doc = (await db.get(SceneRevision, (v["branch_id"], v["branch_revision"]))).snapshot
    take = eb.sg._take(doc["shots"][batch_env["shots"]["shot1"]])
    assert media["asset_id"] == take["media"]["asset_id"] and len(submitted) == 1
    assert take["subjects"][pid] == version


async def test_disabled_workspace(batch_env, monkeypatch, submitted):
    ws = (await store.create_workspace("临时蓝杯工作区"))["id"]
    for name in ("experiment_workspaces", "scene_graph_workspaces", "scene_studio_workspaces", "scene_render_workspaces"):
        monkeypatch.setattr(get_settings(), name, ws)
    monkeypatch.setenv("DEMO_WORKSPACE_ID", ws)
    seeded = await demo.seed("CUP11DIS")
    batch_env.update(project_id="CUP11DIS", exp_id=seeded["experiment_id"])
    token = context.set_current(context.Principal(workspace_id=ws, user_id="tester", username="tester", is_admin=True))
    try:
        run = eb._execute_batch_actions

        async def suspend(*args, **kwargs):
            await store.update_workspace(ws, {"disabled": True})
            await run(*args, **kwargs)

        monkeypatch.setattr(eb, "_execute_batch_actions", suspend)
        b = await submit(batch_env)
        assert (await store.get_workspace(ws))["disabled"]
        assert b["settled_cny"] == b["unverified_cny"] == b["frozen_cny"] == 0
        assert b["conservation_ok"] and "停用" in action(b, "voice", "A")["receipt"]["error"]
        assert not submitted and not eb.get_tts_call_log()
        monkeypatch.setattr(eb, "_execute_batch_actions", run)
        await store.update_workspace(ws, {"disabled": False})
        resumed = await eb.resume_batch(*ids(batch_env), b["id"])
        assert resumed["status"] == "completed" and len(submitted) == 1
    finally:
        context.reset_current(token)


async def test_lost_final_projected_without_rebuy(batch_env, submitted):
    first = await fail_at(batch_env, "B", "video")
    out = first["outcome"]["variants"]["A"]
    async with batch_env["sf"]() as db:
        path = batch_env["out_dir"] / (await db.get(WebAsset, out["asset_id"])).rel_path
    original = path.read_bytes()
    path.unlink()
    before = (await eb.list_batches(*ids(batch_env)))["batches"][0]
    assert before["status"] == "partial_failed" and not before["outcome"]["variants"]["A"]["deliverable"]
    result = await eb.resume_batch(*ids(batch_env), first["id"])
    view = await eb.store.read(batch_env["project_id"], out["branch_id"], out["branch_revision"])
    assert not (result["status"] == "completed" and not view["ready"])
    assert not view["ready"] and result["status"] == "delivery_unavailable"
    assert result["execution_status"] == "completed"
    variants = result["outcome"]["variants"]
    assert variants["A"]["delivery_error"] and not variants["A"]["deliverable"]
    assert variants["B"]["deliverable"] and variants["C"]["deliverable"]
    path.write_bytes(b"replaced")
    replay = await eb.resume_batch(*ids(batch_env), first["id"])
    assert replay["status"] == "delivery_unavailable" and replay["settled_cny"] == 3.43
    path.write_bytes(original)
    restored = (await eb.list_batches(*ids(batch_env)))["batches"][0]
    assert restored["status"] == "completed" and restored["settled_cny"] == 3.43
    assert restored["outcome"]["variants"]["A"]["deliverable"]
    assert len(submitted) == len(eb.get_tts_call_log()) == 1
