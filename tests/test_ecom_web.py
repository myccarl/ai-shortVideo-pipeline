"""E-commerce product videos from the web workbench (api/ecom_api.py, services/ecom/web_jobs.py)."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import shutil

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from PIL import Image, ImageDraw

import api.ecom_api as ecom_api
from config.settings import get_settings
from services.ecom import web_jobs
from services.ecom.web_jobs import EcomJobError, validate_request
from tests.test_web_api import quota_db  # noqa: F401

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _png(color=(15, 15, 18)) -> bytes:
    im = Image.new("RGB", (480, 480), (120, 130, 140))
    ImageDraw.Draw(im).rectangle([160, 80, 320, 460], fill=color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _b64(data: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(data).decode()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    monkeypatch.delenv("WEB_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(web_jobs, "_TASKS", {})
    yield tmp_path
    from pipeline.ecommerce_video import fakes

    fakes.uninstall()
    web_jobs._FAKES_INSTALLED = False


@pytest_asyncio.fixture
async def client(env, quota_db):
    app = FastAPI()
    app.include_router(ecom_api.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        yield c


async def _wait(job_id: str) -> None:
    task = web_jobs._TASKS[job_id]
    await asyncio.wait_for(task, timeout=120)


# ── validation ───────────────────────────────────────────────────────────────


def _ok(**over):
    args = dict(title="便携榨汁杯", details="无线充电，6 叶刀头", images=[("a.png", _png())])
    args.update(over)
    return validate_request(**args)


def test_valid_request_fills_defaults():
    spec = _ok()
    assert spec.cta == "点击下方小黄车" and spec.budget_cny == get_settings().product_budget_cny
    assert spec.image_names == ["a.png"]


@pytest.mark.parametrize(
    "over,msg",
    [
        ({"title": "  "}, "标题"),
        ({"images": []}, "至少上传一张"),
        ({"images": [("a.gif", _png())]}, "jpg / png / webp"),
        ({"images": [("a.png", b"<html>not an image</html>")]}, "不是有效的图片"),
        ({"images": [("a.png", _png())] * 7}, "最多"),
        ({"budget_cny": 0}, "大于 0"),
        ({"budget_cny": 999}, "不能超过"),
        ({"category": "food"}, "品类"),
        ({"provider": "no-such-model"}, "未知的视频模型"),
    ],
)
def test_bad_requests_are_refused_before_anything_runs(over, msg):
    with pytest.raises(EcomJobError, match=msg):
        _ok(**over)


def test_unconfigured_provider_is_refused(monkeypatch):
    from layers.L3_visual.providers import registry

    monkeypatch.setattr(registry, "is_available", lambda name: False)
    with pytest.raises(EcomJobError, match="未配置密钥"):
        _ok(provider="kling3")


@pytest.mark.parametrize("bad", ["../etc", "a/b", "", ".hidden", "x" * 200])
def test_job_ids_cannot_escape_the_output_dir(env, bad):
    with pytest.raises(EcomJobError):
        web_jobs.job_dir(bad)


# ── full flow on the local fake pipeline ─────────────────────────────────────


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg / ffprobe")
@pytest.mark.asyncio
async def test_create_run_play_download(client, monkeypatch):
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    opts = (await client.get("/api/v1/web/ecom/options")).json()
    assert opts["fake_mode"] is True and opts["max_images"] == web_jobs.MAX_IMAGES

    resp = await client.post(
        "/api/v1/web/ecom/jobs",
        json={
            "title": "冲锋裤男秋冬加绒直筒休闲裤",
            "details": "加绒加厚，软壳面料，直筒版型",
            "price": "¥89",
            "price_note": "到手价",
            "budget_cny": 8,
            "images": [{"filename": "pants.png", "data_base64": _b64(_png())}],
        },
    )
    assert resp.status_code == 201, resp.text
    job = resp.json()
    job_id = job["job_id"]
    assert job_id.startswith("web-") and job["status"] in {"queued", "running"}
    assert job["image_urls"] == [f"/api/v1/web/ecom/jobs/{job_id}/images/0"]

    await _wait(job_id)
    detail = (await client.get(f"/api/v1/web/ecom/jobs/{job_id}")).json()
    assert detail["status"] == "done", detail["error"]
    assert detail["progress"]["percent"] == 100
    assert all(s["done"] for s in detail["progress"]["stages"])
    assert detail["cost"]["total"] <= 8
    assert detail["video_url"] and detail["cover_url"] and detail["shots"]
    assert isinstance(detail["video_problems"], list)

    video = await client.get(detail["video_url"], headers={"Range": "bytes=0-99"})
    assert video.status_code == 206 and len(video.content) == 100
    assert video.headers["content-type"] == "video/mp4"
    dl = await client.get(detail["download_url"])
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
    assert (await client.get(detail["cover_url"])).status_code == 200
    assert (await client.get(f"/api/v1/web/ecom/jobs/{job_id}/images/0")).status_code == 200
    assert (await client.get(f"/api/v1/web/ecom/jobs/{job_id}/images/5")).status_code == 404

    listed = (await client.get("/api/v1/web/ecom/jobs")).json()["jobs"]
    assert [j["job_id"] for j in listed] == [job_id] and listed[0]["percent"] == 100

    again = await client.post(f"/api/v1/web/ecom/jobs/{job_id}/resume")
    assert again.status_code == 409  # finished jobs are not re-run


# ── failures, pending and restarts ───────────────────────────────────────────


def _create(env) -> str:
    spec = _ok()
    return web_jobs.create_job(spec, [("a.png", _png())])


@pytest.mark.asyncio
async def test_failure_is_reported_and_resume_reruns(env, client, monkeypatch):
    import pipeline.ecommerce_video.runner as runner

    calls = []

    async def boom(product, job_id=None, **kw):
        calls.append(kw)
        raise RuntimeError("TTS 服务超时")

    monkeypatch.setattr(runner, "run_ecom_video", boom)
    job_id = _create(env)
    web_jobs.start_job(job_id)
    await _wait(job_id)
    detail = (await client.get(f"/api/v1/web/ecom/jobs/{job_id}")).json()
    assert detail["status"] == "failed" and "TTS 服务超时" in detail["error"] and detail["resumable"]
    assert calls[0]["budget"] == get_settings().product_budget_cny

    async def ok(product, job_id=None, **kw):
        return {"video": "", "cover": ""}

    monkeypatch.setattr(runner, "run_ecom_video", ok)
    resumed = await client.post(f"/api/v1/web/ecom/jobs/{job_id}/resume")
    assert resumed.status_code == 200 and resumed.json()["status"] in {"queued", "running"}
    await _wait(job_id)
    done = (await client.get(f"/api/v1/web/ecom/jobs/{job_id}")).json()
    assert done["status"] == "done" and done["video_problems"] == ["没有生成成片文件"]


@pytest.mark.asyncio
async def test_pending_video_task_is_resumable(env, client, monkeypatch):
    import pipeline.ecommerce_video.runner as runner
    from layers.L3_visual.providers.base import ProviderPendingError

    async def pending(product, job_id=None, **kw):
        raise ProviderPendingError("task t-123 still running")

    monkeypatch.setattr(runner, "run_ecom_video", pending)
    job_id = _create(env)
    web_jobs.start_job(job_id)
    await _wait(job_id)
    detail = web_jobs.get_job(job_id)
    assert detail["status"] == "pending" and detail["resumable"] and "t-123" in detail["error"]


def test_job_left_running_by_a_restart_shows_as_interrupted(env):
    job_id = _create(env)
    web_jobs._update_state(job_id, status="running")
    detail = web_jobs.get_job(job_id)
    assert detail["status"] == "interrupted" and detail["resumable"]
    assert detail["progress"]["percent"] == 0 and detail["progress"]["current"] == "理解商品"


def test_progress_counts_frames_and_clips(env):
    job_id = _create(env)
    manifest = {
        "steps": ["understand", "assets", "script", "claims", "voiceover", "frame1", "frame2", "clip1"],
        "script": {"shots": [{"frame_path": "a", "clip_path": "b"}, {"frame_path": "c", "clip_path": ""}]},
    }
    (web_jobs.job_dir(job_id) / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    stages = {s["key"]: s for s in web_jobs.get_job(job_id)["progress"]["stages"]}
    assert stages["frames"]["done"] and stages["frames"]["detail"] == "2/2"
    assert not stages["clips"]["done"] and stages["clips"]["detail"] == "1/2"


@pytest.mark.asyncio
async def test_cli_jobs_are_listed_but_not_resumed_from_the_web(env, client):
    base = env / "ecommerce" / "20261201-cli-abc"
    base.mkdir(parents=True)
    (base / "manifest.json").write_text(
        json.dumps({"input": {"title": "命令行做的", "image_paths": []}, "steps": ["understand"]}), encoding="utf-8"
    )
    listed = (await client.get("/api/v1/web/ecom/jobs")).json()["jobs"]
    assert listed[0]["source"] == "cli" and listed[0]["title"] == "命令行做的"
    assert listed[0]["resumable"] is False
    resp = await client.post("/api/v1/web/ecom/jobs/20261201-cli-abc/resume")
    assert resp.status_code == 409 and "命令行" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_files_outside_the_job_dir_are_never_served(env, client):
    job_id = _create(env)
    secret = env / "secret.mp4"
    secret.write_bytes(b"x" * 2048)
    (web_jobs.job_dir(job_id) / "report.json").write_text(
        json.dumps({"video": str(secret), "cover": "../../secret.mp4"}), encoding="utf-8"
    )
    assert (await client.get(f"/api/v1/web/ecom/jobs/{job_id}/video")).status_code == 404
    assert (await client.get(f"/api/v1/web/ecom/jobs/{job_id}/cover")).status_code == 404
    assert (await client.get("/api/v1/web/ecom/jobs/..%2F..%2Fetc")).status_code == 404


@pytest.mark.asyncio
async def test_bad_upload_is_a_400(client):
    resp = await client.post(
        "/api/v1/web/ecom/jobs",
        json={"title": "x", "images": [{"filename": "a.png", "data_base64": "@@@@not-base64@@@@"}]},
    )
    assert resp.status_code == 400 and "base64" in resp.json()["detail"]
    resp = await client.post("/api/v1/web/ecom/jobs", json={"title": "x", "images": []})
    assert resp.status_code == 400 and "至少" in resp.json()["detail"]
