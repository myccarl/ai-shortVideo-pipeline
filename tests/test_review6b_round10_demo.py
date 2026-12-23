"""6b seed compensation, monthly admission and evidence used for replay."""
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from db.models import (
    CostRecord, GraphNode, SceneOrder, UsageCharge, WebAsset, WebProject, WebProjectEvent, Workspace,
)
from scripts import experiment_batch_demo as demo
from services.accounts import usage
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("edit", ["title", "event", "asset", "order", "graph", "cost", "none"])
async def test_invalid_publication_only_compensates_pristine_seed(batch_env, monkeypatch, edit):
    sf = batch_env["sf"]
    pid = "CUP10EDIT"
    oid = demo._det_id(pid, "ORDR")
    dest = batch_env["out_dir"] / pid / "R_final.mp4"
    cls = type(sf())
    commit = cls.commit
    hit = []

    async def on_commit(session):
        await commit(session)
        if hit or not dest.is_file():
            return
        hit.append(True)
        async with sf() as writer:
            if edit == "title":
                (await writer.get(WebProject, pid)).title = "Edited by another writer"
            elif edit == "event":
                writer.add(WebProjectEvent(project_id=pid, type="operator_note", payload={"note": "keep"}))
            elif edit == "asset":
                (await writer.get(WebAsset, demo._det_id(pid, "V1"))).title = "Operator title"
            elif edit == "order":
                order = await writer.get(SceneOrder, oid)
                order.outcome = {**order.outcome, "operator_note": "keep"}
            elif edit == "graph":
                writer.add(GraphNode(id="R10NODE", project_id=pid, workspace_id="default",
                                     key="operator", kind="shot"))
            elif edit == "cost":
                writer.add(CostRecord(id="R10COST", project_id=pid, workspace_id="default", kind="test",
                                      provider="offline", quoted_cny=Decimal("0.00")))
            await commit(writer)
        dest.write_bytes(b"another writer")

    monkeypatch.setattr(cls, "commit", on_commit)
    with pytest.raises(SystemExit):
        await demo.seed(pid)
    assert hit and dest.read_bytes() == b"another writer"
    async with sf() as reader:
        proj = await reader.get(WebProject, pid)
        order = await reader.get(SceneOrder, oid)
        charges = (await reader.execute(select(UsageCharge).filter_by(ref_id=oid))).scalars().all()
        if edit == "none":
            assert proj is None and order is None and not charges
            return
        assert proj and order and len(charges) == 1
        assert order.outcome["seed_interrupted"]
        if edit == "title":
            assert proj.title == "Edited by another writer"
        elif edit == "event":
            ev = (await reader.execute(select(WebProjectEvent).filter_by(project_id=pid))).scalar_one()
            assert ev.payload["note"] == "keep"
        elif edit == "asset":
            assert (await reader.get(WebAsset, demo._det_id(pid, "V1"))).title == "Operator title"
        elif edit == "order":
            assert order.outcome["operator_note"] == "keep"
        elif edit == "graph":
            assert (await reader.get(GraphNode, "R10NODE")).key == "operator"
        elif edit == "cost":
            assert (await reader.get(CostRecord, "R10COST")).provider == "offline"
    with pytest.raises(SystemExit):
        await demo.seed(pid)


@pytest.mark.parametrize("mode", ["disabled", "short", "late", "exact"])
async def test_workspace_limits_before_seed_publication(batch_env, monkeypatch, mode):
    sf = batch_env["sf"]
    pid = "CUP10CAP"
    folder = batch_env["out_dir"] / pid
    # A previous interrupted bundle is someone else's data. Refusal must not add files.
    folder.mkdir()
    legacy = folder / "f1.png"
    legacy.write_bytes(b"prior")
    async with sf() as db:
        workspace = await db.get(Workspace, "default")
        workspace.disabled = mode == "disabled"
        workspace.monthly_budget_cny = Decimal("0.53" if mode == "short" else "0.54")
        await db.commit()
        assert await usage._spent(db, "default") == Decimal("0.27")
    original = demo._make_video
    rendered = []

    def render(*args):
        if mode == "late" and not rendered:
            # The fixture's SQLite engine represents a second writer during local encoding.
            with sf.bind.begin() as writer:
                writer.execute(update(Workspace).where(Workspace.id == "default").values(disabled=True))
        rendered.append(True)
        return original(*args)

    monkeypatch.setattr(demo, "_make_video", render)
    if mode == "exact":
        first = await demo.seed(pid)
        again = await demo.seed(pid)
        assert again["reused"] and again["experiment_id"] == first["experiment_id"]
    else:
        with pytest.raises(SystemExit):
            await demo.seed(pid)
        assert bool(rendered) == (mode == "late")
        assert list(folder.iterdir()) == [legacy]
    assert legacy.read_bytes() == b"prior"
    async with sf() as db:
        assert (await db.get(WebProject, pid) is not None) == (mode == "exact")
        assert await usage._spent(db, "default") == Decimal("0.54" if mode == "exact" else "0.27")
        assert (await db.get(Workspace, "default")).disabled == (mode in ("disabled", "late"))


@pytest.mark.parametrize("mode", ["files", "redirect", "partial_manifest", "legacy"])
async def test_complete_seed_reuse_verifies_original_inputs(batch_env, mode):
    pid, sf = batch_env["project_id"], batch_env["sf"]
    folder = batch_env["out_dir"] / pid
    oid = demo._det_id(pid, "ORDR")
    async with sf() as db:
        order = await db.get(SceneOrder, oid)
        if mode == "legacy":
            order.outcome = {k: v for k, v in order.outcome.items() if k not in ("seed_manifest", "seed_nonce")}
        elif mode == "partial_manifest":
            order.outcome = {**order.outcome, "seed_manifest": {
                k: v for k, v in order.outcome["seed_manifest"].items() if not k.endswith("s1_1.mp4")
            }}
        elif mode == "redirect":
            video = await db.get(WebAsset, demo._det_id(pid, "V1"))
            video.rel_path = f"{pid}/s1_2.mp4"
        await db.commit()
    if mode in ("partial_manifest", "redirect"):
        with pytest.raises(SystemExit):
            await demo.seed(pid)
        return
    for name in ("s1_1.mp4", "f2.png", "s2_3_tail.jpg", "speech.wav"):
        path = folder / name
        original = path.read_bytes()
        path.write_bytes(b"changed")
        try:
            with pytest.raises(SystemExit):
                await demo.seed(pid)
            assert path.read_bytes() == b"changed"
        finally:
            path.write_bytes(original)
    replay = await demo.seed(pid)
    assert replay["reused"] and replay["experiment_id"] == batch_env["exp_id"]
    quote = await eb.quote_experiment(pid, replay["experiment_id"])
    assert [quote["variants"][x]["new_video_count"] for x in "ABC"] == [0, 1, 0]
    assert quote["total_limit_cny"] == 3.43
    async with sf() as db:
        assert await usage._spent(db, "default") == Decimal("0.27")


async def test_interrupted_seed_cannot_resume_in_suspended_workspace(batch_env, monkeypatch):
    from services.generation import experiments

    pid = "CUP10RESUME"
    sf = batch_env["sf"]

    async def interrupted(*args, **kwargs):
        raise RuntimeError("stop before experiment")

    with monkeypatch.context() as patch:
        patch.setattr(experiments, "create", interrupted)
        with pytest.raises(RuntimeError, match="stop before experiment"):
            await demo.seed(pid)
    async with sf() as db:
        ws = await db.get(Workspace, "default")
        ws.disabled = True
        spent = await usage._spent(db, "default")
        ws.monthly_budget_cny = spent
        await db.commit()
    with pytest.raises(SystemExit, match="disabled"):
        await demo.seed(pid)
    async with sf() as db:
        assert not (await db.execute(select(experiments.Experiment).filter_by(project_id=pid))).first()
        ws = await db.get(Workspace, "default")
        ws.disabled = False
        await db.commit()
    assert (await demo.seed(pid))["reused"]
    async with sf() as db:
        assert await usage._spent(db, "default") == spent
