"""Opening images composed from several pictures, and opening images kept as assets."""
import base64
import io
from pathlib import Path

import pytest
from PIL import Image

import layers.L3_visual.text_to_image as t2i
from config.settings import get_settings
from layers.L3_visual.providers import kling3
from services.accounts import usage
from services.generation import frame_edit
from tests.test_frame_edit import client, grab, shot_project  # noqa: F401
from tests.test_product_subjects import product
from tests.test_web_api import web_env  # noqa: F401

REAL_COMPOSE = t2i.compose_image  # the fake pipeline replaces it for good


async def compose(c, url, refs, note="人把杯子递过来", cost=0.4, index=0):
    return await c.post(f"{url}/clips/{index}/frames/compose",
                        json={"refs": refs, "note": note, "estimated_cost_cny": cost})


@pytest.fixture(autouse=True)
def kling_image_4(monkeypatch):
    monkeypatch.setattr(get_settings(), "visual_image_provider", "kling_image3")
    monkeypatch.setattr(get_settings(), "kling_image_version", "4.0")
    monkeypatch.setattr(get_settings(), "kling_image40_cny", 0.4)


@pytest.mark.asyncio
async def test_compose_then_keep_it_as_an_asset(client, web_env, monkeypatch):  # noqa: F811
    c = client
    pid = product()
    url = await shot_project(c, pid)
    n = (await grab(c, url)).json()["n"]
    before = (await c.get(url)).json()
    assert before["frame_compose"] == {"max_refs": 10, "cost_cny": 0.4}
    sent = {}
    real = t2i.compose_image

    async def spy(**kw):
        sent.update(kw)
        return await real(**kw)

    monkeypatch.setattr(t2i, "compose_image", spy)
    refs = [{"type": "subject", "id": pid}, {"type": "frame", "shot": 0, "n": n}]
    r = await compose(c, url, refs, index=1)  # a picture of shot 1 used in shot 2
    assert r.status_code == 202, r.text
    d = (await c.get(url)).json()
    made = d["shots"][1]["frame_options"][-1]
    assert made["origin"] == {"type": "compose", "refs": refs} and made["cost_cny"] == 0.4
    assert d["cost"]["spent_cny"] == pytest.approx(before["cost"]["spent_cny"] + 0.4)
    assert d["status"] == "completed" and not d["final_stale"]
    assert len(sent["ref_image_paths"]) == 2 and all(Path(p).is_file() for p in sent["ref_image_paths"])
    assert "@img1 is the product" in sent["prompt"] and "@img2 is an earlier picture" in sent["prompt"]
    assert sent["prompt"].endswith("人把杯子递过来")
    assert (await c.post(url + "/clips/1/frames/pick", json={"n": made["n"]})).status_code == 200

    # kept as an asset: on the canvas, not in any shot, and the chosen images stay chosen
    save = f"{url}/clips/1/frames/{made['n']}/material"
    r = await c.post(save, json={"kind": "place", "title": "柜台"})
    assert r.status_code == 201, r.text
    mid, d = r.json()["material"]["id"], r.json()["project"]
    assert r.json()["on_canvas"] and mid in [s["id"] for s in d["subjects"]]
    assert all(mid not in s["subject_refs"] for s in d["shots"])
    assert d["shots"][1]["frame_pick"] == made["n"] and not d["final_stale"]
    assert str(web_env["output_dir"]) not in r.text
    assert (await c.get(f"/api/v1/web/materials/{mid}/images/0")).status_code == 200
    assert (await compose(c, url, [{"type": "subject", "id": mid}, refs[0]])).status_code == 202
    assert (await c.post(save, json={"kind": "place", "title": "  "})).status_code == 400
    assert (await c.post(f"{url}/clips/1/frames/99/material", json={"kind": "prop", "title": "x"})).status_code == 404


@pytest.mark.asyncio
async def test_rejections_never_charge(client, monkeypatch):  # noqa: F811
    c = client
    pid = product()
    url = await shot_project(c, pid)
    n = (await grab(c, url)).json()["n"]
    good = [{"type": "subject", "id": pid}, {"type": "frame", "shot": 0, "n": n}]
    spent, held = (await c.get(url)).json()["cost"]["spent_cny"], await usage.summary()
    for refs, code in [
        (good[:1], 422), ([good[0], good[0]], 422), ([good[0], {"type": "frame", "shot": 0}], 422),
        ([good[0], {"type": "frame", "shot": 0, "n": 99}], 404), ([good[0], {"type": "frame", "shot": 99, "n": 1}], 404),
        ([good[0], {"type": "subject", "id": "../x"}], 404), ([*good, {"type": "character"}], 404),
        ([{"type": "frame", "shot": 0, "n": i} for i in range(1, 12)], 422),
    ]:
        assert (await compose(c, url, refs)).status_code == code, refs
    assert (await compose(c, url, good, cost=0.2)).status_code == 409
    assert (await compose(c, url, good, index=99)).status_code == 404
    monkeypatch.setattr(get_settings(), "kling_image_version", "3.0")  # takes one picture only
    assert (await c.get(url)).json()["frame_compose"] is None
    assert (await compose(c, url, good)).status_code == 400
    monkeypatch.setattr(get_settings(), "kling_image_version", "4.0")

    async def broken(**kw):
        raise RuntimeError("supplier down")

    monkeypatch.setattr(t2i, "compose_image", broken)
    assert (await compose(c, url, good)).status_code == 202
    d = (await c.get(url)).json()
    assert "supplier down" in d["error"] and d["cost"]["spent_cny"] == spent
    assert len(d["shots"][0]["frame_options"]) == 1 and await usage.summary() == held


def test_the_lead_comes_from_the_portrait_in_use(tmp_path):
    face = tmp_path / "face.png"
    face.write_bytes(b"x")
    review = {"character_ref_path": str(face), "character_name": "小@林", "enriched_clips": [{}]}
    item = frame_edit.sources(review, [{"type": "character"}])[0]
    assert item["path"] == str(face)
    assert "@img1 is the lead character" in (p := frame_edit.compose_prompt({"image_prompt": "桌边"}, [item], ""))
    assert "(小林)" in p and "Most important" not in p
    p = frame_edit.compose_prompt({"image_prompt": "桌边"}, [item, item], "图1 拿着图 2，墙上有图9，image 2 in front")
    assert p.endswith("Most important: @img1 拿着@img2，墙上有图9，@img2 in front")


@pytest.mark.asyncio
async def test_kling_image_4_request_follows_the_official_schema(tmp_path, monkeypatch):
    files = [tmp_path / n for n in ("ok.png", "small.webp", "long.png")]
    Image.new("RGB", (600, 900)).save(files[0])
    Image.new("RGBA", (100, 120), (0, 0, 0, 0)).save(files[1])
    Image.new("RGB", (4000, 400)).save(files[2])
    sent = {}

    async def submit(path, payload, output_path, **kw):
        sent.update(path=path, payload=payload, kw=kw)

    monkeypatch.setattr(kling3, "_submit_and_wait", submit)
    out = await REAL_COMPOSE("p", str(tmp_path / "o.png"), [str(f) for f in files], "9:16")
    assert sent["path"] == "/image-generation/kling-4.0" and sent["kw"]["output_type"] == "image"
    contents = sent["payload"]["contents"]
    assert contents[0] == {"type": "prompt", "text": "p"}
    assert [c["id"] for c in contents[1:]] == ["img1", "img2", "img3"]
    assert sent["payload"]["settings"] == {"result_type": "single", "n": 1, "resolution": "2k", "aspect_ratio": "9:16"}
    assert contents[1]["url"] == base64.b64encode(files[0].read_bytes()).decode()  # already fine: sent untouched
    for c in contents[2:]:
        im = Image.open(io.BytesIO(base64.b64decode(c["url"])))
        assert im.format == "JPEG" and min(im.size) >= 300 and 0.4 <= im.width / im.height <= 2.5
    assert im.getpixel((5, 5))[0] > 240  # padded, not cropped or stretched
    assert out.cost_usd * get_settings().usd_cny_rate == pytest.approx(0.4)
    with pytest.raises(RuntimeError):
        await REAL_COMPOSE("p", "o.png", ["a"] * 11)
