"""Phase 3c: voice-over and subtitles as graph nodes, a one-line edit redoes only what
depends on it, and quoted vs. measured cost per paid take. No external calls (web_env)."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

import layers.L3_visual.image_to_video as i2v
from db.models import CostRecord
from services.generation import cost_ledger, graph
from services.generation import graph_store as gs
from tests.test_stale_engine import completed, sample
from tests.test_web_api import web_env  # noqa: F401


def plan_shape(plan):
    return [(i["kind"], i.get("index"), i["reasons"]) for i in plan["items"]]


def test_records_missing_means_not_stale():
    review = sample()
    review["enriched_clips"][0]["current_version"] = 1
    review["narration_text"] = "旧旁白"
    g = graph.build(review, {"p": "old"})
    assert not [k for k in g.nodes if k.startswith("script:") or k in graph.SOUNDTRACK]
    assert graph.stale(g) == {}


def test_script_and_soundtrack_edges():
    review = sample()
    review["enriched_clips"][0]["current_version"] = 1
    clip = review["enriched_clips"][0]
    clip["scene_summary"] = "旧描述"
    for take in clip["versions"]:
        take["script"] = graph.script_version(clip)
    review["narration_text"] = "旧旁白"
    sound = graph.soundtrack(review)
    review.update(composed_voice=sound["voice"], composed_captions=sound["captions"])
    assert graph.stale(graph.build(review, {"p": "old"})) == {}

    clip["scene_summary"] = "新描述"
    review["narration_text"] = "新旁白"
    g = graph.build(review, {"p": "old"})
    stale = graph.stale(g)
    assert stale["shot:0"] == [graph.Reason("script", clip_no=1)]
    assert stale["final"] == [graph.Reason("voice"), graph.Reason("captions")]
    # the shot chained after the edited one is planned too, then the cut
    planned = graph.planned_changes(g)
    assert graph.Reason("chain", clip_no=1) in planned["shot:1"]
    assert graph.Reason("final", clip_no=1) in planned["final"]
    # the shadow tables round-trip the new nodes and their recorded versions
    snap = gs.project(review, {"p": "old"})
    assert snap.versions["script:0", g.nodes["script:0"]]["inputs"] == {"text": "新描述"}
    assert snap.versions["final", "legacy"]["upstream"]["voice"] == sound["voice"]
    restored = gs._as_graph(snap, {"p": "old"})
    assert {k: set(v) for k, v in graph.stale(restored).items()} == {k: set(v) for k, v in stale.items()}


def test_calibration_summary():
    rows = [SimpleNamespace(provider="fliq", quoted_cny=Decimal("1.00"), actual_cny=Decimal("1.30"), verified=True)
            for _ in range(5)]
    rows += [SimpleNamespace(provider="kling", quoted_cny=Decimal("2.00"), actual_cny=None, verified=False)]
    rows += [SimpleNamespace(provider="seed", quoted_cny=Decimal("1.00"), actual_cny=Decimal("1.05"), verified=True)] * 2
    out = {r["provider"]: r for r in cost_ledger.summarize(rows)}
    assert out["fliq"]["ratio"] == 1.3 and out["fliq"]["gap_cny"] == 1.5 and "乘以 1.30" in out["fliq"]["advice"]
    assert out["kling"]["ratio"] is None and out["kling"]["verified"] == 0 and out["kling"]["quoted_cny"] == 2.0
    assert "满 5 次" in out["seed"]["advice"]


@pytest.mark.asyncio
async def test_edit_one_line_redoes_only_what_depends_on_it(web_env):
    c = web_env["client"]
    with pytest.MonkeyPatch.context() as patch:
        generate = AsyncMock(wraps=i2v.generate_clip)
        patch.setattr(i2v, "generate_clip", generate)
        url, _ = await completed(web_env, patch)
        pid = url.split("/")[-1]
        old = (await c.get(url)).json()
        assert all(s["script_editable"] and not s["script_stale"] for s in old["shots"])

        # every paid take left a reconciliation row; the fake backend reports no usage
        async with web_env["session_factory"]() as db:
            records = (await db.execute(select(CostRecord))).scalars().all()
        assert len(records) == 3 and all(r.project_id == pid and not r.verified for r in records)
        assert all(r.quoted_cny > 0 and r.actual_cny is None for r in records)

        # narration only: new voice-over and subtitles, no shot is re-made
        edited = await c.patch(f"{url}/shots/1/script", json={"narration": "换一句更短的旁白"})
        assert edited.status_code == 200, edited.text
        detail = edited.json()["project"]
        assert detail["final_stale"] and detail["final_stale_reasons"] == ["旁白改了，要重新配音", "字幕要更新"]
        assert not any(s["script_stale"] for s in detail["shots"])
        plan = (await c.get(url + "/refresh-plan")).json()
        assert plan["items"] == [
            {"kind": "recompose", "reasons": ["voice", "captions"], "cost_cny": detail["recompose_cost_cny"]}
        ]

        # the last shot's picture: only that shot, then the cut
        before = old["shots"][2]["kling_prompt"]
        edited = await c.patch(f"{url}/shots/2/script", json={"visual_prompt": "蓝杯放在木桌上，俯拍"})
        assert [s["script_stale"] for s in edited.json()["project"]["shots"]] == [False, False, True]
        plan = (await c.get(url + "/refresh-plan")).json()
        assert plan_shape(plan) == [("reshoot", 2, ["script"]), ("recompose", None, ["final", "voice", "captions"])]
        generate.reset_mock()
        assert (await c.post(url + "/refresh", json={"plan_id": plan["plan_id"]})).status_code == 202
        assert [x.kwargs["clip_no"] for x in generate.await_args_list] == [3]
        sent = generate.await_args_list[0].kwargs["kling_prompt"]
        assert "蓝杯放在木桌上" in sent and "user revision" not in sent and before not in sent
        data = (await c.get(url)).json()
        assert data["status"] == "completed" and not data["final_stale"]
        assert [s["current_version"] for s in data["shots"]] == [1, 1, 2]
        assert data["shots"][1]["narration_segment"] == "换一句更短的旁白"
        assert (await c.get(url + "/refresh-plan")).json()["items"] == []
        assert (await c.get(url + "/graph-check")).json()["ok"]

        # the first shot's picture: the shots chained after it follow, nothing is spent yet
        generate.reset_mock()
        edited = await c.patch(f"{url}/shots/0/script", json={"visual_prompt": "手冲壶注水特写"})
        assert edited.status_code == 200
        plan = (await c.get(url + "/refresh-plan")).json()
        assert plan_shape(plan) == [
            ("reshoot", 0, ["script"]), ("reshoot", 1, ["chain"]), ("reshoot", 2, ["chain"]), ("recompose", None, ["final"]),
        ]
        generate.assert_not_called()
        # the take shot before the last shot's edit is the old picture: switching back to it shows that
        back = await c.post(f"{url}/clips/2/versions/1/select")
        assert [s["script_stale"] for s in back.json()["shots"]] == [True, False, True]
        assert (await c.get(url + "/graph-check")).json()["ok"]

        # unchanged text is a no-op; an empty picture is refused
        plan = (await c.get(url + "/refresh-plan")).json()
        same = await c.patch(f"{url}/shots/1/script", json={"narration": "换一句更短的旁白"})
        assert same.status_code == 200 and (await c.get(url + "/refresh-plan")).json()["plan_id"] == plan["plan_id"]
        assert (await c.patch(f"{url}/shots/1/script", json={"visual_prompt": "  "})).status_code == 400
        too_long = await c.patch(f"{url}/shots/1/script", json={"narration": "长" * 200})
        assert too_long.status_code == 400 and "超过" in too_long.text


@pytest.mark.asyncio
async def test_script_edit_needs_a_finished_video(web_env):
    c = web_env["client"]
    created = await c.post("/api/v1/web/projects", json={"theme": "手冲咖啡"})
    url = "/api/v1/web/projects/" + created.json()["id"]
    assert (await c.post(url + "/plans/2/select")).status_code == 200
    denied = await c.patch(f"{url}/shots/0/script", json={"narration": "新的"})
    assert denied.status_code == 400 and "成片做好之后" in denied.text
