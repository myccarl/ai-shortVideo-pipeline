"""Product subjects through the real web API, isolated SQLite and the fake pipeline."""
from pathlib import Path

import pytest

import layers.L3_visual.image_to_video as i2v
from config.settings import get_settings
from layers.L3_visual.providers import registry
from services.accounts.context import Principal, reset_current, set_current
from services.ecom import library
from services.generation import subjects
from services.generation.orchestrator import GenerationOrchestrator
from tests.test_ecom_web import _png
from tests.test_web_api import web_env  # noqa: F401

BASE = "/api/v1/web/projects"


@pytest.fixture
def pipeline_spy(web_env):
    # Restore spies *before* web_env uninstalls its fakes. A normal monkeypatch
    # fixture tears down afterwards and would put the fake generator back.
    with pytest.MonkeyPatch.context() as patch:
        yield patch


def product(title="随行杯"):
    return library.create_product({"title": title}, [("cup.png", _png())], extra={"appearance": "蓝色弧形杯柄"})["id"]


async def create(client, *ids):
    r = await client.post(BASE, json={"theme": "杯子展示", "product_ids": ids})
    assert r.status_code == 201
    assert [s["id"] for s in r.json()["subjects"]] == list(ids)
    assert "image_paths" not in r.text
    return BASE + "/" + r.json()["id"]


@pytest.mark.asyncio
async def test_scope_and_assignment(web_env):
    c = web_env["client"]
    token = set_current(Principal("another"))
    try:
        foreign = product()
    finally:
        reset_current(token)
    a, b = product(), product("旅行袋")
    for ids, code in [([foreign], 400), (["p_0000000000"], 400), ([a] * 4, 422)]:
        assert (await c.post(BASE, json={"theme": "商品", "product_ids": ids})).status_code == code
    url = await create(c, a)
    assert (await c.put(url + "/products", json={"product_ids": [foreign]})).status_code == 400
    assert (await c.put(url + "/products", json={"product_ids": [a, b]})).status_code == 200
    ready = (await c.post(url + "/plans/1/select")).json()
    assert [s["subject_refs"] for s in ready["shots"]] == [[], []]
    assert ready["subjects"][0]["appearance"] == "蓝色弧形杯柄"
    assert ready["subjects"][0]["kind"] == "product"
    assert not ready["subjects"][0]["stale"]
    shot = url + "/shots/0"
    for patch, refs in [
        ({"subject_refs": [a, b, a]}, [a, b]),
        ({"subject_refs": None}, [a, b]),
        ({"subject_refs": []}, []),
        ({"visual_prompt": "特写@旅行袋 和 @随行杯"}, [b, a]),
        ({"visual_prompt": "特写@随行杯", "subject_refs": []}, []),
    ]:
        r = await c.patch(shot, json=patch)
        assert r.status_code == 200 and r.json()["shot"]["subject_refs"] == refs
    assert (await c.patch(shot, json={"subject_refs": [foreign]})).status_code == 400
    alone = (await c.put(url + "/products", json={"product_ids": [b]})).json()
    assert [s["subject_refs"] for s in alone["shots"]] == [[b], [b]]
    assert (await c.patch(shot, json={"subject_refs": [a]})).status_code == 400


@pytest.mark.asyncio
async def test_price_keeps_subject_current_but_same_name_image_change_is_stale(web_env, monkeypatch):
    c = web_env["client"]
    pid = product()
    url = await create(c, pid)
    ready = (await c.post(url + "/plans/1/select")).json()
    version = ready["subjects"][0]["version"]
    assert (await c.post(url + "/generate")).status_code == 202

    # Advance the clock for the price edit, then replace the photo in that same second.
    monkeypatch.setattr(library, "_now", lambda: "2099-01-01T00:00:00+00:00")
    library.update_product(pid, {"price": "39"})
    priced = (await c.get(url)).json()
    assert priced["subjects"][0]["latest_version"] == version
    assert not priced["subjects"][0]["stale"]
    assert priced["shots"][0]["subject_stale"] == []

    library.update_product(pid, {}, [("cup.png", _png((30, 210, 170)))])
    changed = (await c.get(url)).json()
    assert changed["subjects"][0]["latest_version"] != version
    assert changed["subjects"][0]["stale"]
    assert changed["shots"][0]["subject_stale"] == [pid]


@pytest.mark.asyncio
async def test_snapshot_and_active_take_lifecycle(web_env, pipeline_spy):
    c, store = web_env["client"], web_env["store"]
    a = product()
    url = await create(c, a)
    cid = "web:" + url.split("/")[-1]
    ready = (await c.post(url + "/plans/1/select")).json()
    assert all(s["subject_refs"] == [a] for s in ready["shots"])
    assert "image_paths" not in str(ready)
    review = (await store.get(cid)).payload["prepared_storyboard"]
    old = review["subjects"][0]
    assert Path(old["image_paths"][0]).read_bytes() == _png()
    assert (await c.patch(url + "/shots/1", json={"subject_refs": []})).status_code == 200
    used = []
    orig = i2v.generate_clip

    async def spy(**kwargs):
        used.append(kwargs)
        return await orig(**kwargs)

    pipeline_spy.setattr(i2v, "generate_clip", spy)
    assert (await c.post(url + "/generate")).status_code == 202
    assert (await c.put(url + "/products", json={"product_ids": []})).status_code == 400
    assert (await c.patch(url + "/shots/0", json={"subject_refs": []})).status_code == 400
    first = (await store.get(cid)).payload["pending_visual_clip_review"]["enriched_clips"][0]
    assert first["versions"][0]["subject_versions"] == {a: old["version"]}
    assert first["image_prompt"] == ready["shots"][0]["image_prompt"]
    image = _png((30, 210, 170))
    library.update_product(a, {"title": "新杯"}, [("new.png", image)])
    assert Path(old["image_paths"][0]).read_bytes() == _png()
    changed = (await c.get(url)).json()
    assert [s["subject_stale"] for s in changed["shots"]] == [[a], []]
    subject = changed["subjects"][0]
    assert subject["stale"] and subject["version"] == old["version"] != subject["latest_version"]
    assert subject["title"] == "随行杯"
    assert (await c.post(url + "/clips/0/review", json={"action": "regenerate", "note": "换成商品的新图"})).status_code == 202
    assert Path(used[-1]["ref_image_paths"][0]).read_bytes() == image
    assert "新杯" in used[-1]["image_prompt"]
    fresh = (await c.get(url)).json()
    assert not fresh["subjects"][0]["stale"] and fresh["shots"][0]["subject_stale"] == []
    await c.post(url + "/clips/0/review", json={"action": "continue"})
    assert not used[-1].get("ref_image_paths") and "新杯" not in used[-1]["kling_prompt"]
    library.update_product(a, {"title": "旅行杯"})
    synced = (await c.post(url + "/products/refresh")).json()
    assert not synced["subjects"][0]["stale"]
    assert synced["subjects"][0]["version"] != subject["latest_version"]
    assert [s["subject_stale"] for s in synced["shots"]] == [[a], []]
    library.update_product(a, {}, [("same.png", _png())])
    assert (await c.post(url + "/clips/0/reshoot", json={"note": "换成商品的新图"})).status_code == 202
    assert Path(used[-1]["ref_image_paths"][0]).read_bytes() == _png()
    locked = (await c.get(url)).json()["shots"][0]
    assert locked["current_version"] == 2 and locked["subject_stale"] == [a]
    for v, stale in [(3, []), (1, [a]), (3, [])]:
        switched = (await c.post(url + f"/clips/0/versions/{v}/select")).json()
        assert switched["shots"][0]["subject_stale"] == stale
    await c.post(url + "/clips/1/review", json={"action": "continue"})
    library.update_product(a, {"title": "保温旅行杯"})
    final = (await c.get(url)).json()
    assert final["status"] == "completed" and not final["final_stale"]
    assert final["shots"][0]["subject_stale"] == [a]
    library.delete_product(a)
    assert (await c.get(url)).json()["shots"][0]["subject_stale"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,with_product,character", [(True, True, False), (False, True, False),
                                                         (True, True, True), (True, False, False)])
async def test_generation_inputs(web_env, pipeline_spy, enabled, with_product, character):
    c = web_env["client"]
    pipeline_spy.setattr(get_settings(), "product_ref_in_first_frame", enabled)
    ids = [product()] if with_product else []
    url = await create(c, *ids)
    detail = (await c.post(url + "/plans/1/select")).json()
    cid = "web:" + url.split("/")[-1]
    review = (await web_env["store"].get(cid)).payload["prepared_storyboard"]
    main = review["subjects"][0]["image_paths"][0] if ids else None
    limit = registry.get_capabilities(review["video_provider"]).max_ref_images
    if character:
        review.update(character_ref_path="hero.png", ref_image_paths=["hero.png"] * limit)
        await web_env["store"].save(cid, prepared_storyboard=review)
    if not ids:
        assert detail["subjects"] == []
        assert all(s["subject_refs"] == s["subject_stale"] == [] for s in detail["shots"])

    frames, videos = [], []
    frame, clip = i2v.generate_first_frame_options, i2v.generate_clip

    async def frame_spy(prompt, **kwargs):
        frames.append((prompt, kwargs))
        return await frame(prompt, **kwargs)

    async def clip_spy(**kwargs):
        videos.append(kwargs)
        return await clip(**kwargs)

    pipeline_spy.setattr(i2v, "generate_first_frame_options", frame_spy)
    pipeline_spy.setattr(i2v, "generate_clip", clip_spy)
    assert (await c.post(url + "/clips/0/frames", json={"n": 1})).status_code == 202
    assert (await c.post(url + "/generate")).status_code == 202
    expected = "hero.png" if character else main if enabled else None
    video = videos[0]
    assert frames[0][1]["character_ref_path"] == video["character_ref_path"] == expected
    assert frames[0][0] == video["image_prompt"]
    if ids:
        assert video["ref_image_paths"] == ([main] + review["ref_image_paths"])[:limit]
        assert all("随行杯 蓝色弧形杯柄" in video[k] for k in ("image_prompt", "kling_prompt"))
    else:
        assert "ref_image_paths" not in video
        for key in ("image_prompt", "kling_prompt"):
            assert video[key] == detail["shots"][0][key]


def test_ref_limits_and_legacy_versions():
    items = [{"id": x, "title": x, "appearance": "长" * 300, "image_paths": [x, x + "2"]} for x in "abc"]
    assert subjects.video_refs(items, ["role"], 0) == []
    assert subjects.video_refs(items, ["role"], 4) == ["a", "b", "c", "a2"]
    assert subjects.video_refs([], ["role"], 1) == ["role"]
    assert len(subjects.prompt("a", items)) - 1 <= 120
    assert GenerationOrchestrator.subject_stale({"enriched_clips": [{"versions": [{"n": 1}]}]}, 0) == []


@pytest.mark.asyncio
async def test_sync_unpicks_only_changed_shots_without_deleting_paid_frames(web_env):
    c = web_env["client"]
    a, b = product(), product("旅行袋")
    url = await create(c, a, b)
    await c.post(url + "/plans/1/select")
    for i, pid in enumerate([a, b]):
        assert (await c.patch(url + f"/shots/{i}", json={"subject_refs": [pid]})).status_code == 200
        assert (await c.post(url + f"/clips/{i}/frames", json={"n": 1})).status_code == 202
        assert (await c.post(url + f"/clips/{i}/frames/pick", json={"n": 1})).status_code == 200
    library.update_product(a, {}, [("same.png", _png((30, 200, 190)))])
    before = (await c.get(url)).json()
    assert [s["stale"] for s in before["subjects"]] == [True, False]
    assert [s["frame_pick"] for s in before["shots"]] == [1, 1]
    result = (await c.post(url + "/products/refresh")).json()
    assert [s["subject_refs"] for s in result["shots"]] == [[a], [b]]
    assert [s["frame_pick"] for s in result["shots"]] == [0, 1]
    assert all(len(s["frame_options"]) == 1 for s in result["shots"])
    assert all(not s["subject_stale"] for s in result["shots"])
