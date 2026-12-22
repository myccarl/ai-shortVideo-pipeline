from uuid import uuid4
from pathlib import Path

import pytest
from services.accounts import usage
from services.generation import scene_graph as sg, scene_budget as budget, scene_store as store, subjects
from tests.scene_jobs import PID, ROOT, job, sample_media, order
from tests.scene_studio_support import studio, request, preview, apply
from tests.test_web_api import web_env

pytestmark = pytest.mark.asyncio


async def test_preview_replace_replay_and_independent_frame(studio):
    s = studio
    args = dict(action="connect", port="scene_tail", source=s["sid"], target=s["c"])
    req, impact = await preview(s, **args)
    assert impact["previous"] == s["doc"]["shots"][s["c"]]["source"]
    assert set(impact["affected"]) == {"shot:" + s["c"], "final"}
    assert (await store.read(PID, s["bid"]))["revision"] == 2
    await request(s["client"], s["url"] + "/studio", 409, **req)
    await request(s["client"], s["url"] + "/studio", 409, **req, preview_hash="a" * 64)
    req.update(preview_hash=impact["preview_hash"])
    for _ in range(2):
        result = await request(s["client"], s["url"] + "/studio", **req)
        assert result["revision"] == 3 and result["charged_cny"] == 0
    await preview(s, 3, 422, **args)
    frame = impact["previous"]["frame"]
    independent = await apply(s, 3, action="connect", port="frame", source=frame, target=s["c"])
    assert independent["shots"][s["c"]]["source"] == {"frame": frame}
    assert ["shot:" + s["b"], "shot:" + s["c"]] not in independent["edges"]
    assert (await usage.summary())["spent_cny"] == 0


@pytest.mark.parametrize(
    "port,source,target",
    [
        ("tail", "a", "a"),
        ("tail", "b", "a"),
        ("tail", "a", "c"),
        ("tail", "a", "b"),
        ("scene_tail", "sid", "b"),
        ("frame", "sid", "c"),
        ("product", "b", "c"),
        ("output", "sid", "a"),
        ("tail", "foreign", "c"),
        ("first", "a", "c"),
    ],
)
async def test_bad_edges(studio, port, source, target):
    s = studio
    await preview(s, status=422, action="connect", port=port, source=s.get(source, source), target=s[target])
    assert (await store.read(PID, s["bid"]))["revision"] == 2


async def test_product_remove_and_undo(studio, monkeypatch):
    s = studio
    monkeypatch.setattr(subjects, "latest_versions", lambda _: {"cup": "v1"})
    async with s["session_factory"]() as db:
        branch = await store._branch(db, PID, s["bid"])
        doc = (await store._revision(db, branch, 2)).snapshot.copy()
        doc["subjects"] = {"cup": "v1"}
        await store._append(db, branch, store.CreateBranch(request_id="fixture"), doc, "fixture", 2)
    args = dict(port="product", source="cup", target=s["a"])
    connected = await apply(s, 3, action="connect", **args)
    assert set(connected["planned"]) == {"shot:" + s["a"], "shot:" + s["b"], "final"}
    await preview(s, 4, 422, action="connect", **args)
    removed = await apply(s, 4, action="disconnect", **args)
    assert not removed["planned"] and not removed["errors"]
    undo = await request(s["client"], s["url"] + "/commands", action="undo", revision=5, request_id="undo")
    assert undo["planned"] == connected["planned"]
    monkeypatch.setattr(subjects, "latest_versions", lambda _: {})
    await preview(s, 6, 422, action="connect", port="product", source="cup", target=s["c"])


async def test_append_draft_outside_cut_then_generate_and_join(studio):
    s = studio
    draft = await apply(s, action="append", target=s["end"], visual="展示杯底", seconds=4)
    sid = draft["scenes"][-1]["id"]
    assert not draft["scenes"][-1]["included"]
    opts = budget.Options(revision=3)
    assert (await budget.preview(PID, s["bid"], None, opts))["compose"]["affordable"]
    await preview(s, 3, 422, action="connect", port="output", source=sid, target="final")
    q = (await budget.preview(PID, s["bid"], sid, opts))["per_shot"]
    new = await order(s["client"], s["bid"], q)
    assert new["status"] == "completed"
    await request(
        s["client"], s["url"] + "/select", revision=3, order_id=new["order_id"], request_id=uuid4().hex
    )
    joined = await apply(s, 4, action="connect", port="output", source=sid, target="final")
    assert "final" in joined["planned"]
    detached = await apply(s, 5, action="disconnect", port="output", source=sid, target="final")
    assert "final" not in detached["planned"]


async def test_cut_omits_excluded_video_and_voice(studio):
    s = studio
    await apply(s, action="disconnect", port="output", source=s["end"], target="final")
    await preview(s, 3, 422, action="disconnect", port="output", source=s["sid"], target="final")
    q = (await budget.preview(PID, s["bid"], None, budget.Options(revision=3)))["compose"]
    result = await order(s["client"], s["bid"], q)
    plan = result["actions"][-1]["timeline"]
    assert plan["measured"] == 8 and len(plan["windows"]) == 2


async def test_plans_do_not_generate(studio):
    s = studio
    args = dict(action="variant", target=s["sid"], mode="whole_scene")
    await preview(s, status=422, action="variant", target=s["end"], mode="whole_scene")
    doc = await apply(s, **args)
    assert doc["scenes"][0]["variants"] == ["whole_scene"]
    await preview(s, 3, 422, **args)
    assert (await s["client"].get(s["url"] + "/renders")).json()["orders"] == []
    assert (await usage.summary())["spent_cny"] == 0


async def test_deleted_asset_rechecked_on_commit(studio):
    s = studio
    req, impact = await preview(s, action="connect", port="tail", source=s["b"], target=s["c"])
    (Path(s["output_dir"]) / PID / "1.mp4").unlink()
    await request(s["client"], s["url"] + "/studio", 422, **req, preview_hash=impact["preview_hash"])
