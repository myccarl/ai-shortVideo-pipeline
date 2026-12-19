"""No external calls: pricing, recorded inputs and paid-step ordering use web_env."""
import hashlib
from unittest.mock import AsyncMock

import pytest

import layers.L3_visual.image_to_video as i2v
from api import web_api
from config.settings import get_settings
from services.accounts import usage
from services.ecom import library
from services.generation import cost, graph
from services.generation.orchestrator import GenerationOrchestrator
from tests.test_ecom_web import _png
from tests.test_web_api import web_env  # noqa: F401


def sample():
    return {
        "subjects": [{"id": "p"}],
        "enriched_clips": [
            {"clip_no": 1, "current_version": 2, "versions": [{"n": 1}, {"n": 2}]},
            {"clip_no": 2, "current_version": 1, "subject_refs": ["p"], "versions": [
                {"n": 1, "first_frame_source": "chain", "chained_from": 1, "subject_versions": {"p": "old"}},
                {"n": 2, "first_frame_source": "fresh"},
            ]},
            {"clip_no": 3, "current_version": 1, "versions": [
                {"n": 1, "first_frame_source": "chain", "chained_from": 1},
            ]},
        ],
        "composed_from": {"1": 1, "2": 1, "3": 1},
    }


def test_only_selected_inputs_count_and_reverting_clears_the_final():
    review = sample()
    g = graph.build(review, {"p": "new"})
    assert graph.stale(g) == {
        "shot:1": [graph.Reason("chain", clip_no=1), graph.Reason("subject", subject_id="p")],
        "final": [graph.Reason("final", clip_no=1)],
    }
    assert graph.planned_changes(g)["shot:2"] == [graph.Reason("chain", clip_no=2)]
    review["enriched_clips"][0]["current_version"] = 1
    review["final_stale"] = True
    assert graph.stale(graph.build(review, {"p": "new"})) == {"shot:1": [graph.Reason("subject", subject_id="p")]}
    assert not graph.stale(graph.build(review, {"p": "old"}))
    assert not graph.stale(graph.build(review, {}))  # deleted product


@pytest.mark.parametrize("legacy", [True, False])
def test_legacy_boolean_and_unknown_inputs(legacy):
    review = sample()
    del review["composed_from"]
    review["final_stale"] = legacy
    take = review["enriched_clips"][1]["versions"][0]
    del take["chained_from"], take["subject_versions"]
    assert graph.stale(graph.build(review, {"p": "v2"})) == ({"final": [graph.Reason("final")]} if legacy else {})
    assert not GenerationOrchestrator.chain_stale(review["enriched_clips"], 1)
    assert GenerationOrchestrator.subject_stale(review, 1, {"p": "v2"}) == []


async def completed(env, patch):
    client = env["client"]
    patch.setattr(get_settings(), "first_frame_strategy", "chain")
    pid = library.create_product({"title": "蓝杯"}, [("cup.png", _png())])["id"]
    base = "/api/v1/web/projects"
    created = await client.post(base, json={"theme": "手冲咖啡", "product_ids": [pid]})
    url = base + "/" + created.json()["id"]
    ready = (await client.post(url + "/plans/2/select")).json()
    assert len(ready["shots"]) == 3
    # Only shot 2 references the product. Shot 3 will need a new tail after 2 changes.
    for i in [0, 2]:
        assert (await client.patch(f"{url}/shots/{i}", json={"subject_refs": []})).status_code == 200
    assert (await client.post(url + "/generate")).status_code == 202
    denied = await client.post(url + "/refresh", json={"plan_id": "old"})
    assert denied.status_code == 400 and "审核中请逐镜处理" in denied.text
    for i in range(3):
        assert (await client.post(f"{url}/clips/{i}/review", json={"action": "continue"})).status_code == 202
    assert (await client.get(url + "/refresh-plan")).json()["items"] == []
    return url, pid


@pytest.mark.asyncio
async def test_quote_reconfirm_then_refresh_in_order(web_env):
    c = web_env["client"]
    with pytest.MonkeyPatch.context() as patch:
        generate = AsyncMock(wraps=i2v.generate_clip)
        patch.setattr(i2v, "generate_clip", generate)
        url, pid = await completed(web_env, patch)
        cid = "web:" + url.split("/")[-1]
        old = (await c.get(url)).json()
        assert old["status"] == "completed"
        assert (await c.post(url + "/clips/0/reshoot", json={"note": "更近"})).status_code == 202
        assert (await c.get(url + "/refresh-plan")).json()["items"] == []
        for n in (2, 1, 2):
            selected = await c.post(f"{url}/clips/0/versions/{n}/select")
            assert selected.json()["final_stale"] is (n == 2)
            assert selected.json()["final_stale_reasons"] == (["镜头 1 有更新"] if n == 2 else [])
        library.update_product(pid, {}, [("cup.png", _png((30, 120, 110)))])
        plan = (await c.get(url + "/refresh-plan")).json()
        state = (await web_env["store"].get(cid)).payload["completed_review"]
        assert state["composed_from"] == {"1": 1, "2": 1, "3": 1}
        provider = state["video_provider"]
        units = [cost.estimate_clip_cost(provider, s["duration_sec"], fresh_first_frame=False).total
                 for s in old["shots"][1:]]
        final = old["recompose_cost_cny"]
        assert plan["items"] == [
            {"kind": "reshoot", "index": 1, "reasons": ["chain", "subject"], "cost_cny": units[0]},
            {"kind": "reshoot", "index": 2, "reasons": ["chain"], "cost_cny": units[1]},
            {"kind": "recompose", "reasons": ["final"], "cost_cny": final},
        ]
        assert plan["total_cny"] == round(sum(units) + final, 2)
        generate.reset_mock()
        reserve = AsyncMock(wraps=usage.reserve)
        patch.setattr(usage, "reserve", reserve)
        library.update_product(pid, {}, [("cup.png", _png((100, 200, 80)))])
        for bad in ["wrong", plan["plan_id"]]:
            conflict = await c.post(url + "/refresh", json={"plan_id": bad})
            assert conflict.status_code == 409 and "情况有变化，请重新确认价格" in conflict.text
        reserve.assert_not_called()
        plan = (await c.get(url + "/refresh-plan")).json()
        body = {"plan_id": plan["plan_id"]}
        reserve.side_effect = usage.QuotaExceeded("额度不够")
        assert (await c.post(url + "/refresh", json=body)).status_code == 402
        reserve.side_effect = None
        generate.assert_not_called()
        assert (await c.post(url + "/refresh", json=body)).status_code == 202
        assert reserve.await_args.args[2] == plan["total_cny"]
        assert [x.kwargs["clip_no"] for x in generate.await_args_list] == [2, 3]
        assert generate.await_count == sum(i["kind"] == "reshoot" for i in plan["items"])
        detail = await c.get(url)
        assert str(web_env["output_dir"]) not in detail.text
        data = detail.json()
        assert data["status"] == "completed" and not data["final_stale"]
        refresh_events = data["events"][len(selected.json()["events"]):]
        assert not any(e["payload"].get("status") == "reviewing" for e in refresh_events)
        assert data["final_video"]["video_id"] != old["final_video"]["video_id"]
        assert [s["current_version"] for s in data["shots"]] == [2, 2, 2]
        assert all(not s["chain_stale"] and not s["subject_stale"] for s in data["shots"])
        assert (await c.get(url + "/refresh-plan")).json()["items"] == []
        version = data["shots"][1]["versions"][-1]
        inputs = version["inputs"]
        sent = generate.await_args_list[0].kwargs
        assert inputs["provider"] and "model" in inputs
        assert inputs["quality"] == sent["quality"] and inputs["duration_sec"] == sent["duration_sec"]
        assert inputs["shot_params"] == data["shots"][1]["shot_params"]
        assert inputs["first_frame"] == "chain:v2" and inputs["ref_count"] == 1
        assert inputs["prompt_hash"] == hashlib.sha256((sent["image_prompt"] + sent["kling_prompt"]).encode()).hexdigest()[:16]
        assert data["shots"][0]["versions"][0]["inputs"]["first_frame"] == "fresh"


@pytest.mark.asyncio
async def test_partial_failure_keeps_finished_take_and_stops_before_composition(web_env):
    c = web_env["client"]
    with pytest.MonkeyPatch.context() as patch:
        url, pid = await completed(web_env, patch)
        library.update_product(pid, {}, [("cup.png", _png((20, 200, 80)))])
        plan = (await c.get(url + "/refresh-plan")).json()
        assert plan["items"][0]["reasons"] == ["subject"]
        original = i2v.generate_clip

        async def fail_last(**kw):
            if kw["clip_no"] == 3:
                raise RuntimeError("fake failure")
            return await original(**kw)

        patch.setattr(i2v, "generate_clip", fail_last)
        compose = AsyncMock()
        patch.setattr(GenerationOrchestrator, "recompose_final", compose)
        assert (await c.post(url + "/refresh", json={"plan_id": plan["plan_id"]})).status_code == 202
        compose.assert_not_called()
        data = (await c.get(url)).json()
        assert data["status"] == "completed" and data["final_stale"]
        assert [s["current_version"] for s in data["shots"]] == [1, 2, 1]
        assert any("已完成 1/3 项" in str(e) and "重拍镜头 3" in str(e) for e in data["events"])
        assert len((await c.get(url + "/refresh-plan")).json()["items"]) == 2


@pytest.mark.asyncio
async def test_old_final_stays_flagged_until_recomposed_and_picked_input_is_public(web_env, monkeypatch):
    c = web_env["client"]
    monkeypatch.setattr(get_settings(), "first_frame_candidates", 2)
    result = await c.post("/api/v1/web/projects", json={"theme": "旧成片"})
    pid = result.json()["id"]
    url = f"/api/v1/web/projects/{pid}"
    await c.post(url + "/plans/1/select")
    assert (await c.post(url + "/clips/0/frames", json={"n": 2})).status_code == 202
    assert (await c.post(url + "/clips/0/frames/pick", json={"n": 2})).status_code == 200
    await c.post(url + "/generate")
    for i in [0, 1]:
        await c.post(f"{url}/clips/{i}/review", json={"action": "continue"})
    cid = "web:" + pid
    store = web_env["store"]
    review = (await store.get(cid)).payload["completed_review"]
    del review["composed_from"]
    await store.save(cid, completed_review=review)
    assert (await c.get(url + "/refresh-plan")).json()["items"] == []
    await c.post(url + "/clips/0/reshoot", json={"note": "拉远镜头"})
    for n in (2, 1):
        chosen = await c.post(f"{url}/clips/0/versions/{n}/select")
        assert chosen.json()["final_stale"] is True
    plan = (await c.get(url + "/refresh-plan")).json()
    assert [i["kind"] for i in plan["items"]] == ["recompose"]
    monkeypatch.setattr(get_settings(), "project_budget_cny", 0.01)
    assert (await c.post(url + "/refresh", json={"plan_id": plan["plan_id"]})).status_code == 402
    monkeypatch.setattr(get_settings(), "project_budget_cny", 0)
    assert (await c.post(url + "/refresh", json={"plan_id": plan["plan_id"]})).status_code == 202
    detail = await c.get(url)
    assert detail.json()["final_stale"] is False
    assert detail.json()["shots"][0]["versions"][0]["inputs"]["first_frame"] == "picked:#2"
    assert str(web_env["output_dir"]) not in detail.text
    assert (await store.get(cid)).payload["completed_review"]["composed_from"] == {"1": 1, "2": 1}


@pytest.mark.asyncio
async def test_refresh_is_workspace_scoped(web_env, monkeypatch):
    c = web_env["client"]
    base = "/api/v1/web/projects"
    pid = (await c.post(base, json={"theme": "工作区隔离"})).json()["id"]
    monkeypatch.setattr(web_api, "current_workspace", lambda: "other")
    assert (await c.get(f"{base}/{pid}/refresh-plan")).status_code == 404
    assert (await c.post(f"{base}/{pid}/refresh", json={"plan_id": "wrong"})).status_code == 404
