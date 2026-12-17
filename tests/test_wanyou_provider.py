from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import pytest

from config.settings import Settings
from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError
from tests.http_fakes import add_stream_support

BASE = "https://lxmone.xyz/v1"
CATALOG_URL = "https://lxmone.xyz/api/v1/docs/model-catalog"
PUBLIC_IP = "93.184.216.34"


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
        "wanyou_api_key": "test-wanyou-token",
        "wanyou_base_url": BASE,
        "wanyou_image_model": "gpt-image-2",
        "wanyou_video_model": "seedance2.5-720s",
        "wanyou_video_resolution": "720p",
        "wanyou_video_generate_audio": False,
        "wanyou_poll_timeout_sec": 60,
        "wanyou_poll_interval_sec": 0.01,
        "wanyou_cny_per_sec": 0.5,
        "wanyou_allow_fake_ip_dns": True,
        "usd_cny_rate": 7.2,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _mp4(tag: bytes) -> bytes:
    return b"\x00\x00\x00\x18ftypmp42" + tag


def _fake_dns(monkeypatch, mapping: dict[str, str] | None = None, default: str = PUBLIC_IP):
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
    import layers.L3_visual.providers.wanyou as module

    async def _sleep(_delay):
        return None

    monkeypatch.setattr(module.asyncio, "sleep", _sleep)


def test_settings_preserve_kling_defaults(monkeypatch):
    monkeypatch.delenv("VISUAL_IMAGE_PROVIDER", raising=False)
    monkeypatch.delenv("VISUAL_VIDEO_PROVIDER", raising=False)
    monkeypatch.delenv("WANYOU_API_KEY", raising=False)
    s = Settings(_env_file=None)
    assert s.visual_image_provider == "kling_image3"
    assert s.visual_video_provider == "kling4_flash"
    assert s.wanyou_base_url == "https://lxmone.xyz/v1"
    assert s.wanyou_image_model == "gpt-image-2"
    assert s.wanyou_video_model == "seedance2.5-720s"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("wanyou", True),
        (" WanYou ", True),
        ("lxmone", True),
        ("lxmone.xyz", True),
        ("lxmone_xyz", True),
        ("kling", False),
        ("openrouter", False),
        ("", False),
        (None, False),
    ],
)
def test_is_wanyou_provider_aliases(raw, expected):
    from layers.L3_visual.providers.wanyou import is_wanyou_provider

    assert is_wanyou_provider(raw) is expected


@pytest.mark.anyio
async def test_missing_api_key_raises(monkeypatch, tmp_path):
    import layers.L3_visual.providers.wanyou as module

    monkeypatch.delenv("WANYOU_API_KEY", raising=False)
    monkeypatch.delenv("LXMONE_API_KEY", raising=False)
    monkeypatch.setattr(module, "get_settings", lambda: _settings(wanyou_api_key=""))

    with pytest.raises(RuntimeError, match="WANYOU_API_KEY"):
        await module.text_to_image("prompt", str(tmp_path / "out.png"))


@pytest.mark.anyio
async def test_fetch_live_models_filters_available_and_purpose(monkeypatch):
    import layers.L3_visual.providers.wanyou as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings(wanyou_api_key=""))
    client = FakeAsyncClient(
        routes={
            ("GET", CATALOG_URL): [
                FakeResponse(
                    {
                        "models": [
                            {"id": "seedance2.5-720s", "purpose": "video", "available": True},
                            {"id": "wan3.0-video", "purpose": "video", "available": True},
                            {"id": "retired-demo-model", "purpose": "video", "available": False},
                            {"id": "gpt-image-2", "purpose": "image", "available": True},
                        ]
                    }
                )
            ]
        }
    )

    videos = await module.fetch_live_models(purpose="video", client=client)
    assert [m["id"] for m in videos] == ["seedance2.5-720s", "wan3.0-video"]
    # Zero-auth endpoint must not send Authorization header
    assert client.gets[0][1].get("headers") is None


@pytest.mark.anyio
async def test_text_to_image_json_without_ref(monkeypatch, tmp_path):
    import layers.L3_visual.providers.wanyou as module

    cdn_url = "https://cdn.example.com/generated.png"
    client = FakeAsyncClient(
        routes={
            ("POST", f"{BASE}/images/generations"): [
                FakeResponse({"data": [{"url": cdn_url}]})
            ],
            ("GET", cdn_url): [FakeResponse(content=b"\x89PNG\r\n\x1a\nfake-png")],
        }
    )
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client)

    out = tmp_path / "t2i.png"
    res = await module.text_to_image("minimalist ceramic vase", str(out), aspect_ratio="9:16")

    assert res.local_path == str(out)
    assert res.model == "gpt-image-2"
    assert out.read_bytes().startswith(b"\x89PNG")
    post_url, post_kw = client.posts[0]
    assert post_url == f"{BASE}/images/generations"
    assert post_kw["json"]["size"] == "1024x1536"
    assert post_kw["headers"]["Authorization"] == "Bearer test-wanyou-token"
    # CDN download must NOT leak Bearer auth
    assert client.gets[0][1]["headers"] is None


@pytest.mark.anyio
async def test_text_to_image_multipart_edits_with_ref(monkeypatch, tmp_path):
    import layers.L3_visual.providers.wanyou as module

    ref = tmp_path / "product.png"
    ref.write_bytes(b"\x89PNG\r\n\x1a\nref-product")
    b64_img = base64.b64encode(b"\x89PNG\r\n\x1a\nedited-product").decode("ascii")
    client = FakeAsyncClient(
        routes={
            ("POST", f"{BASE}/images/edits"): [
                FakeResponse({"data": [{"b64_json": b64_img}]})
            ],
        }
    )
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client)

    out = tmp_path / "edited.png"
    res = await module.text_to_image(
        "place product on marble desk",
        str(out),
        aspect_ratio="16:9",
        character_ref_path=str(ref),
    )

    assert res.local_path == str(out)
    assert out.read_bytes() == b"\x89PNG\r\n\x1a\nedited-product"
    post_url, post_kw = client.posts[0]
    assert post_url == f"{BASE}/images/edits"
    assert post_kw["data"]["model"] == "gpt-image-2"
    assert post_kw["data"]["size"] == "1536x1024"
    assert "Content-Type" not in post_kw["headers"]
    assert post_kw["files"][0][0] == "image[]"
    assert post_kw["files"][0][1][1] == b"\x89PNG\r\n\x1a\nref-product"


@pytest.mark.anyio
async def test_seedance25_assets_payload_and_cdn_download(monkeypatch, tmp_path):
    import layers.L3_visual.providers.wanyou as module

    frame1 = tmp_path / "first.png"
    frame2 = tmp_path / "ref.png"
    frame1.write_bytes(b"img-one")
    frame2.write_bytes(b"img-two")

    cdn_mp4 = "https://cdn.example.com/video-123.mp4"
    client = FakeAsyncClient(
        routes={
            ("POST", f"{BASE}/videos"): [FakeResponse({"id": "vid_123", "status": "queued"})],
            ("GET", f"{BASE}/videos/vid_123"): [
                FakeResponse({"id": "vid_123", "status": "in_progress"}),
                FakeResponse(
                    {
                        "id": "vid_123",
                        "status": "completed",
                        "duration": 5,
                        "metadata": {"direct_url": cdn_mp4},
                    }
                ),
            ],
            ("GET", cdn_mp4): [FakeResponse(content=_mp4(b"seedance25"))],
        }
    )
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client)

    out = tmp_path / "clip.mp4"
    res = await module.image_to_video(
        str(frame1),
        "slow cinematic dolly push in",
        str(out),
        duration_sec=5,
        aspect_ratio="9:16",
        ref_image_paths=[str(frame2)],
    )

    assert res.task_id == "vid_123"
    assert res.ref_images_used == 1
    assert out.read_bytes() == _mp4(b"seedance25")

    post_url, post_kw = client.posts[0]
    assert post_url == f"{BASE}/videos"
    body = post_kw["json"]
    assert body["model"] == "seedance2.5-720s"
    assert body["size"] == "9:16"
    assert body["prompt"].startswith("@image1 ")
    assert len(body["assets"]) == 2
    assert body["assets"][0] == {
        "category": "image",
        "data_base64": base64.b64encode(b"img-one").decode("ascii"),
    }
    # CDN GET must not include Authorization header
    cdn_get = [kw for u, kw in client.gets if u == cdn_mp4][0]
    assert cdn_get["headers"] is None


@pytest.mark.anyio
async def test_video_protocol_routing_for_wan_minimax_and_protocol_b(monkeypatch, tmp_path):
    import layers.L3_visual.providers.wanyou as module

    frame = tmp_path / "first.png"
    frame.write_bytes(b"\x89PNGfirst")
    monkeypatch.setattr(module, "get_settings", lambda: _settings())

    url_wan, payload_wan = module._build_video_request(
        model_id="wan3.0-video",
        prompt="product rotation",
        duration=5,
        aspect_ratio="9:16",
        resolution="720p",
        generate_audio=False,
        image_paths=[str(frame)],
    )
    assert url_wan == f"{BASE}/videos"
    assert payload_wan["duration"] == 5
    assert payload_wan["first_frame"].startswith("data:image/png;base64,")

    url_mm, payload_mm = module._build_video_request(
        model_id="minimax-h3-8s",
        prompt="studio showcase",
        duration=8,
        aspect_ratio="9:16",
        resolution="720p",
        generate_audio=True,
        image_paths=[str(frame)],
    )
    assert url_mm == f"{BASE}/videos"
    assert payload_mm["seconds"] == 8
    assert payload_mm["generate_audio"] is True

    url_pb, payload_pb = module._build_video_request(
        model_id="seedance-2-0-fast-hc",
        prompt="cinematic pan",
        duration=5,
        aspect_ratio="9:16",
        resolution="720p",
        generate_audio=False,
        image_paths=[str(frame)],
    )
    assert url_pb == f"{BASE}/videos/generations"
    assert payload_pb["duration_seconds"] == 5


@pytest.mark.anyio
async def test_seedance25_rejects_invalid_duration_and_missing_ref(monkeypatch, tmp_path):
    import layers.L3_visual.providers.wanyou as module

    frame = tmp_path / "first.png"
    frame.write_bytes(b"img")
    monkeypatch.setattr(module, "get_settings", lambda: _settings())

    with pytest.raises(ProviderSpecError, match="4..15s"):
        await module.image_to_video(str(frame), "hi", str(tmp_path / "out.mp4"), duration_sec=20)

    with pytest.raises(ProviderSpecError, match="requires at least one reference image"):
        await module.image_to_video("", "hi", str(tmp_path / "out.mp4"), duration_sec=5)


@pytest.mark.anyio
async def test_pending_error_and_safe_resume_with_authenticated_content_fallback(monkeypatch, tmp_path):
    import layers.L3_visual.providers.wanyou as module

    frame = tmp_path / "first.png"
    frame.write_bytes(b"img")
    out = tmp_path / "resume.mp4"

    # Attempt 1: create succeeds, poll fails with 502 -> raises ProviderPendingError & keeps receipt
    client1 = FakeAsyncClient(
        routes={
            ("POST", f"{BASE}/videos"): [FakeResponse({"id": "vid_resume", "status": "queued"})],
            ("GET", f"{BASE}/videos/vid_resume"): [FakeResponse(status_code=502)],
        }
    )
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client1)

    with pytest.raises(ProviderPendingError, match="vid_resume"):
        await module.image_to_video(str(frame), "camera pan", str(out), duration_sec=5)

    receipt_file = tmp_path / "resume.mp4.wanyou.json"
    assert receipt_file.is_file()
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    assert receipt["task_id"] == "vid_resume"
    assert receipt["status"] == "submitted"

    # Attempt 2: resumes existing task_id without re-POSTing, downloads via /content with Bearer auth
    content_url = f"{BASE}/videos/vid_resume/content"
    client2 = FakeAsyncClient(
        routes={
            ("GET", f"{BASE}/videos/vid_resume"): [FakeResponse({"id": "vid_resume", "status": "completed"})],
            ("GET", content_url): [FakeResponse(content=_mp4(b"resumed"))],
        }
    )
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client2)

    res = await module.image_to_video(str(frame), "camera pan", str(out), duration_sec=5)
    assert len(client2.posts) == 0
    assert res.task_id == "vid_resume"
    assert out.read_bytes() == _mp4(b"resumed")
    content_get = [kw for u, kw in client2.gets if u == content_url][0]
    assert content_get["headers"]["Authorization"] == "Bearer test-wanyou-token"


@pytest.mark.anyio
async def test_registry_and_text_to_image_dispatch(monkeypatch, tmp_path):
    from layers.L3_visual import text_to_image as t2i_module
    from layers.L3_visual.providers import registry
    from layers.L3_visual.providers.base import ImageResult, VideoResult

    caps = registry.get_capabilities("wanyou")
    assert caps.name == "wanyou"
    assert caps.max_ref_images == 4
    assert registry.get_capabilities("lxmone").name == "wanyou"

    called = {}

    async def _fake_t2i(**kw):
        called["t2i"] = kw
        return ImageResult(url="https://cdn.example.com/a.png", local_path=kw["output_path"], model="gpt-image-2")

    async def _fake_i2v(**kw):
        called["i2v"] = kw
        return VideoResult(url="https://cdn.example.com/v.mp4", local_path=kw["output_path"], duration_sec=5, task_id="t1")

    import layers.L3_visual.providers.wanyou as wanyou_mod

    monkeypatch.setattr("layers.L3_visual.providers.wanyou.text_to_image", _fake_t2i)
    monkeypatch.setattr(
        t2i_module,
        "get_settings",
        lambda: SimpleNamespace(
            visual_image_provider="wanyou",
            wanyou_image_model="gpt-image-2",
            kling_image_model="kling-v1-5",
            clip_consistency_enabled=False,
        ),
    )
    img_res = await t2i_module.generate_image("hello", str(tmp_path / "a.png"))
    assert img_res.model == "gpt-image-2"
    assert called["t2i"]["model"] == "gpt-image-2"

    monkeypatch.setattr(wanyou_mod, "image_to_video", _fake_i2v)
    monkeypatch.setattr(
        registry,
        "get_settings",
        lambda: SimpleNamespace(
            visual_video_provider="wanyou",
            video_provider_fallback="",
            wanyou_cny_per_sec=0.5,
            wanyou_api_key="test-wanyou-token",
        ),
    )
    vid_res = await registry.generate_video(
        image_path=str(tmp_path / "a.png"),
        prompt="pan",
        output_path=str(tmp_path / "v.mp4"),
        duration_sec=5,
        provider="wanyou",
    )
    assert vid_res.provider == "wanyou"
    assert vid_res.cost_cny == 2.5
    assert called["i2v"]["duration_sec"] == 5


@pytest.mark.anyio
async def test_download_blocks_non_public_hosts(monkeypatch, tmp_path):
    import layers.L3_visual.providers.wanyou as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    client = FakeAsyncClient(routes={})

    with pytest.raises(RuntimeError, match="non-global"):
        await module._download(client, "https://localhost/video.mp4", str(tmp_path / "x.mp4"))

    with pytest.raises(RuntimeError, match="non-global"):
        await module._download(client, "https://127.0.0.1/video.mp4", str(tmp_path / "x.mp4"))
