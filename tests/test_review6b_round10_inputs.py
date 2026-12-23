"""Frozen inputs must still be valid when a queued batch actually consumes them."""
import pytest
from sqlalchemy import select

from config.settings import get_settings
from db.models import SceneBranch, SceneOrder, UsageCharge
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, ids, submit
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.fixture
def video_calls(monkeypatch):
    sent = []
    real = eb.FakeSceneProvider.submit

    def monitor(*args, **kwargs):
        sent.append(real(*args, **kwargs))
        return sent[-1]

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", monitor)
    return sent


@pytest.mark.parametrize("change,expected", [
    ("f1.png", "首帧"), ("s2_3.mp4", "视频"), ("dry_voice_2.mp3", "干声"),
    ("R_final.mp4", "基准"), ("license", "音乐"), ("switch", "关闭"),
])
async def test_drift_between_reservation_and_start(batch_env, monkeypatch, video_calls, change, expected):
    """Same six windows as the isolated PG reproduction, plus music authorization."""
    run = eb._execute_batch_actions
    folder = batch_env["out_dir"] / batch_env["project_id"]
    entered = []

    async def change_input(*args, **kwargs):
        entered.append(True)
        if change == "switch":
            monkeypatch.setattr(get_settings(), "scene_render_workspaces", "")
        elif change == "license":
            monkeypatch.setattr(eb.exp_mod, "load_bgm_catalog", lambda: [])
        else:
            (folder / change).write_bytes(b"changed after atomic confirmation")
        await run(*args, **kwargs)

    monkeypatch.setattr(eb, "_execute_batch_actions", change_input)
    b = await submit(batch_env)
    assert entered == [True]
    assert not eb.get_tts_call_log() and not video_calls
    assert b["status"] == "failed" and b["conservation_ok"]
    assert b["settled_cny"] == b["unverified_cny"] == b["frozen_cny"] == 0
    assert b["released_cny"] == b["total_limit_cny"]
    assert expected in str(b["outcome"]["variants"])
    assert all(a["state"] in {"released", "failed"} and not a["task_id"] for a in b["actions"])
    async with batch_env["sf"]() as db:
        assert (await db.get(UsageCharge, b["usage_charge_id"])).amount_cny == 0
        children = (await db.execute(select(SceneOrder).where(
            SceneOrder.id.in_([a["order_id"] for a in b["actions"] if a["order_id"]])
        ))).scalars().all()
        assert children and all(c.status in {"failed", "cancelled"} for c in children)
        assert all(row.head == 1 for row in (await db.execute(select(SceneBranch))).scalars())


@pytest.mark.parametrize("stage,kind", [
    ("before_submit", "video"), ("after_submit_no_receipt", "video"), ("after_submit_no_receipt", "voice"),
])
async def test_dispatch_boundary_stops_without_charging_and_resumes(batch_env, video_calls, stage, kind):
    """Mutating a still-needed file after preparation must never authorize a purchase."""
    path = batch_env["out_dir"] / batch_env["project_id"] / "f1.png"
    original = path.read_bytes()
    changed = []

    def fault(event, batch_id, key, meta):
        if event == stage and meta["kind"] == kind:
            path.unlink()
            changed.append(key)

    eb.set_fault_hook(fault)
    b = await submit(batch_env)
    eb.set_fault_hook(None)
    assert len(changed) == 1
    assert not video_calls
    assert len(eb.get_tts_call_log()) == int(kind == "video")
    assert b["status"] == ("partial_failed" if kind == "video" else "failed")
    assert b["settled_cny"] == (0.26 if kind == "video" else 0)
    assert b["unverified_cny"] == b["frozen_cny"] == 0
    target = action(b, kind, "B" if kind == "video" else "A")
    assert target["state"] == "failed" and target["receipt"]["phase"] == "pre_submit"
    assert "首帧" in target["receipt"]["error"]
    path.write_bytes(original)
    restored = await eb.resume_batch(*ids(batch_env), b["id"])
    assert restored["status"] == "completed" and restored["conservation_ok"]
    assert len(video_calls) == len(eb.get_tts_call_log()) == 1
    for output in restored["outcome"]["variants"].values():
        view = await eb.store.read(batch_env["project_id"], output["branch_id"], output["branch_revision"])
        assert view["ready"]


async def test_drift_during_local_compose_does_not_publish_invalid_revision(batch_env, monkeypatch, video_calls):
    """The file changes while FFmpeg is running, after all pre-dispatch checks."""
    compose = eb.comp.compose_with_audio
    path = batch_env["out_dir"] / batch_env["project_id"] / "f1.png"
    calls = []

    def replace_after_compose(*args, **kwargs):
        result = compose(*args, **kwargs)
        calls.append(result)
        path.write_bytes(b"modified in place before publishing")
        return result

    monkeypatch.setattr(eb.comp, "compose_with_audio", replace_after_compose)
    b = await submit(batch_env)
    assert len(calls) == 1 and not video_calls
    assert b["status"] != "completed"
    assert b["settled_cny"] == 0.01
    assert not any(o.get("asset_id") for o in b["outcome"]["variants"].values())
    async with batch_env["sf"]() as db:
        assert all(row.head == 1 for row in (await db.execute(select(SceneBranch))).scalars())


async def test_unrelated_incomplete_draft_does_not_block_valid_cut(batch_env):
    """A scene outside the cut has no material requirements until consumed."""
    from copy import deepcopy
    from db.models import ExperimentVariant, SceneRevision

    async with batch_env["sf"]() as db:
        row = (await db.execute(select(ExperimentVariant).filter_by(
            experiment_id=batch_env["exp_id"], label="A",
        ))).scalar_one()
        rev = await db.get(SceneRevision, (row.branch_id, row.branch_revision))
        doc = deepcopy(rev.snapshot)
        draft = deepcopy(doc["shots"][batch_env["shots"]["shot1"]])
        draft.update(clip_no=4, index=3, takes={}, selected="0", source={}, frames={})
        doc["shots"]["draft"] = draft
        doc["scenes"].append({
            "id": "extra", "members": ["draft"], "name": "未入片草稿", "whole": None, "included": False,
        })
        rev.snapshot = doc
        rev.projection = eb.sg.projection(doc)
        await db.commit()
    b = await submit(batch_env)
    assert b["status"] == "completed"
    output = b["outcome"]["variants"]["A"]
    view = await eb.store.read(batch_env["project_id"], output["branch_id"], output["branch_revision"])
    assert any(e.get("shot_id") == "draft" for e in view["errors"])
    assert eb.sg.cut_ready(view, view) and "final" not in view["planned"]
