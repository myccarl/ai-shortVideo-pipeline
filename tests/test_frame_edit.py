"""Stills from takes and edited opening images, through the real web API with the fake pipeline."""
from pathlib import Path

import pytest
from PIL import Image

import layers.L3_visual.image_to_video as i2v
from api import frames_api
from config.settings import get_settings
from layers.L3_visual.providers.image_backends import backends
from services.accounts import usage
from services.generation import frame_edit
from tests.test_product_subjects import create, pipeline_spy, product  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401


@pytest.fixture
def client(web_env):
    from api import materials_api

    c = web_env["client"]
    c._transport.app.include_router(frames_api.router)
    c._transport.app.include_router(materials_api.router)
    return c


async def shot_project(c, *products, finish=True):
    url = await create(c, *products)
    ready = (await c.post(url + "/plans/1/select")).json()
    assert (await c.post(url + "/generate")).status_code == 202
    for i in range(len(ready["shots"]) if finish else 0):
        await c.post(f"{url}/clips/{i}/review", json={"action": "continue"})
    return url


async def grab(c, url, index=0, **body):
    return await c.post(f"{url}/clips/{index}/frames/grab", json={"shot": 0, "version": 1, "time_sec": 1.0, **body})


async def edit(c, url, n, note="把杯子换成白色", cost=None, index=0):
    cost = frames_api.GenerationOrchestrator.frame_options_cost(1) if cost is None else cost
    return await c.post(f"{url}/clips/{index}/frames/{n}/edit", json={"note": note, "estimated_cost_cny": cost})


async def buy(c, url, action="reshoot", note="从选定的首帧重拍", index=0, **extra):
    body = {"note": note, "candidates": 1, **extra}
    q = (await c.post(f"{url}/clips/{index}/take-quote", json={"action": action, **body})).json()
    r = await c.post(f"{url}/clips/{index}/reshoot", json={
        **body, "quote_id": q["quote_id"], "max_cost_cny": q["total_cny"], "request_id": f"r-{q['quote_id'][:9]}"})
    assert r.status_code == 202, r.text
    return q


@pytest.mark.asyncio
@pytest.mark.parametrize("budgeted", [True, False])
async def test_still_edit_and_retake_after_the_final_video(client, web_env, monkeypatch, pipeline_spy, budgeted):
    monkeypatch.setattr(get_settings(), "take_budget_enabled", budgeted)
    c = client
    url = await shot_project(c)
    before = (await c.get(url)).json()
    r = await grab(c, url)
    assert r.status_code == 200, r.text
    d, n = r.json()["project"], r.json()["n"]
    still = d["shots"][0]["frame_options"][-1]
    assert still["n"] == n and still["cost_cny"] == 0
    assert still["origin"] == {"type": "grab", "shot": 0, "version": 1, "time": 1.0}
    assert d["cost"]["spent_cny"] == before["cost"]["spent_cny"] and d["status"] == "completed"
    assert str(web_env["output_dir"]) not in r.text
    assert (await c.get(still["url"])).status_code == 200

    r = await edit(c, url, n)
    assert r.status_code == 202, r.text
    d = (await c.get(url)).json()
    made = d["shots"][0]["frame_options"][-1]
    assert made["origin"] == {"type": "edit", "from": n} and made["note"] == "把杯子换成白色"
    assert len(d["shots"][0]["frame_options"]) == 2  # the still is kept
    unit = frames_api.GenerationOrchestrator.frame_options_cost(1)
    assert d["cost"]["spent_cny"] == pytest.approx(before["cost"]["spent_cny"] + unit)
    assert d["status"] == "completed" and not d["final_stale"]

    # choosing it changes nothing that is already made
    old_frame = before["shots"][0]["first_frame_url"]
    assert (await c.post(url + "/clips/0/frames/pick", json={"n": made["n"]})).status_code == 200
    d = (await c.get(url)).json()
    assert d["shots"][0]["frame_pick_next"] and d["shots"][0]["first_frame_url"] == old_frame
    assert not d["final_stale"] and (await c.get(url + "/refresh-plan")).json()["items"] == []

    used = []
    real = i2v.generate_clip

    async def spy(**kw):
        used.append((kw["first_frame_path"], kw["kling_prompt"]))
        return await real(**kw)

    pipeline_spy.setattr(i2v, "generate_clip", spy)
    if budgeted:
        q = await buy(c, url)
        assert q["source"] == "picked" and q["image_cny"] == 0
    else:
        assert (await c.post(url + "/clips/0/reshoot", json={"note": "从选定的首帧重拍"})).status_code == 202
    d = (await c.get(url)).json()
    assert Path(used[0][0]).name == f"clip_01_frame_v{made['n']}.png"
    assert "从选定的首帧重拍" not in used[0][1]  # the reason is a label, not a prompt
    s = d["shots"][0]
    assert s["versions"][-1]["inputs"]["first_frame"] == f"picked:#{made['n']}" and s["current_version"] == 1
    d = (await c.post(url + "/clips/0/versions/2/select")).json()
    assert d["final_stale"] and not d["shots"][0]["frame_pick_next"]
    assert d["shots"][0]["first_frame_url"] == made["url"]


@pytest.mark.asyncio
async def test_still_for_the_next_shot_and_a_passed_one_in_review(client):
    c = client
    url = await shot_project(c, finish=False)
    r = await grab(c, url, index=1, time_sec=599)  # past the end means the last picture
    assert r.status_code == 200, r.text
    opt = r.json()["project"]["shots"][1]["frame_options"][0]
    assert opt["origin"]["shot"] == 0 and 0 < opt["origin"]["time"] < 60
    assert (await c.post(url + "/clips/1/frames/pick", json={"n": opt["n"]})).status_code == 200
    await c.post(url + "/clips/0/review", json={"action": "continue"})
    d = (await c.get(url)).json()
    assert d["shots"][1]["versions"][0]["inputs"]["first_frame"] == f"picked:#{opt['n']}"
    # shot 1 has passed: it can be given a still, but not paid new options outside a retake
    n = (await grab(c, url)).json()["n"]
    assert (await c.post(url + "/clips/0/frames/pick", json={"n": n})).status_code == 200
    assert (await c.post(url + "/clips/0/frames", json={"n": 1})).status_code == 400
    assert (await c.post(url + "/clips/0/frames/pick", json={"n": 0})).status_code == 200
    assert not (await c.get(url)).json()["shots"][0]["frame_pick_next"]


@pytest.mark.asyncio
async def test_rejections_never_charge(client, web_env, monkeypatch):
    c = client
    url = await create(c)
    assert (await grab(c, url)).status_code == 400  # no storyboard yet
    await c.post(url + "/plans/1/select")
    assert (await grab(c, url)).status_code == 404  # nothing shot yet
    await c.post(url + "/generate")
    n = (await grab(c, url)).json()["n"]
    for body, code in [({"version": 9}, 404), ({"shot": 9}, 404), ({"time_sec": -1}, 422)]:
        assert (await grab(c, url, **body)).status_code == code
    assert (await grab(c, url, index=9)).status_code == 404
    spent = (await c.get(url)).json()["cost"]["spent_cny"]
    assert (await edit(c, url, 99)).status_code == 404
    assert (await edit(c, url, n, cost=0.01)).status_code == 409
    assert (await edit(c, url, n, note="  ")).status_code == 422
    monkeypatch.setattr(get_settings(), "visual_image_provider", "atlara")  # ignores a reference image
    assert (await edit(c, url, n)).status_code == 400
    assert not (await c.get(url)).json()["shots"][0]["frame_editable"]
    monkeypatch.setattr(get_settings(), "visual_image_provider", "kling_image3")
    monkeypatch.setattr(get_settings(), "project_budget_cny", 0.01)
    assert (await edit(c, url, n)).status_code == 402
    monkeypatch.setattr(get_settings(), "project_budget_cny", 0)

    held = (await usage.summary())

    async def broken(**kw):
        raise RuntimeError("supplier down")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(i2v, "generate_image", broken)
        assert (await edit(c, url, n)).status_code == 202
    d = (await c.get(url)).json()
    assert d["status"] == "reviewing" and "supplier down" in d["error"]
    assert d["cost"]["spent_cny"] == spent and len(d["shots"][0]["frame_options"]) == 1
    assert await usage.summary() == held


@pytest.mark.asyncio
async def test_outdated_goods_must_be_synced_before_choosing(client, monkeypatch):
    c = client
    a = product()
    url = await shot_project(c, a)
    n = (await grab(c, url)).json()["n"]
    from services.ecom import library
    from tests.test_ecom_web import _png

    library.update_product(a, {"title": "新杯"}, [("cup.png", _png((9, 90, 200)))])
    r = await c.post(url + "/clips/0/frames/pick", json={"n": n})
    if r.status_code == 200:
        pytest.fail("a retake would silently drop this image")
    assert "同步" in r.json()["detail"]


@pytest.mark.asyncio
async def test_following_the_previous_shot_ignores_a_picked_image(client, web_env):
    c = client
    url = await shot_project(c)
    d = (await c.get(url)).json()
    n = (await grab(c, url, index=1)).json()["n"]
    await c.post(url + "/clips/1/frames/pick", json={"n": n})
    if d["shots"][1]["first_frame_source"] != "chain":
        cid = "web:" + url.rsplit("/", 1)[1]
        review = (await web_env["store"].get(cid)).payload["completed_review"]
        review["enriched_clips"][1]["first_frame_source"] = "chain"
        await web_env["store"].save(cid, completed_review=review)
    q = await c.post(url + "/clips/1/take-quote", json={
        "action": "reshoot", "note": "", "candidates": 1, "rechain": True})
    assert q.status_code == 200 and q.json()["source"] == "chain"


def test_edit_support_is_declared_by_each_model(monkeypatch):
    cfg = get_settings()
    assert {n for n, b in backends().items() if b.name == n and b.edits(cfg)} >= {"kling_image3", "openrouter", "wanyou"}
    for name, ok in [("kling_image3", True), ("kling", False), ("uberllm", False), ("atlascloud", False)]:
        monkeypatch.setattr(cfg, "visual_image_provider", name)
        assert frame_edit.editor_ready() is ok
    monkeypatch.setattr(cfg, "visual_image_provider", "pixelrouter")
    for on in (True, False):
        monkeypatch.setattr(cfg, "pixelrouter_upload_references", on)
        assert frame_edit.editor_ready() is on


@pytest.mark.asyncio
async def test_edit_sends_the_source_image_and_never_reuses_a_file(tmp_path, monkeypatch):
    src = tmp_path / "clip_01_frame_v1.png"
    Image.new("RGB", (9, 16)).save(src)
    (tmp_path / "clip_01_frame_v2.png").write_bytes(b"left by a failed batch")
    review = {"output_dir": str(tmp_path), "enriched_clips": [{"clip_no": 1, "frame_options": [{"n": 1, "path": str(src)}]}]}
    sent = {}

    async def fake(**kw):
        sent.update(kw)
        Path(kw["output_path"]).write_bytes(src.read_bytes())

    monkeypatch.setattr(i2v, "generate_image", fake)
    rec = await frame_edit.draw(review, 0, 1, "天空换成黄昏", "9:16")
    assert rec["n"] == 3 and sent["character_ref_path"] == str(src)
    assert sent["prompt"].endswith("天空换成黄昏") and sent["aspect_ratio"] == "9:16"
    assert len(review["enriched_clips"][0]["frame_options"]) == 1
