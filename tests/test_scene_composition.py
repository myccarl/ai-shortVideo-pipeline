from uuid import uuid4

import pytest

from services.generation import scene_composition as comp
from tests.scene_jobs import ROOT, job, sample_media, order, quotes  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("mode", ["per_shot", "whole_scene"])
async def test_separate_confirmation_selection_and_composition(job, mode):
    client, bid = job["client"], job["bid"]
    path = f"{ROOT}/branches/{bid}"
    q = (await quotes(job))[mode]
    generated = await order(client, bid, q)
    assert generated["status"] == "completed", generated
    assert len(generated["result"]["assets"]) == (1 if mode == "whole_scene" else 2)
    assert len(generated["result"]["timeline"]) == 2
    assert (await client.get(path + "/graph")).json()["revision"] == 2
    pick = dict(order_id=generated["order_id"], revision=2, request_id=uuid4().hex)
    selected = (await client.post(path + "/select", json=pick)).raise_for_status().json()
    assert selected["revision"] == 3 and selected["charged_cny"] == 0
    assert selected == (await client.post(path + "/select", json=pick)).json()
    assert selected["planned"] == {"final": ["final"]}
    response = await client.post(path + "/compose/quote", json={"revision": 3, "transition": "fade"})
    compose = response.json()["compose"]
    assert compose["breakdown_cny"]["video"] == 0
    done = await order(client, bid, compose)
    assert done["status"] == "completed", done
    timeline = done["actions"][-1]["timeline"]
    assert timeline["measured"] == pytest.approx(12, abs=0.12)
    assert [w["start"] for w in timeline["windows"]] == [0, 4, 8]
    assert [w["text"] for w in timeline["windows"]][-1] == "完成了。"
    assert sum(bool(c["fade_in"]) for c in timeline["clips"]) == 1
    assert len(timeline["clips"]) == (2 if mode == "whole_scene" else 3)
    asset = done["result"]["final"]["asset_id"]
    video = await client.get("/api/v1/web/assets/" + asset)
    assert video.content[4:8] == b"ftyp"
    pick.update(order_id=done["order_id"], revision=3, request_id=uuid4().hex)
    final = (await client.post(path + "/select", json=pick)).raise_for_status().json()
    assert final["ready"] and final["final"]["asset_id"] == asset


async def test_unsafe_duration_and_foreign_source_rejected(sample_media):
    with pytest.raises(comp.AlignmentError):
        comp.probe(sample_media / "shot.mp4", 8)
    with pytest.raises(comp.AlignmentError):
        comp.source({"asset_id": "foreign"}, {})
