from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest

from config.settings import Settings
from layers.L3_visual.providers.base import ImageResult, VideoResult
from tests.http_fakes import add_stream_support, png_bytes

BASE = "https://openrouter.example/api/v1"


class FakeResponse:
    def __init__(self, data=None, *, content: bytes = b"", status_code: int = 200, headers: dict | None = None):
        self._data = data if data is not None else {}
        self.content = content
        self.status_code = status_code
        self.headers = headers or {}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeAsyncClient:
    def __init__(self, *, routes, **kwargs):
        self.routes = {key: list(value) for key, value in routes.items()}
        self.posts = []
        self.gets = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def _next(self, method, url):
        return self.routes[(method, url)].pop(0)

    async def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return self._next("POST", url)

    async def get(self, url, **kwargs):
        self.gets.append((url, kwargs))
        return self._next("GET", url)


add_stream_support(FakeAsyncClient)


def _settings(**overrides):
    values = {
        "openrouter_api_key": "or-key",
        "openrouter_base_url": BASE,
        "openrouter_image_model": "black-forest-labs/flux.2-klein-4b",
        "openrouter_video_model": "x-ai/grok-imagine-video-1.5-lite",
        "openrouter_video_resolution": "480p",
        "openrouter_video_generate_audio": False,
        "openrouter_http_referer": "https://github.com/myccarl/ai-shortVideo-pipeline",
        "openrouter_app_title": "myAiVideos",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _mp4(tag: bytes) -> bytes:
    """Bytes that pass the MP4 header check (size + 'ftyp' box), tagged for assertions."""
    return b"\x00\x00\x00\x18ftypmp42" + tag


PUBLIC_IP = "93.184.216.34"


def _fake_dns(monkeypatch, mapping: dict[str, str] | None = None, default: str = PUBLIC_IP):
    """Answer DNS from a table so tests never depend on the machine's resolver or proxy."""
    import socket

    from layers.L3_visual.providers import safe_download

    def _resolve(host, port):
        addr = (mapping or {}).get(host, default)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port))]

    monkeypatch.setattr(safe_download, "_resolve", _resolve)


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    _fake_dns(monkeypatch)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    import layers.L3_visual.providers.openrouter as module

    async def _sleep(_delay):
        return None

    monkeypatch.setattr(module.asyncio, "sleep", _sleep)


def test_settings_preserve_kling_defaults(monkeypatch):
    monkeypatch.delenv("VISUAL_IMAGE_PROVIDER", raising=False)
    monkeypatch.delenv("VISUAL_VIDEO_PROVIDER", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    s = Settings(_env_file=None)
    assert s.visual_image_provider == "kling_image3"
    assert s.visual_video_provider == "kling4_flash"
    assert s.openrouter_image_model == "black-forest-labs/flux.2-klein-4b"
    assert s.openrouter_video_model == "x-ai/grok-imagine-video-1.5-lite"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("openrouter", True),
        (" OpenRouter ", True),
        ("openrouter_ai", True),
        ("openrouter-ai", True),
        ("kling", False),
        ("atlascloud", False),
        ("", False),
        (None, False),
    ],
)
def test_is_openrouter_provider_aliases(raw, expected):
    from layers.L3_visual.providers.openrouter import is_openrouter_provider

    assert is_openrouter_provider(raw) is expected


@pytest.mark.anyio
async def test_missing_api_key_raises(monkeypatch, tmp_path):
    import layers.L3_visual.providers.openrouter as module

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(module, "get_settings", lambda: _settings(openrouter_api_key=""))

    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        await module.text_to_image("prompt", str(tmp_path / "out.png"))


@pytest.mark.anyio
async def test_text_to_image_url_response_and_headers(monkeypatch, tmp_path):
    import layers.L3_visual.providers.openrouter as module

    ref = tmp_path / "char.png"
    ref.write_bytes(b"ref-png")

    fake = FakeAsyncClient(
        routes={
            ("POST", f"{BASE}/images"): [
                FakeResponse({"data": [{"url": "https://cdn.example/img.png"}]})
            ],
            ("GET", "https://cdn.example/img.png"): [FakeResponse(content=png_bytes(b"img-bytes"))],
        }
    )
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake)

    out = tmp_path / "frame.png"
    result = await module.text_to_image(
        "cinematic scene",
        str(out),
        aspect_ratio="9:16",
        character_ref_path=str(ref),
        positive_suffix="film grain",
    )

    assert result == ImageResult(
        url="https://cdn.example/img.png",
        local_path=str(out),
        model="black-forest-labs/flux.2-klein-4b",
    )
    assert out.read_bytes() == png_bytes(b"img-bytes")

    post_url, post_kw = fake.posts[0]
    assert post_url == f"{BASE}/images"
    assert post_kw["headers"]["Authorization"] == "Bearer or-key"
    assert post_kw["headers"]["HTTP-Referer"] == "https://github.com/myccarl/ai-shortVideo-pipeline"
    assert post_kw["headers"]["X-Title"] == "myAiVideos"
    assert post_kw["json"]["prompt"] == "cinematic scene, film grain"
    assert post_kw["json"]["aspect_ratio"] == "9:16"
    assert post_kw["json"]["input_references"][0]["image_url"]["url"].startswith("data:image/png;base64,")

    # CDN download must NOT receive Authorization.
    get_url, get_kw = fake.gets[0]
    assert get_url == "https://cdn.example/img.png"
    assert get_kw["headers"] is None


@pytest.mark.anyio
async def test_text_to_image_b64_json_and_custom_attribution(monkeypatch, tmp_path):
    import layers.L3_visual.providers.openrouter as module

    encoded = base64.b64encode(b"decoded-png").decode()
    fake = FakeAsyncClient(
        routes={
            ("POST", f"{BASE}/images"): [FakeResponse({"data": [{"b64_json": encoded}]})],
        }
    )
    monkeypatch.setattr(
        module,
        "get_settings",
        lambda: _settings(
            openrouter_http_referer="https://custom.example",
            openrouter_app_title="CustomTitle",
        ),
    )
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake)

    out = tmp_path / "out.png"
    result = await module.text_to_image("scene", str(out), size="1024x1024")
    assert result.local_path == str(out)
    assert out.read_bytes() == b"decoded-png"
    assert fake.posts[0][1]["json"]["size"] == "1024x1024"
    assert "aspect_ratio" not in fake.posts[0][1]["json"]
    assert fake.posts[0][1]["headers"]["HTTP-Referer"] == "https://custom.example"
    assert fake.posts[0][1]["headers"]["X-Title"] == "CustomTitle"


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (f"{BASE}/videos/abc/content", True),
        (f"{BASE}/videos/models", True),
        ("https://openrouter.example/api/v1evil/x", False),
        ("https://openrouter.example.evil.com/api/v1/videos", False),
        ("https://openrouter.example:8443/api/v1/videos", False),
        ("http://openrouter.example/api/v1/videos", False),
        ("https://user@openrouter.example/api/v1/videos", False),
        ("https://storage.googleapis.com/bucket/video.mp4", False),
        ("not-a-url", False),
    ],
)
def test_is_api_url_boundary(monkeypatch, target, expected):
    import layers.L3_visual.providers.openrouter as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    assert module._is_api_url(target) is expected


@pytest.mark.anyio
async def test_video_generation_catalog_validation_poll_and_redirect_auth_stripping(monkeypatch, tmp_path):
    import layers.L3_visual.providers.openrouter as module

    frame = tmp_path / "keyframe.png"
    frame.write_bytes(b"frame-bytes")

    catalog_payload = {
        "data": [
            {
                "id": "x-ai/grok-imagine-video-1.5-lite",
                "supported_durations": [4, 8, 12],
                "supported_resolutions": ["480p", "720p"],
                "supported_aspect_ratios": ["16:9", "9:16"],
                "generate_audio": False,
            }
        ]
    }
    fake = FakeAsyncClient(
        routes={
            ("GET", f"{BASE}/videos/models"): [FakeResponse(catalog_payload)],
            ("POST", f"{BASE}/videos"): [FakeResponse({"id": "vid-1"})],
            ("GET", f"{BASE}/videos/vid-1"): [
                FakeResponse({"status": "processing"}),
                FakeResponse({"status": "completed", "usage": {"cost": 0.08}}),
            ],
            ("GET", f"{BASE}/videos/vid-1/content"): [
                FakeResponse(
                    status_code=302,
                    headers={"Location": "https://cdn.storage.example/signed.mp4"},
                )
            ],
            ("GET", "https://cdn.storage.example/signed.mp4"): [
                FakeResponse(content=_mp4(b"mp4-bytes"))
            ],
        }
    )
    monkeypatch.setattr(module, "get_settings", lambda: _settings(openrouter_video_resolution="720p", openrouter_video_generate_audio=False))
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake)

    out = tmp_path / "clip.mp4"
    result = await module.image_to_video(
        str(frame),
        "slow zoom in",
        str(out),
        duration_sec=8,
        aspect_ratio="9:16",
    )

    assert result.url == f"{BASE}/videos/vid-1/content"
    assert result.local_path == str(out)
    assert result.duration_sec == 8.0
    assert result.task_id == "vid-1"
    assert result.model == "x-ai/grok-imagine-video-1.5-lite"
    assert result.cost_usd == 0.08
    assert result.cost_is_estimate is False
    assert result.cost_cny > 0
    assert result.usage == {"cost": 0.08}
    assert out.read_bytes() == _mp4(b"mp4-bytes")

    post_body = fake.posts[0][1]["json"]
    assert post_body["duration"] == 8
    assert post_body["resolution"] == "720p"
    assert post_body["aspect_ratio"] == "9:16"
    assert "generate_audio" not in post_body  # omitted because model spec has generate_audio=False
    assert post_body["frame_images"] == [
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{base64.b64encode(b'frame-bytes').decode()}"},
            "frame_type": "first_frame",
        }
    ]

    # Attribution headers sent on catalog, create, poll, and API content hop; stripped on CDN redirect hop.
    assert fake.posts[0][1]["headers"]["HTTP-Referer"] == "https://github.com/myccarl/ai-shortVideo-pipeline"
    assert fake.posts[0][1]["headers"]["X-Title"] == "myAiVideos"
    for get_url, get_kw in fake.gets:
        if get_url.startswith(BASE):
            assert get_kw["headers"]["Authorization"] == "Bearer or-key"
            assert get_kw["headers"]["HTTP-Referer"] == "https://github.com/myccarl/ai-shortVideo-pipeline"
            assert get_kw["headers"]["X-Title"] == "myAiVideos"
        else:
            assert get_url == "https://cdn.storage.example/signed.mp4"
            assert get_kw["headers"] is None


@pytest.mark.anyio
async def test_video_uses_polling_url_and_signed_urls_without_auth(monkeypatch, tmp_path):
    import layers.L3_visual.providers.openrouter as module

    frame = tmp_path / "frame.png"
    frame.write_bytes(b"img")

    fake = FakeAsyncClient(
        routes={
            ("GET", f"{BASE}/videos/models"): [FakeResponse(status_code=500)],  # best-effort fallback
            ("POST", f"{BASE}/videos"): [
                FakeResponse({"id": "vid-2", "polling_url": f"{BASE}/regional/videos/vid-2"})
            ],
            ("GET", f"{BASE}/regional/videos/vid-2"): [
                FakeResponse({"status": "completed", "urls": ["https://signed.cdn.example/v.mp4"]})
            ],
            ("GET", "https://signed.cdn.example/v.mp4"): [FakeResponse(content=_mp4(b"signed-mp4"))],
        }
    )
    monkeypatch.setattr(module, "get_settings", lambda: _settings(openrouter_video_generate_audio=True))
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake)

    out = tmp_path / "signed.mp4"
    result = await module.image_to_video(str(frame), "pan", str(out), duration_sec=4)
    assert result.url == "https://signed.cdn.example/v.mp4"
    assert out.read_bytes() == _mp4(b"signed-mp4")
    assert fake.posts[0][1]["json"]["generate_audio"] is True
    assert fake.gets[-1] == ("https://signed.cdn.example/v.mp4", {"headers": None, "follow_redirects": False})


@pytest.mark.anyio
async def test_openrouter_video_provider_caches_catalog_per_client(monkeypatch, tmp_path):
    import layers.L3_visual.providers.openrouter as module

    frame = tmp_path / "frame.png"
    frame.write_bytes(b"img")

    fake = FakeAsyncClient(
        routes={
            ("GET", f"{BASE}/videos/models"): [
                FakeResponse({"data": [{"id": "x-ai/grok-imagine-video-1.5-lite", "supported_durations": [4, 8]}]})
            ],
            ("POST", f"{BASE}/videos"): [FakeResponse({"id": "v1"}), FakeResponse({"id": "v2"})],
            ("GET", f"{BASE}/videos/v1"): [FakeResponse({"status": "completed", "urls": ["https://cdn.example/1.mp4"]})],
            ("GET", f"{BASE}/videos/v2"): [FakeResponse({"status": "completed", "urls": ["https://cdn.example/2.mp4"]})],
            ("GET", "https://cdn.example/1.mp4"): [FakeResponse(content=_mp4(b"one"))],
            ("GET", "https://cdn.example/2.mp4"): [FakeResponse(content=_mp4(b"two"))],
        }
    )
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake)

    client = module.OpenRouterVideoProvider(output_dir=str(tmp_path))
    r1 = await client.image_to_video(str(frame), "p1", duration_sec=4)
    r2 = await client.image_to_video(str(frame), "p2", duration_sec=4)

    assert r1.task_id == "v1"
    assert r2.task_id == "v2"
    catalog_gets = [url for url, _ in fake.gets if url.endswith("/videos/models")]
    assert len(catalog_gets) == 1


@pytest.mark.anyio
async def test_video_failure_states_and_missing_frame(monkeypatch, tmp_path):
    import layers.L3_visual.providers.openrouter as module

    with pytest.raises(FileNotFoundError):
        await module.image_to_video(str(tmp_path / "missing.png"), "p", str(tmp_path / "out.mp4"))

    frame = tmp_path / "frame.png"
    frame.write_bytes(b"img")
    fake = FakeAsyncClient(
        routes={
            ("GET", f"{BASE}/videos/models"): [FakeResponse({"data": []})],
            ("POST", f"{BASE}/videos"): [FakeResponse({"id": "v-fail"})],
            ("GET", f"{BASE}/videos/v-fail"): [
                FakeResponse({"status": "failed", "error": {"message": "safety block"}})
            ],
        }
    )
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake)

    with pytest.raises(RuntimeError, match="safety block"):
        await module.image_to_video(str(frame), "p", str(tmp_path / "out.mp4"))


@pytest.mark.anyio
async def test_l3_routing_dispatches_to_openrouter(monkeypatch, tmp_path):
    import layers.L3_visual.text_to_image as t2i
    import layers.L3_visual.image_to_video as i2v
    import layers.L3_visual.providers.openrouter as or_mod
    from layers.L3_visual.providers import registry as video_registry

    called = {}

    async def fake_img(**kwargs):
        called["image"] = kwargs
        return ImageResult(url="https://cdn.example/i.png", local_path=kwargs["output_path"], model="m")

    async def fake_vid(**kwargs):
        called["video"] = kwargs
        return VideoResult(url="https://cdn.example/v.mp4", local_path=kwargs["output_path"], duration_sec=4, task_id="t1", model="m")

    monkeypatch.setattr(
        t2i,
        "get_settings",
        lambda: SimpleNamespace(
            visual_image_provider="openrouter_ai",
            openrouter_image_model="black-forest-labs/flux.2-klein-4b",
            kling_image_model="kling-v1-5",
            clip_consistency_enabled=False,
        ),
    )
    monkeypatch.setattr("layers.L3_visual.providers.openrouter.text_to_image", fake_img)

    monkeypatch.setattr(
        video_registry,
        "get_settings",
        lambda: SimpleNamespace(visual_video_provider="openrouter-ai", video_provider_fallback=""),
    )
    monkeypatch.setattr(or_mod, "image_to_video", fake_vid)

    img_res = await t2i.generate_image("hero", str(tmp_path / "i.png"))
    vid_res = await i2v.image_to_video(str(tmp_path / "i.png"), "motion", str(tmp_path / "v.mp4"))

    assert img_res.local_path == str(tmp_path / "i.png")
    assert vid_res.task_id == "t1"
    assert vid_res.provider == "openrouter"
    assert called["image"]["model"] == "black-forest-labs/flux.2-klein-4b"
    assert called["video"]["prompt"] == "motion"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "bad_kwargs, settings_overrides, expected",
    [
        ({"duration_sec": 5}, {}, "does not support duration=5s"),
        ({"duration_sec": 4}, {"openrouter_video_resolution": "1080p"}, "supported_resolutions='1080p'"),
        ({"duration_sec": 4, "aspect_ratio": "1:1"}, {}, "supported_aspect_ratios='1:1'"),
        ({"duration_sec": 4}, {"openrouter_video_generate_audio": True}, "does not support generate_audio=True"),
    ],
)
async def test_video_rejects_unsupported_parameters_without_submitting(
    monkeypatch, tmp_path, bad_kwargs, settings_overrides, expected
):
    import layers.L3_visual.providers.openrouter as module

    frame = tmp_path / "keyframe.png"
    frame.write_bytes(b"frame-bytes")
    catalog_payload = {
        "data": [
            {
                "id": "x-ai/grok-imagine-video-1.5-lite",
                "supported_durations": [4, 8],
                "supported_resolutions": ["480p", "720p"],
                "supported_aspect_ratios": ["16:9", "9:16"],
                "generate_audio": False,
            }
        ]
    }
    fake = FakeAsyncClient(routes={("GET", f"{BASE}/videos/models"): [FakeResponse(catalog_payload)]})
    monkeypatch.setattr(module, "get_settings", lambda: _settings(**settings_overrides))
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake)

    with pytest.raises(ValueError, match=expected):
        await module.image_to_video(str(frame), "prompt", str(tmp_path / "out.mp4"), **bad_kwargs)
    assert fake.posts == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    "bad_url",
    [
        "http://cdn.storage.example/video.mp4",
        "https://localhost/video.mp4",
        "https://127.0.0.1/video.mp4",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/video.mp4",
        "https://user:pass@cdn.storage.example/video.mp4",
    ],
)
async def test_download_rejects_untrusted_destinations_and_redirects(monkeypatch, tmp_path, bad_url):
    import layers.L3_visual.providers.openrouter as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    fake = FakeAsyncClient(
        routes={
            ("GET", f"{BASE}/videos/vid-1/content"): [
                FakeResponse(status_code=302, headers={"Location": bad_url})
            ]
        }
    )

    with pytest.raises(RuntimeError):
        await module._download(fake, bad_url, str(tmp_path / "direct.mp4"))
    assert fake.gets == []

    with pytest.raises(RuntimeError):
        await module._download(fake, f"{BASE}/videos/vid-1/content", str(tmp_path / "redir.mp4"))
    assert len(fake.gets) == 1


@pytest.mark.anyio
async def test_video_persists_job_id_and_resumes_without_resubmitting(monkeypatch, tmp_path):
    import json
    import layers.L3_visual.providers.openrouter as module

    frame = tmp_path / "keyframe.png"
    frame.write_bytes(b"frame-bytes")
    out = tmp_path / "clip.mp4"

    # First attempt: POST succeeds with vid-99, then download fails
    fake_first = FakeAsyncClient(
        routes={
            ("GET", f"{BASE}/videos/models"): [FakeResponse({"data": []})],
            ("POST", f"{BASE}/videos"): [FakeResponse({"id": "vid-99"})],
            ("GET", f"{BASE}/videos/vid-99"): [
                FakeResponse({"status": "completed", "urls": ["https://cdn.storage.example/v99.mp4"], "usage": {"cost": 0.12}})
            ],
            ("GET", "https://cdn.storage.example/v99.mp4"): [FakeResponse(status_code=502)],
        }
    )
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_first)

    with pytest.raises(RuntimeError, match="HTTP 502"):
        await module.image_to_video(str(frame), "same prompt", str(out), duration_sec=4, aspect_ratio="9:16")

    receipt_file = tmp_path / "clip.mp4.openrouter.json"
    assert receipt_file.is_file()
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    assert receipt["task_id"] == "vid-99"
    assert receipt["status"] == "submitted"
    assert len(fake_first.posts) == 1

    # Second attempt: resumes vid-99 without calling POST /videos again
    fake_retry = FakeAsyncClient(
        routes={
            ("GET", f"{BASE}/videos/models"): [FakeResponse({"data": []})],
            ("GET", f"{BASE}/videos/vid-99"): [
                FakeResponse({"status": "completed", "urls": ["https://cdn.storage.example/v99.mp4"], "usage": {"cost": 0.12}})
            ],
            ("GET", "https://cdn.storage.example/v99.mp4"): [FakeResponse(content=_mp4(b"recovered-mp4"))],
        }
    )
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_retry)

    result = await module.image_to_video(str(frame), "same prompt", str(out), duration_sec=4, aspect_ratio="9:16")
    assert fake_retry.posts == []
    assert result.task_id == "vid-99"
    assert result.cost_usd == 0.12
    assert out.read_bytes() == _mp4(b"recovered-mp4")
    completed_receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    assert completed_receipt["status"] == "completed"
    assert completed_receipt["cost_usd"] == 0.12


@pytest.mark.anyio
async def test_image_records_usage_cost_usd(monkeypatch, tmp_path):
    import layers.L3_visual.providers.openrouter as module

    b64 = base64.b64encode(b"img-bytes").decode()
    fake = FakeAsyncClient(
        routes={
            ("POST", f"{BASE}/images"): [
                FakeResponse({"data": [{"b64_json": b64}], "usage": {"cost": 0.015}})
            ]
        }
    )
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake)

    res = await module.text_to_image("prompt", str(tmp_path / "img.png"))
    assert res.cost_usd == 0.015


@pytest.mark.anyio
async def test_download_accepts_fake_ip_proxy_dns(monkeypatch, tmp_path):
    """A local proxy in fake-IP mode resolves every host into 198.18.0.0/15; that must not block downloads."""
    import layers.L3_visual.providers.openrouter as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    _fake_dns(monkeypatch, default="198.18.0.42")
    fake = FakeAsyncClient(routes={("GET", "https://cdn.example/v.mp4"): [FakeResponse(content=_mp4(b"x"))]})

    out = tmp_path / "v.mp4"
    await module._download(fake, "https://cdn.example/v.mp4", str(out), expect_mp4=True)
    assert out.read_bytes() == _mp4(b"x")


@pytest.mark.anyio
async def test_fake_ip_dns_can_be_disabled_and_literal_fake_ip_is_refused(monkeypatch, tmp_path):
    import layers.L3_visual.providers.openrouter as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings(openrouter_allow_fake_ip_dns=False))
    _fake_dns(monkeypatch, default="198.18.0.42")
    fake = FakeAsyncClient(routes={})
    with pytest.raises(RuntimeError, match="non-global"):
        await module._download(fake, "https://cdn.example/v.mp4", str(tmp_path / "a.mp4"))

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    with pytest.raises(RuntimeError, match="non-global"):
        await module._download(fake, "https://198.18.0.42/v.mp4", str(tmp_path / "b.mp4"))
    assert fake.gets == []


@pytest.mark.anyio
@pytest.mark.parametrize("resolved", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "192.168.1.2"])
async def test_download_refuses_hosts_resolving_to_private_addresses(monkeypatch, tmp_path, resolved):
    import layers.L3_visual.providers.openrouter as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    _fake_dns(monkeypatch, {"cdn.example": resolved})
    fake = FakeAsyncClient(routes={})
    with pytest.raises(RuntimeError, match="non-global"):
        await module._download(fake, "https://cdn.example/v.mp4", str(tmp_path / "v.mp4"))
    assert fake.gets == []


@pytest.mark.anyio
async def test_video_download_rejects_non_mp4_and_leaves_no_file(monkeypatch, tmp_path):
    import layers.L3_visual.providers.openrouter as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    fake = FakeAsyncClient(
        routes={("GET", "https://cdn.example/v.mp4"): [FakeResponse(content=b"<html>error page</html>")]}
    )
    out = tmp_path / "v.mp4"
    with pytest.raises(RuntimeError, match="MP4"):
        await module._download(fake, "https://cdn.example/v.mp4", str(out), expect_mp4=True)
    assert not out.exists()
    assert not (tmp_path / "v.mp4.part").exists()


@pytest.mark.anyio
async def test_text_to_image_rejects_invalid_base64(monkeypatch, tmp_path):
    import layers.L3_visual.providers.openrouter as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    fake = FakeAsyncClient(
        routes={("POST", f"{BASE}/images"): [FakeResponse({"data": [{"b64_json": "not base64!!"}]})]}
    )
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake)
    out = tmp_path / "img.png"
    with pytest.raises(RuntimeError, match="invalid base64"):
        await module.text_to_image("a cat", str(out))
    assert not out.exists()


def test_registry_estimates_openrouter_cost_when_usage_cost_missing(monkeypatch):
    import layers.L3_visual.providers.registry as registry

    monkeypatch.setattr(
        registry, "get_settings", lambda: SimpleNamespace(openrouter_usd_per_sec=0.1, usd_cny_rate=7.0)
    )
    assert registry._openrouter_cost(5) == pytest.approx(3.5)
    assert registry._entry("openrouter").cost_fn is registry._openrouter_cost
