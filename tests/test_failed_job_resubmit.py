"""A job the provider reports as failed is over, unlike one that is still pending.

A rerun has to submit a new job instead of asking for the dead one again, and
``VIDEO_PROVIDER_FALLBACK`` may move on to the next model.
"""
from __future__ import annotations

import importlib

import httpx
import pytest

from config.settings import Settings
from layers.L3_visual.providers import registry
from layers.L3_visual.providers.base import VideoResult
from tests.http_fakes import mp4_bytes, png_bytes

VIDEO_URL = "https://cdn.example.com/clip.mp4"
PROVIDERS = ("openrouter", "wanyou", "imagineart")


class FakeApi:
    """The first job fails, every later one succeeds. Answers the routes of all three backends."""

    def __init__(self):
        self.submitted: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if str(request.url) == VIDEO_URL:
            return httpx.Response(200, content=mp4_bytes(), headers={"content-type": "video/mp4"})
        if path.endswith("/models"):
            inputs = [{"name": "prompt"}, {"name": "image_url"}, {"name": "duration"}]
            data = [{"id": "seedance-2.0-frames", "inputs": inputs}] if "imagine" in request.url.host else []
        elif path.endswith("/assets/files/uploads"):
            data = {"id": "asset", "upload_url": "https://storage.example.com/upload"}
        elif request.method == "PUT":
            data = {}
        elif path.endswith("/assets/files/asset/status"):
            data = {"status": "finished"}
        elif request.method == "POST":
            self.submitted.append(f"job-{len(self.submitted) + 1}")
            data = {"id": self.submitted[-1], "status": "queued"}
        elif "job-1" in path:
            data = {"id": "job-1", "status": "failed", "error": {"message": "blocked by the content check"}}
        else:
            data = {"id": self.submitted[-1], "status": "completed", "url": VIDEO_URL}
        return httpx.Response(200, json={"status": "success", "data": data})


@pytest.fixture(params=PROVIDERS)
def job(request, monkeypatch, tmp_path):
    module = importlib.import_module(f"layers.L3_visual.providers.{request.param}")
    settings = Settings(
        _env_file=None,
        openrouter_api_key="test-key",
        wanyou_api_key="test-key",
        imagine_api_key="test-key",
        video_provider_fallback="",
    )
    api = FakeApi()
    real_client = httpx.AsyncClient

    async def _no_sleep(_delay):
        return None

    monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(registry, "get_settings", lambda: settings)
    monkeypatch.setattr(module.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(
        module.httpx,
        "AsyncClient",
        lambda **kw: real_client(**{**kw, "transport": httpx.MockTransport(api.handler)}),
    )
    frame = tmp_path / "frame.png"
    frame.write_bytes(png_bytes())
    out = tmp_path / "clip.mp4"

    async def run():
        return await registry.generate_video(
            image_path=str(frame), prompt="pan", output_path=str(out), duration_sec=5, provider=request.param,
        )

    run.api, run.out, run.settings = api, out, settings
    return run


@pytest.mark.anyio
async def test_rerun_after_a_failed_job_submits_a_new_one(job):
    with pytest.raises(RuntimeError, match="job-1.*blocked by the content check"):
        await job()

    result = await job()

    assert job.api.submitted == ["job-1", "job-2"]
    assert result.task_id == "job-2"
    assert job.out.read_bytes() == mp4_bytes()


@pytest.mark.anyio
async def test_failed_job_moves_on_to_the_fallback_model(job, monkeypatch):
    async def _backup(**kw):
        return VideoResult(url="backup", local_path=kw["output_path"])

    registry.list_providers()  # registers the built-in providers first
    monkeypatch.setitem(
        registry._REGISTRY,
        "backup",
        registry._Entry(
            caps=registry.ProviderCapabilities(name="backup", label="backup", model="backup", durations=(5,)),
            fn=_backup,
            cost_fn=lambda d: 0.1 * d,
        ),
    )
    job.settings.video_provider_fallback = "backup"

    result = await job()

    assert result.provider == "backup"
    assert [code for code, _ in result.provider_warnings] == ["PROVIDER_FALLBACK"]
    assert job.api.submitted == ["job-1"]
