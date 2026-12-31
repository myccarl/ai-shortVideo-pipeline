"""Effect templates and quick clips (services/effects, api/effects_api.py). Offline only."""
from __future__ import annotations

import asyncio
import base64
import io
import shutil

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import select

import api.effects_api as effects_api
from config.settings import get_settings
from db.models import UsageCharge
from layers.L3_visual.providers import registry
from layers.L3_visual.providers.base import ProviderPendingError, ProviderTaskFailedError, VideoResult
from services.accounts import usage
from services.effects import jobs, templates
from services.generation import fakes
from tests.test_web_api import quota_db  # noqa: F401

BASE = "/api/v1/web/effects"
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _picture(size=(600, 900), color=(90, 40, 30)) -> dict:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return {"filename": "a.png", "data_base64": base64.b64encode(buf.getvalue()).decode()}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    monkeypatch.delenv("WEB_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(jobs, "_TASKS", {})
    monkeypatch.setattr(registry, "is_available", lambda name: True)
    monkeypatch.setattr(jobs, "probe_video_duration", lambda path: 5.0)
    return tmp_path


@pytest.fixture
def model(monkeypatch):
    """Stands in for every video model; ``calls`` is what it was asked, ``fail`` what it raises."""

    class Model:
        calls: list[dict] = []
        fail: Exception | None = None
        cost = 2.5

    m = Model()
    m.calls = []

    async def generate(**kw):
        m.calls.append(kw)
        if m.fail:
            raise m.fail
        with open(kw["output_path"], "wb") as f:
            f.write(b"video")
        return VideoResult(url="", local_path=kw["output_path"], cost_cny=m.cost, has_audio=True)

    monkeypatch.setattr(registry, "generate_video", generate)
    return m


@pytest_asyncio.fixture
async def client(env, quota_db):  # noqa: F811
    app = FastAPI()
    app.include_router(effects_api.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        yield c


def _body(**over) -> dict:
    return {"template_id": "push_in", "provider": "kling3", "duration_sec": 5, "agreed_cny": 99, "images": [_picture()], **over}


async def _finish(job_id: str) -> dict:
    await asyncio.wait_for(jobs._TASKS[job_id], timeout=120)
    return jobs.get(job_id)


async def _charges(job_id: str) -> list[tuple[str, float]]:
    async def rows(sess):
        found = await sess.execute(select(UsageCharge).where(UsageCharge.ref_id == job_id).order_by(UsageCharge.id))
        return [(r.status, float(r.amount_cny)) for r in found.scalars()]

    return await usage._with_db(rows)


def test_templates_are_complete():
    found = templates.listing()
    assert len(found) == 24
    assert {t.category for t in found} == {c["id"] for c in templates.categories()}
    assert all(t.title and t.hint and len(t.prompt) > 60 for t in found)
    assert {t.category for t in found if t.two_images} == {"transition", "camera"}


@pytest.mark.asyncio
async def test_options_quote_every_model(client):
    data = (await client.get(f"{BASE}/templates")).json()
    kling3 = next(p for p in data["providers"] if p["name"] == "kling3")
    assert kling3["two_images"] and kling3["prices"]["5"] == round(registry.estimate_cost("kling3", 5), 2)
    assert not next(p for p in data["providers"] if p["name"] == "kling")["two_images"]


@pytest.mark.asyncio
async def test_one_picture_becomes_a_video(client, model):
    made = await client.post(f"{BASE}/jobs", json=_body(note="she smiles"))
    assert made.status_code == 201, made.text
    job = await _finish(made.json()["id"])
    assert (job["status"], job["cost_cny"], job["has_audio"]) == ("done", 2.5, True)
    asked = model.calls[0]
    assert asked["provider"] == "kling3" and asked["allow_fallback"] is False and asked["end_image_path"] is None
    assert "push-in" in asked["prompt"] and "she smiles" in asked["prompt"]
    assert Image.open(asked["image_path"]).size == (720, 1280)
    assert (await client.get(job["video_url"])).content == b"video"
    assert (await client.get(job["image_urls"][0])).status_code == 200
    assert await _charges(job["id"]) == [("settled", 2.5)]
    assert (await client.get(f"{BASE}/jobs")).json()["jobs"][0]["id"] == job["id"]


@pytest.mark.asyncio
async def test_a_transition_ends_on_the_second_picture(client, model):
    body = _body(template_id="burn", images=[_picture(), _picture(color=(0, 0, 200))])
    job = await _finish((await client.post(f"{BASE}/jobs", json=body)).json()["id"])
    assert job["two_images"] and model.calls[0]["end_image_path"].endswith("image_1.jpg")


@pytest.mark.asyncio
@pytest.mark.parametrize("over, says", [
    ({"template_id": "nope"}, "没有这个模板"),
    ({"provider": "nope"}, "未知的视频模型"),
    ({"duration_sec": 7, "provider": "kling"}, "不支持 7 秒"),
    ({"template_id": "burn"}, "两张图"),
    ({"images": [_picture(), _picture()]}, "一张图片"),
    ({"template_id": "burn", "provider": "kling", "images": [_picture(), _picture()]}, "结尾画面"),
    ({"images": [_picture(size=(200, 900))]}, "太小"),
    ({"images": [{"filename": "a.png", "data_base64": base64.b64encode(b"not a picture").decode()}]}, "不是有效的图片"),
    ({"agreed_cny": 0.01}, "价格已变为"),
])
async def test_bad_requests_start_and_charge_nothing(client, model, over, says):
    r = await client.post(f"{BASE}/jobs", json=_body(**over))
    assert r.status_code == 400 and says in r.json()["detail"]
    assert model.calls == [] and jobs._TASKS == {} and jobs.listing() == []


@pytest.mark.asyncio
async def test_over_the_monthly_limit(client, model, monkeypatch):
    async def refuse(*a, **k):
        raise usage.QuotaExceeded("本月额度不够")

    monkeypatch.setattr(usage, "reserve", refuse)
    assert (await client.post(f"{BASE}/jobs", json=_body())).status_code == 402
    assert model.calls == [] and jobs.listing() == []


@pytest.mark.asyncio
async def test_failure_is_free_and_a_retry_is_paid_again(client, model):
    model.fail = RuntimeError("model down")
    job = await _finish((await client.post(f"{BASE}/jobs", json=_body())).json()["id"])
    assert job["status"] == "failed" and "model down" in job["error"] and job["cost_cny"] == 0
    assert await _charges(job["id"]) == [("settled", 0.0)]
    url = f"{BASE}/jobs/{job['id']}/retry"
    assert (await client.post(url, json={"agreed_cny": 0})).status_code == 400
    model.fail = None
    assert (await client.post(url, json={"agreed_cny": job["retry_cny"]})).status_code == 200
    assert (await client.post(url, json={"agreed_cny": 99})).status_code == 400  # already going
    assert (await _finish(job["id"]))["status"] == "done"
    assert sum(amount for _, amount in await _charges(job["id"])) == 2.5
    assert model.calls[0]["output_path"] != model.calls[1]["output_path"]


@pytest.mark.asyncio
@pytest.mark.parametrize("actual", [None, 0, .34])
async def test_failed_job_uses_deduction_or_keeps_its_price(client, model, actual):
    model.fail = ProviderTaskFailedError("job-1 failed: blocked by the content check", "job-1", actual_cny=actual)
    job = await _finish((await client.post(f"{BASE}/jobs", json=_body())).json()["id"])
    expected = job["price_cny"] if actual is None else actual
    assert job["status"] == "failed" and "job-1" in job["error"] and job["cost_cny"] == expected
    assert await _charges(job["id"]) == [("settled", expected)]


@pytest.mark.asyncio
async def test_a_submitted_job_is_collected_without_paying_again(client, model):
    model.fail = ProviderPendingError("still rendering")
    job = await _finish((await client.post(f"{BASE}/jobs", json=_body())).json()["id"])
    assert (job["status"], job["retry_cny"]) == ("pending", 0)
    assert await _charges(job["id"]) == [("settled", job["price_cny"])]
    model.fail = None
    await client.post(f"{BASE}/jobs/{job['id']}/retry", json={"agreed_cny": 0})
    job = await _finish(job["id"])
    assert job["status"] == "done" and await _charges(job["id"]) == [("settled", 2.5)]
    assert model.calls[0]["output_path"] == model.calls[1]["output_path"]  # how a model finds its task


@pytest.mark.asyncio
async def test_restart_shows_interrupted_and_counts_the_lost_run(client, model):
    job = await _finish((await client.post(f"{BASE}/jobs", json=_body())).json()["id"])
    jobs._save(job["id"], status="running", spent_cny=0.0)
    jobs._TASKS.clear()
    lost = jobs.get(job["id"])
    assert lost["status"] == "interrupted" and lost["maybe_charged"]
    await client.post(f"{BASE}/jobs/{job['id']}/retry", json={"agreed_cny": 99})
    done = await _finish(job["id"])
    assert done["cost_cny"] == round(job["price_cny"] + 2.5, 2)
    assert round(sum(a for _, a in await _charges(job["id"])), 2) == done["cost_cny"]


@pytest.mark.asyncio
async def test_a_refused_retry_leaves_the_job_retryable(client, model, monkeypatch):
    model.fail = RuntimeError("model down")
    job = await _finish((await client.post(f"{BASE}/jobs", json=_body())).json()["id"])

    async def refuse(*a, **k):
        raise usage.QuotaExceeded("本月额度不够")

    monkeypatch.setattr(usage, "reserve", refuse)
    r = await client.post(f"{BASE}/jobs/{job['id']}/retry", json={"agreed_cny": 99})
    assert r.status_code == 402 and jobs.get(job["id"])["status"] == "failed" and len(model.calls) == 1


@pytest.mark.asyncio
async def test_delete_and_other_workspaces(client, model, monkeypatch):
    job = await _finish((await client.post(f"{BASE}/jobs", json=_body())).json()["id"])
    with monkeypatch.context() as m:
        m.setattr(jobs, "owned", lambda state: False)
        assert (await client.get(f"{BASE}/jobs/{job['id']}")).status_code == 404
        assert (await client.get(job["video_url"])).status_code == 404
        assert (await client.delete(f"{BASE}/jobs/{job['id']}")).status_code == 404
    assert (await client.delete(f"{BASE}/jobs/{job['id']}")).status_code == 204
    assert (await client.get(f"{BASE}/jobs/{job['id']}")).status_code == 404
    assert (await client.get(f"{BASE}/jobs/..%2Fx")).status_code == 404


@pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg")
@pytest.mark.parametrize("pictures, size", [(1, (720, 1280)), (2, (1280, 720))])
def test_offline_clip_plays(tmp_path, pictures, size):
    from layers.L5_postprod.av_sync import probe_video_duration

    paths = []
    for i in range(pictures):
        paths.append(str(tmp_path / f"{i}.jpg"))
        Image.new("RGB", size, (200 * i, 60, 90)).save(paths[-1])
    out = str(tmp_path / "effect_1.mp4")
    fakes._drift_over_pictures(out, 5, paths)
    assert probe_video_duration(out) == pytest.approx(5, abs=0.2)
