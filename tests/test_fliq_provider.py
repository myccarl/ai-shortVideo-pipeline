"""Fliq Seedance 2.5 后端：规格校验、续接原任务不重复提交、安全下载、预估/实际费用。全部离线（httpx MockTransport）。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from config.settings import get_settings
from layers.L3_visual.providers import fliq
from layers.L3_visual.providers import registry
from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError

MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


def _img(tmp_path: Path, w: int = 720, h: int = 1280, name: str = "frame.png") -> str:
    p = tmp_path / name
    Image.new("RGB", (w, h), (120, 90, 60)).save(p)
    return str(p)


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "fliq_api_key", "test-fliq-key", raising=False)
    monkeypatch.setattr(cfg, "fliq_base_url", "", raising=False)
    monkeypatch.setattr(cfg, "fliq_resolution", "720p", raising=False)
    monkeypatch.setattr(cfg, "fliq_generate_audio", False, raising=False)
    monkeypatch.setattr(cfg, "fliq_download_hosts", "letsfliq.com", raising=False)
    monkeypatch.setattr(cfg, "fliq_usd_per_million_tokens", 0, raising=False)
    monkeypatch.setattr(cfg, "video_provider_fallback", "kling", raising=False)
    monkeypatch.setattr(fliq, "probe_video", lambda p: {"width": 720, "height": 1280, "fps": 24.0,
                                                        "duration_sec": 5.04, "has_audio": False})
    yield


class FakeFliq:
    """模拟 fliq 接口 + 文件服务器。可以注入查询/下载失败。"""

    def __init__(self, *, poll_failures: int = 0, download_failures: int = 0, final: str = "succeeded",
                 video_host: str = "files.letsfliq.com", body: bytes = MP4_BYTES, content_type: str = "video/mp4"):
        self.submits: list[dict] = []
        self.submit_headers: list[dict] = []
        self.polls = 0
        self.downloads = 0
        self.download_auth: list[str | None] = []
        self.poll_failures = poll_failures
        self.download_failures = download_failures
        self.final = final
        self.video_host = video_host
        self.body = body
        self.content_type = content_type

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "api.letsfliq.com" and request.method == "POST":
            self.submits.append(json.loads(request.content))
            self.submit_headers.append(dict(request.headers))
            return httpx.Response(200, json={"id": "cgt-test-1"})
        if url.host == "api.letsfliq.com" and request.method == "GET":
            self.polls += 1
            if self.poll_failures > 0:
                self.poll_failures -= 1
                return httpx.Response(500, json={"error": {"code": "InternalServiceError"}})
            body = {"id": "cgt-test-1", "model": fliq.SEEDANCE25_MODEL, "status": self.final,
                    "resolution": "720p", "ratio": "adaptive", "duration": 5, "framespersecond": 24,
                    "usage": {"completion_tokens": 108000, "total_tokens": 108000}}
            if self.final == "succeeded":
                body["content"] = {"video_url": f"https://{self.video_host}/d/abc{self.polls}"}
            if self.final == "failed":
                body["error"] = {"code": "OutputVideoSensitiveContentDetected", "message": "blocked"}
            return httpx.Response(200, json=body)
        # 文件下载
        self.downloads += 1
        self.download_auth.append(request.headers.get("authorization"))
        if self.download_failures > 0:
            self.download_failures -= 1
            return httpx.Response(403, text="Request has expired")
        return httpx.Response(200, content=self.body, headers={"content-type": self.content_type})


@pytest.fixture
def fake(monkeypatch):
    holder: dict = {}
    real = httpx.AsyncClient

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(holder["f"].handler)
        return real(*a, **kw)

    monkeypatch.setattr(fliq.httpx, "AsyncClient", factory)

    def make(**kw) -> FakeFliq:
        holder["f"] = FakeFliq(**kw)
        return holder["f"]

    return make


def run(coro):
    return asyncio.run(coro)


def call(tmp_path, image, **kw):
    params = dict(image_path=image, prompt="裤子轻轻摆动", output_path=str(tmp_path / "out.mp4"),
                  duration_sec=5, aspect_ratio="9:16", poll_interval_sec=0.01, timeout_sec=2)
    params.update(kw)
    return run(fliq.seedance25_image_to_video(**params))


# ── 规格校验 ──


def test_spec_rejects_unsupported_values_before_submitting(tmp_path, fake):
    f = fake()
    img = _img(tmp_path)
    for kw, needle in [
        ({"duration_sec": 3}, "时长"),
        ({"duration_sec": 31}, "时长"),
        ({"duration_sec": 5.5}, "时长"),
        ({"aspect_ratio": "2:1"}, "画幅"),
        ({"resolution": "2K"}, "分辨率"),
        ({"ref_image_paths": [img]}, "参考图"),
    ]:
        with pytest.raises(ProviderSpecError, match=needle):
            call(tmp_path, img, **kw)
    assert f.submits == []


def test_spec_rejects_first_frame_with_wrong_aspect_instead_of_cropping(tmp_path, fake):
    f = fake()
    img = _img(tmp_path, 1280, 720)  # 横图，却要 9:16
    with pytest.raises(ProviderSpecError, match="跟随首帧图"):
        call(tmp_path, img)
    assert f.submits == []


def test_spec_rejects_tiny_image(tmp_path):
    with pytest.raises(ProviderSpecError, match="边长"):
        fliq.validate_spec(_img(tmp_path, 180, 320), aspect_ratio="9:16", resolution="720p", duration_sec=5)


def test_payload_uses_first_frame_and_adaptive_ratio(tmp_path):
    img = _img(tmp_path)
    spec = fliq.validate_spec(img, aspect_ratio="9:16", resolution="1080p", duration_sec=8)
    assert (spec["expected_width"], spec["expected_height"]) == (1080, 1920)
    p = fliq.build_payload(prompt="x", image_path=img, spec=spec, generate_audio=False)
    assert p["model"] == "dreamina-seedance-2-5-260628"
    assert p["ratio"] == "adaptive" and p["resolution"] == "1080p" and p["duration"] == 8
    img_item = p["content"][1]
    assert img_item["role"] == "first_frame" and img_item["image_url"]["url"].startswith("data:image/png;base64,")


# ── 正常流程、记录 ──


def test_success_downloads_mp4_and_records_model_spec_usage_cost(tmp_path, fake):
    f = fake()
    res = call(tmp_path, _img(tmp_path))
    out = tmp_path / "out.mp4"
    assert out.read_bytes() == MP4_BYTES
    assert not (tmp_path / "out.mp4.part").exists()
    assert len(f.submits) == 1
    assert f.submit_headers[0].get("idempotency-key")
    assert f.download_auth == [None]  # 下载文件不带 API Key
    assert res.task_id == "cgt-test-1" and res.model == fliq.SEEDANCE25_MODEL
    assert res.actual_spec["width"] == 720 and res.actual_spec["height"] == 1280
    assert res.usage["completion_tokens"] == 108000
    # 没配 token 单价：只有预估，并明确标注
    assert res.cost_is_estimate is True
    assert res.cost_cny == res.estimated_cost_cny == fliq.estimate_cost_cny(5, "720p")
    state = json.loads((tmp_path / "out.mp4.fliq.json").read_text(encoding="utf-8"))
    assert state["status"] == "downloaded" and state["task_id"] == "cgt-test-1"
    assert state["actual_cost_cny"] is None and state["estimated_cost_cny"] > 0


def test_actual_cost_from_usage_when_token_price_configured(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(get_settings(), "fliq_usd_per_million_tokens", 10.0, raising=False)
    fake()
    res = call(tmp_path, _img(tmp_path))
    assert res.cost_is_estimate is False
    assert res.cost_cny == pytest.approx(108000 / 1e6 * 10.0 * get_settings().usd_cny_rate, abs=1e-3)
    assert res.estimated_cost_cny == fliq.estimate_cost_cny(5, "720p")


def test_spec_mismatch_is_reported_not_hidden(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(fliq, "probe_video", lambda p: {"width": 480, "height": 854, "duration_sec": 5.0})
    fake()
    res = call(tmp_path, _img(tmp_path))
    assert any(code == "SPEC_MISMATCH" for code, _ in res.provider_warnings)


# ── 续接原任务，不重复提交 ──


def test_poll_failure_keeps_task_id_and_rerun_resumes_without_resubmitting(tmp_path, fake):
    img = _img(tmp_path)
    f = fake(poll_failures=10_000)
    with pytest.raises(ProviderPendingError, match="不会重复提交"):
        call(tmp_path, img, timeout_sec=0.2)
    assert len(f.submits) == 1
    state = json.loads((tmp_path / "out.mp4.fliq.json").read_text(encoding="utf-8"))
    assert state["task_id"] == "cgt-test-1"

    f2 = fake()  # 服务恢复
    res = call(tmp_path, img)
    assert f2.submits == []  # 没有再提交
    assert res.task_id == "cgt-test-1"
    assert (tmp_path / "out.mp4").is_file()


def test_download_failure_rerun_fetches_fresh_link_without_resubmitting(tmp_path, fake):
    img = _img(tmp_path)
    f = fake(download_failures=1)
    with pytest.raises(ProviderPendingError, match="下载失败"):
        call(tmp_path, img)
    assert len(f.submits) == 1 and not (tmp_path / "out.mp4").exists()

    f2 = fake()
    call(tmp_path, img)
    assert f2.submits == [] and f2.polls >= 1  # 重新查任务拿新链接
    assert (tmp_path / "out.mp4").read_bytes() == MP4_BYTES


def test_already_downloaded_returns_without_any_request(tmp_path, fake):
    img = _img(tmp_path)
    fake()
    call(tmp_path, img)
    f2 = fake()
    res = call(tmp_path, img)
    assert f2.submits == [] and f2.polls == 0 and f2.downloads == 0
    assert res.task_id == "cgt-test-1"


def test_crash_between_submit_and_saving_id_reuses_idempotency_key(tmp_path, fake):
    img = _img(tmp_path)
    f = fake()
    # 模拟：状态已落盘（submitting）但进程在拿到任务 ID 前崩溃
    spec = fliq.validate_spec(img, aspect_ratio="9:16", resolution="720p", duration_sec=5)
    fp = fliq.request_fingerprint(model=fliq.SEEDANCE25_MODEL, prompt="裤子轻轻摆动",
                                  image_sha256=fliq._sha256_file(img), spec=spec, generate_audio=False)
    fliq.save_state(str(tmp_path / "out.mp4"), {
        "version": 1, "provider": "fliq", "model": fliq.SEEDANCE25_MODEL, "fingerprint": fp,
        "idempotency_key": "idem-fixed", "request": {"duration": 5, "generate_audio": False},
        "estimated_cost_cny": 1.0, "status": "submitting", "task_id": "",
    })
    call(tmp_path, img)
    assert f.submit_headers[0]["idempotency-key"] == "idem-fixed"


def test_failed_task_raises_and_next_run_is_a_new_submission(tmp_path, fake):
    img = _img(tmp_path)
    fake(final="failed")
    with pytest.raises(RuntimeError, match="failed"):
        call(tmp_path, img)
    f2 = fake()
    call(tmp_path, img)
    assert len(f2.submits) == 1  # 失败任务不扣费，重跑是新提交
    assert list(tmp_path.glob("out.mp4.fliq.json.cgt-test-1.failed"))


def test_changed_request_does_not_reuse_old_task(tmp_path, fake):
    img = _img(tmp_path)
    fake(poll_failures=10_000)
    with pytest.raises(ProviderPendingError):
        call(tmp_path, img, timeout_sec=0.2)
    f2 = fake()
    call(tmp_path, img, duration_sec=6)
    assert len(f2.submits) == 1 and f2.submits[0]["duration"] == 6


# ── 安全下载 ──


@pytest.mark.parametrize("url", [
    "http://files.letsfliq.com/d/x",
    "https://evil.example.com/d/x",
    "https://letsfliq.com.evil.example/d/x",
    "file:///etc/passwd",
])
def test_download_url_allowlist(url):
    with pytest.raises(fliq.UnsafeDownloadError):
        fliq.check_download_url(url)


def test_download_rejects_non_mp4_body(tmp_path, fake):
    fake(body=b"<html>nope</html>" * 10, content_type="application/octet-stream")
    with pytest.raises(fliq.UnsafeDownloadError, match="MP4"):
        call(tmp_path, _img(tmp_path))
    assert not (tmp_path / "out.mp4").exists() and not (tmp_path / "out.mp4.part").exists()


def test_download_rejects_foreign_host(tmp_path, fake):
    fake(video_host="evil.example.com")
    with pytest.raises(fliq.UnsafeDownloadError, match="白名单"):
        call(tmp_path, _img(tmp_path))


def test_download_size_limit(tmp_path, fake):
    fake(body=MP4_BYTES + b"\x00" * 5000)
    with pytest.raises(fliq.UnsafeDownloadError, match="上限"):
        run(fliq.safe_download("https://files.letsfliq.com/d/x", str(tmp_path / "o.mp4"), max_bytes=1000))


# ── 注册表 ──


def test_registry_default_is_kling4_flash():
    assert registry.default_provider_name() == "kling4_flash"
    caps = registry.get_capabilities("fliq")
    assert caps.strict_spec and min(caps.durations) == 4 and max(caps.durations) == 30


def test_registry_passes_exact_duration_and_does_not_fall_back_on_spec_error(tmp_path, fake, monkeypatch):
    called = []

    async def fake_kling(**kw):
        called.append(kw)
        raise AssertionError("不应该降级到可灵")

    monkeypatch.setitem(registry._REGISTRY, "kling", registry._Entry(
        caps=registry.get_capabilities("kling"), fn=fake_kling, cost_fn=lambda d: 0.0))
    f = fake()
    with pytest.raises(ProviderSpecError, match="时长"):
        run(registry.generate_video(image_path=_img(tmp_path), prompt="x", output_path=str(tmp_path / "o.mp4"),
                                    duration_sec=4.6, aspect_ratio="9:16", provider="fliq"))
    assert called == [] and f.submits == []


def test_registry_does_not_fall_back_on_pending(tmp_path, fake, monkeypatch):
    called = []

    async def fake_kling(**kw):
        called.append(kw)
        raise AssertionError("不应该降级到可灵（会重复扣费）")

    monkeypatch.setitem(registry._REGISTRY, "kling", registry._Entry(
        caps=registry.get_capabilities("kling"), fn=fake_kling, cost_fn=lambda d: 0.0))
    monkeypatch.setattr(get_settings(), "fliq_poll_timeout_sec", 0.2, raising=False)
    monkeypatch.setattr(get_settings(), "fliq_poll_interval_sec", 0.01, raising=False)
    fake(poll_failures=10_000)
    with pytest.raises(ProviderPendingError):
        run(registry.generate_video(image_path=_img(tmp_path), prompt="x", output_path=str(tmp_path / "o.mp4"),
                                    duration_sec=5, aspect_ratio="9:16", provider="fliq"))
    assert called == []
