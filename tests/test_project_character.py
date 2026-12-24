"""The lead character as a versioned input of a web project (fake pipeline, no paid calls)."""
import base64

import pytest

import layers.L3_visual.image_to_video as i2v
from config.settings import get_settings
from services.generation import graph, roles
from tests.test_ecom_web import _png
from tests.test_web_api import web_env  # noqa: F401

BASE = "/api/v1/web/projects"
LIB = "/api/v1/web/characters"


async def portrait(client, key, color):
    data = base64.b64encode(_png(color)).decode()
    r = await client.post(f"{LIB}/{key}/assets", json={"view": "front", "filename": "f.png", "data_base64": data})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def swap_portrait(client, key, old, color):
    new = await portrait(client, key, color)
    r = await client.patch(f"/api/v1/web/character-assets/{old}", json={"enabled": False})
    assert r.status_code == 200, r.text
    return new


async def start(client):
    r = await client.post(LIB, json={"display_name": "阿宁", "visual_tags": "short hair", "description": "咖啡店主"})
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    asset = await portrait(client, key, (200, 40, 40))
    r = await client.post(BASE, json={"theme": "手冲咖啡", "character": key})
    assert r.status_code == 201, r.text
    url = f"{BASE}/{r.json()['id']}"
    ready = await client.post(url + "/plans/1/select")
    assert ready.status_code == 200, ready.text
    return url, key, asset, ready.json()


async def finish(client, url, shots):
    assert (await client.post(url + "/generate")).status_code == 202
    for i in range(shots):
        assert (await client.post(f"{url}/clips/{i}/review", json={"action": "continue"})).status_code == 202
    done = (await client.get(url)).json()
    assert done["status"] == "completed"
    return done


@pytest.mark.asyncio
async def test_new_portrait_flags_quotes_and_redoes_the_shots(web_env):
    c = web_env["client"]
    used = []
    with pytest.MonkeyPatch.context() as patch:
        real = i2v.generate_clip

        async def spy(**kw):
            used.append(kw)
            return await real(**kw)

        patch.setattr(i2v, "generate_clip", spy)
        patch.setattr(get_settings(), "first_frame_strategy", "fresh")
        url, key, asset, ready = await start(c)
        person = ready["character"]
        assert (person["title"], person["description"], person["stale"], person["one_off"]) == ("阿宁", "咖啡店主", False, False)
        assert "path" not in str(person)
        done = await finish(c, url, len(ready["shots"]))
        assert not any(s["character_stale"] for s in done["shots"])
        assert (await c.get(url + "/refresh-plan")).json()["items"] == []

        await swap_portrait(c, key, asset, (20, 90, 200))
        changed = (await c.get(url)).json()
        assert changed["character"]["stale"] and all(s["character_stale"] for s in changed["shots"])
        assert (await c.get(url + "/character/image")).content == _png((200, 40, 40))
        assert (await c.get(url + "/character/image?look=latest")).content == _png((20, 90, 200))

        plan = (await c.get(url + "/refresh-plan")).json()
        assert [i["reasons"] for i in plan["items"]] == [["character"]] * len(ready["shots"]) + [["final"]]
        assert plan["total_cny"] > 0
        before = len(used)
        assert (await c.post(url + "/refresh", json={"plan_id": plan["plan_id"]})).status_code == 202
        made = used[before:]
        assert len(made) == len(ready["shots"])
        for kw in made:
            with open(kw["character_ref_path"], "rb") as f:
                assert f.read() == _png((20, 90, 200))
            assert "定妆照" not in kw["image_prompt"] + kw["kling_prompt"]
        fresh = (await c.get(url)).json()
        assert fresh["status"] == "completed" and not fresh["character"]["stale"]
        assert not any(s["character_stale"] for s in fresh["shots"])
        assert (await c.get(url + "/refresh-plan")).json()["items"] == []
        # going back to the first take brings the old look back, and it is flagged again
        back = (await c.post(url + "/clips/0/versions/1/select")).json()
        assert [s["character_stale"] for s in back["shots"]][:2] == [True, False]


@pytest.mark.asyncio
async def test_sync_before_shooting_is_free_and_drops_old_picks(web_env):
    c = web_env["client"]
    url, key, asset, ready = await start(c)
    assert (await c.post(url + "/clips/0/frames", json={"n": 1})).status_code == 202
    assert (await c.post(url + "/clips/0/frames/pick", json={"n": 1})).status_code == 200
    await swap_portrait(c, key, asset, (20, 90, 200))
    before = (await c.get(url)).json()
    assert before["character"]["stale"] and before["shots"][0]["frame_pick"] == 1
    r = await c.post(url + "/character/refresh")
    assert r.status_code == 200, r.text
    synced = r.json()
    assert not synced["character"]["stale"]
    assert synced["shots"][0]["frame_pick"] == 0 and len(synced["shots"][0]["frame_options"]) == 1
    assert synced["cost"]["spent_cny"] == before["cost"]["spent_cny"]


@pytest.mark.asyncio
async def test_renaming_or_deleting_the_character_never_flags_shots(web_env):
    c = web_env["client"]
    url, key, asset, ready = await start(c)
    await finish(c, url, len(ready["shots"]))
    assert (await c.patch(f"{LIB}/{key}", json={"display_name": "阿宁二号"})).status_code == 200
    assert not (await c.get(url)).json()["character"]["stale"]
    assert (await c.delete(f"{LIB}/{key}")).status_code == 204
    gone = (await c.get(url)).json()
    assert gone["character"]["title"] == "阿宁" and not gone["character"]["stale"]
    assert not any(s["character_stale"] for s in gone["shots"])


@pytest.mark.asyncio
async def test_projects_without_a_character_and_older_takes(web_env):
    assert roles.public({}, None) is None and await roles.latest({}) is None
    old_take = {"character_key": "c", "enriched_clips": [{"current_version": 1, "versions": [{"n": 1}]}]}
    assert graph.stale(graph.build(old_take, {}, "new")) == {}
    old_take["enriched_clips"][0]["versions"][0]["character_version"] = "old"
    assert graph.stale(graph.build(old_take, {}, "new")) == {"shot:0": [graph.Reason("character")]}
    assert graph.stale(graph.build(old_take, {})) == {}
