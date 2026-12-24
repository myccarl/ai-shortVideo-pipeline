"""Places and props on the canvas, through the real web API with the fake pipeline."""
from pathlib import Path

import pytest

import layers.L3_visual.image_to_video as i2v
from api import materials_api
from config.settings import get_settings
from services.accounts.context import Principal, reset_current, set_current
from services.generation import frame_review, graph, graph_store, materials, subjects
from tests.test_ecom_web import _b64, _png
from tests.test_product_subjects import BASE, create, pipeline_spy, product  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401

LIB = "/api/v1/web/materials"


@pytest.fixture
def client(web_env):
    c = web_env["client"]
    c._transport.app.include_router(materials_api.router)
    return c


async def material(c, kind="place", title="海边露台", color=(15, 15, 18)):
    r = await c.post(LIB, json={"kind": kind, "title": title, "appearance": "白色石墙",
                                "images": [{"filename": "a.png", "data_base64": _b64(_png(color))}]})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def replace_image(c, mid, color):
    r = await c.patch(f"{LIB}/{mid}", json={"images": [{"filename": "a.png", "data_base64": _b64(_png(color))}]})
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_library(client):
    mid = await material(client)
    assert [m["id"] for m in (await client.get(LIB)).json()["materials"]] == [mid]
    assert (await client.get(f"{LIB}/{mid}/images/0")).content == _png()
    bad = {"kind": "place", "title": "x", "images": [{"filename": "a.png", "data_base64": _b64(b"not an image at all")}]}
    assert (await client.post(LIB, json=bad)).status_code == 400
    assert (await client.post(LIB, json={**bad, "kind": "hat"})).status_code == 422
    assert (await client.post(LIB, json={**bad, "images": []})).status_code == 422
    assert (await client.get(LIB + "/m_0000000000/images/0")).status_code == 404
    assert (await client.patch(LIB + "/..%2Fx", json={})).status_code in (400, 404)
    token = set_current(Principal("another"))
    try:
        assert materials.listing() == []
        with pytest.raises(LookupError):
            materials.image_path(mid, 0)
    finally:
        reset_current(token)
    assert (await client.delete(f"{LIB}/{mid}")).status_code == 204
    assert (await client.get(LIB)).json()["materials"] == []


@pytest.mark.asyncio
async def test_connects_shots_and_survives_product_changes(client, web_env):
    a, b = product(), product("旅行袋")
    url = await create(client, a)
    place, prop = await material(client), await material(client, "prop", "藤编篮")
    assert (await client.put(f"{url}/materials/{place}", json={})).status_code == 400  # no storyboard yet
    await client.post(url + "/plans/1/select")
    await client.patch(url + "/shots/1", json={"visual_prompt": "桌上放着藤编篮"})
    # a lone place goes everywhere, a prop only where the text names it
    await client.put(f"{url}/materials/{place}", json={})
    d = (await client.put(f"{url}/materials/{prop}", json={})).json()
    assert [s["kind"] for s in d["subjects"]] == ["product", "place", "prop"]
    assert "image_paths" not in str(d)
    assert [s["subject_refs"] for s in d["shots"]] == [[a, place], [a, place, prop]]
    d = (await client.put(f"{url}/materials/{prop}", json={"shots": [0]})).json()
    assert [s["subject_refs"] for s in d["shots"]] == [[a, place, prop], [a, place]]
    assert (await client.put(f"{url}/materials/{prop}", json={"shots": [9]})).status_code == 400
    # naming a prop adds it and keeps the rest
    r = (await client.patch(url + "/shots/1", json={"visual_prompt": "特写@藤编篮"})).json()
    assert r["shot"]["subject_refs"] == [a, place, prop]
    d = (await client.put(url + "/products", json={"product_ids": [b]})).json()
    assert [s["subject_refs"] for s in d["shots"]] == [[b, place, prop]] * 2
    assert [s["id"] for s in d["subjects"]] == [b, place, prop]
    d = (await client.delete(f"{url}/materials/{place}")).json()
    assert [s["subject_refs"] for s in d["shots"]] == [[b, prop]] * 2
    assert (await client.delete(f"{url}/materials/{place}")).status_code == 404
    assert (await client.delete(f"{url}/materials/{b}")).status_code == 404


@pytest.mark.asyncio
async def test_change_marks_only_connected_shots_and_quotes_redo(client, web_env, pipeline_spy):  # noqa: F811
    url = await create(client)
    cid = "web:" + url.split("/")[-1]
    await client.post(url + "/plans/1/select")
    place, prop = await material(client), await material(client, "prop", "藤编篮")
    await client.put(f"{url}/materials/{place}", json={"shots": [0]})
    used = []
    orig = i2v.generate_clip

    async def spy(**kwargs):
        used.append(kwargs)
        return await orig(**kwargs)

    pipeline_spy.setattr(i2v, "generate_clip", spy)
    await client.post(url + "/generate")
    for i in range(2):
        await client.post(f"{url}/clips/{i}/review", json={"action": "continue"})
    d = (await client.get(url)).json()
    assert d["status"] == "completed"
    assert "场景：海边露台 白色石墙" in used[0]["kling_prompt"] and "场景：" not in used[1]["kling_prompt"]
    assert Path(used[0]["ref_image_paths"][0]).read_bytes() == _png()
    assert (await client.get(url + "/refresh-plan")).json()["items"] == []

    async def plan():
        return [(i["kind"], i.get("index"), i["reasons"]) for i in (await client.get(url + "/refresh-plan")).json()["items"]]

    await replace_image(client, place, (200, 30, 30))
    assert await plan() == [("reshoot", 0, ["material"]), ("recompose", None, ["final"])]
    # a prop added to a finished video: the chosen shot does not show it yet
    d = (await client.put(f"{url}/materials/{prop}", json={"shots": [1]})).json()
    assert [s["subject_stale"] for s in d["shots"]] == [[place], [prop]]
    assert [p[:2] for p in await plan()] == [("reshoot", 0), ("reshoot", 1), ("recompose", None)]
    review = (await web_env["store"].get(cid)).payload["completed_review"]
    latest = subjects.latest_versions(review["subjects"])
    stored = graph_store._as_graph(graph_store._snapshot(review, latest), latest)
    assert graph.stale(stored).keys() == graph.stale(graph.build(review, latest)).keys() == {"shot:0", "shot:1"}

    quote = (await client.get(url + "/refresh-plan")).json()
    assert (await client.post(url + "/refresh", json={"plan_id": quote["plan_id"]})).status_code == 202
    d = (await client.get(url)).json()
    assert d["status"] == "completed" and all(not s["subject_stale"] for s in d["shots"])
    assert Path(used[2]["ref_image_paths"][0]).read_bytes() == _png((200, 30, 30))
    assert "道具：藤编篮" in used[3]["kling_prompt"] and "user revision" not in used[3]["kling_prompt"]
    assert await plan() == []
    # deleting it from the library leaves this project alone
    await client.delete(f"{LIB}/{place}")
    assert [s["stale"] for s in (await client.get(url)).json()["subjects"]] == [False, False]


def item(kind, name, n=1):
    prefix = "p_" if kind == "product" else "m_"
    return {"id": prefix + name, "kind": kind, "title": name, "appearance": "", "version": "1",
            "image_paths": [f"{name}{i}" for i in range(n)]}


def test_reference_slots_and_scoring():
    goods, place, prop = item("product", "杯", 3), item("place", "露台", 2), item("prop", "篮")
    items = [place, prop, goods]
    assert subjects.video_refs(items, ["hero", "side"], 4) == ["杯0", "hero", "露台0", "篮0"]
    assert subjects.video_refs(items, ["hero", "side"], 8) == ["杯0", "hero", "露台0", "篮0", "杯1", "杯2", "side", "露台1"]
    assert subjects.video_refs([place], [], 0) == []
    assert subjects.frame_ref(items, {}, True) == "杯0"
    assert subjects.frame_ref([place], {}, True) == "露台0"
    assert subjects.prompt("a", items) == "a，商品：杯，场景：露台，道具：篮"
    get = get_settings()
    clip = {"subject_refs": [s["id"] for s in items]}
    if get.frame_review_enabled:
        assert frame_review.unit_quote(clip, {}) == frame_review.unit_quote({"subject_refs": ["p_x"]}, {})


@pytest.mark.asyncio
async def test_only_products_are_scored():
    result = await frame_review.evaluate({"n": 1, "simulated": True}, "", [item("place", "露台"), item("product", "杯")], None)
    assert [p["title"] for p in result["products"]] == ["杯"]
