from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from config.settings import Settings
from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError
from tests.http_fakes import add_stream_support, mp4_bytes, png_bytes

BASE = "https://api.imagine.art/v1"
CDN_IMAGE = "https://cdn.imagine.art/result.png"
CDN_VIDEO = "https://cdn.imagine.art/result.mp4"
UPLOAD_URL = "https://storage.example.com/signed-upload"
ASSET_URL = "https://asset.imagine.art/processed/asset-1"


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


def _ok(data, status_code=200):
    return FakeResponse({"status": "success", "data": data}, status_code=status_code)


class FakeAsyncClient:
    def __init__(self, *, routes, **kwargs):
        self.routes = {key: list(value) for key, value in routes.items()}
        self.posts = []
        self.gets = []
        self.puts = []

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

    async def put(self, url, **kwargs):
        self.puts.append((url, kwargs))
        return self._next("PUT", url)


add_stream_support(FakeAsyncClient)


def _settings(**overrides):
    values = {
        "imagine_api_key": "test-imagine-token",
        "imagine_base_url": BASE,
        "imagine_image_model": "imagineart-2.0",
        "imagine_video_model": "seedance-2.0-frames",
        "imagine_video_resolution": "720p",
        "imagine_video_generate_audio": False,
        "imagine_poll_timeout_sec": 60,
        "imagine_poll_interval_sec": 0.01,
        "imagine_usd_per_sec": 0.13,
        "imagine_allow_fake_ip_dns": True,
        "usd_cny_rate": 7.2,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _upload_routes():
    return {
        ("POST", f"{BASE}/assets/files/uploads"): [_ok({"id": "asset-1", "upload_url": UPLOAD_URL})],
        ("PUT", UPLOAD_URL): [FakeResponse(status_code=200)],
        ("GET", f"{BASE}/assets/files/asset-1/status"): [
            _ok({"id": "asset-1", "status": "pending"}),
            _ok({"id": "asset-1", "status": "finished"}),
        ],
    }


def _catalog(inputs, model_id="seedance-2.0-frames"):
    return _ok([{"id": model_id, "type": "video", "inputs": inputs}])


_SEEDANCE_INPUTS = [
    {"name": "prompt", "kind": "string", "required": True, "max_length": 2000},
    {"name": "image_url", "kind": "url", "required": True},
    {"name": "duration", "kind": "int", "required": False, "min": 4, "max": 15},
    {"name": "aspect_ratio", "kind": "enum", "required": False, "values": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9", "adaptive"]},
    {"name": "resolution", "kind": "enum", "required": False, "values": ["480P", "720P", "1080P"]},
]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    import layers.L3_visual.providers.imagineart as module

    async def _sleep(_delay):
        return None

    monkeypatch.setattr(module.asyncio, "sleep", _sleep)


def test_settings_preserve_kling_defaults_and_read_imagine_env(monkeypatch):
    for name in ("VISUAL_IMAGE_PROVIDER", "VISUAL_VIDEO_PROVIDER", "IMAGINE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    s = Settings(_env_file=None)
    assert s.visual_image_provider == "kling_image3"
    assert s.visual_video_provider == "kling4_flash"
    assert s.imagine_api_key == ""
    assert s.imagine_base_url == BASE
    assert s.imagine_image_model == "imagineart-2.0"
    assert s.imagine_video_model == "seedance-2.0-frames"
    assert s.imagine_usd_per_sec == 0.13

    monkeypatch.setenv("IMAGINE_API_KEY", "from-env")
    assert Settings(_env_file=None).imagine_api_key == "from-env"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("imagineart", True),
        (" ImagineArt ", True),
        ("imagine_art", True),
        ("imagine-art", True),
        ("kling", False),
        ("wanyou", False),
        ("", False),
        (None, False),
    ],
)
def test_is_imagineart_provider_aliases(raw, expected):
    from layers.L3_visual.providers.imagineart import is_imagineart_provider

    assert is_imagineart_provider(raw) is expected


@pytest.mark.anyio
async def test_missing_api_key_raises(monkeypatch, tmp_path):
    import layers.L3_visual.providers.imagineart as module

    monkeypatch.delenv("IMAGINE_API_KEY", raising=False)
    monkeypatch.setattr(module, "get_settings", lambda: _settings(imagine_api_key=""))

    with pytest.raises(RuntimeError, match="IMAGINE_API_KEY"):
        await module.text_to_image("prompt", str(tmp_path / "out.png"))


@pytest.mark.anyio
async def test_text_to_image_submit_poll_download(monkeypatch, tmp_path):
    import layers.L3_visual.providers.imagineart as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    client = FakeAsyncClient(
        routes={
            ("POST", f"{BASE}/image/generate"): [_ok({"id": "gen-1", "status": "pending"}, status_code=202)],
            ("GET", f"{BASE}/generations/gen-1/status"): [
                FakeResponse(status_code=429, headers={"retry-after": "0"}),
                _ok({"id": "gen-1", "status": "processing"}),
                _ok({"id": "gen-1", "status": "completed", "images": [{"url": CDN_IMAGE}]}),
            ],
            ("GET", CDN_IMAGE): [FakeResponse(content=png_bytes(b"img"))],
        }
    )
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client)

    out = tmp_path / "frame.png"
    result = await module.text_to_image(
        "a cat on a roof",
        str(out),
        negative_prompt="blurry",
        aspect_ratio="9:16",
        positive_suffix="cinematic light",
    )

    assert out.read_bytes() == png_bytes(b"img")
    assert result.model == "imagineart-2.0"
    assert result.cost_usd == 0.045
    submit_url, submit_kw = client.posts[0]
    assert submit_url == f"{BASE}/image/generate"
    assert submit_kw["headers"]["Authorization"] == "Bearer test-imagine-token"
    assert submit_kw["json"] == {
        "model": "imagineart-2.0",
        "input": {"prompt": "a cat on a roof, cinematic light", "aspect_ratio": "9:16"},
    }
    # The signed CDN link is downloaded without the API key.
    cdn_get = [kw for url, kw in client.gets if url == CDN_IMAGE][0]
    assert not (cdn_get.get("headers") or {}).get("Authorization")


@pytest.mark.anyio
async def test_character_ref_uploads_and_uses_edit_model(monkeypatch, tmp_path):
    import layers.L3_visual.providers.imagineart as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    routes = _upload_routes()
    routes[("POST", f"{BASE}/image/generate")] = [_ok({"id": "gen-2", "status": "pending"}, status_code=202)]
    routes[("GET", f"{BASE}/generations/gen-2/status")] = [
        _ok({"id": "gen-2", "status": "completed", "images": [{"url": CDN_IMAGE}]})
    ]
    routes[("GET", CDN_IMAGE)] = [FakeResponse(content=png_bytes(b"edit"))]
    client = FakeAsyncClient(routes=routes)
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client)

    ref = tmp_path / "character.png"
    ref.write_bytes(png_bytes(b"ref"))
    out = tmp_path / "frame.png"
    result = await module.text_to_image("same character, smiling", str(out), character_ref_path=str(ref))

    assert result.model == "imagineart-2.0-edit"
    assert result.cost_usd == 0.075
    # The signed storage PUT carries the bytes and content type, never the key.
    put_url, put_kw = client.puts[0]
    assert put_url == UPLOAD_URL
    assert put_kw["content"] == png_bytes(b"ref")
    assert put_kw["headers"] == {"Content-Type": "image/png"}
    submit = [kw for url, kw in client.posts if url.endswith("/image/generate")][0]
    assert submit["json"]["model"] == "imagineart-2.0-edit"
    assert submit["json"]["input"]["image_urls"] == [ASSET_URL]


@pytest.mark.anyio
async def test_image_spec_errors_raise_before_submit(monkeypatch, tmp_path):
    import layers.L3_visual.providers.imagineart as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    client = FakeAsyncClient(routes={})
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client)

    with pytest.raises(ProviderSpecError, match="aspect_ratio"):
        await module.text_to_image("prompt", str(tmp_path / "a.png"), aspect_ratio="7:5")
    with pytest.raises(ProviderSpecError, match="2000"):
        await module.text_to_image("x" * 2001, str(tmp_path / "a.png"))
    assert client.posts == []


@pytest.mark.anyio
async def test_image_failed_generation_raises(monkeypatch, tmp_path):
    import layers.L3_visual.providers.imagineart as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    client = FakeAsyncClient(
        routes={
            ("POST", f"{BASE}/image/generate"): [_ok({"id": "gen-3", "status": "pending"}, status_code=202)],
            ("GET", f"{BASE}/generations/gen-3/status"): [
                _ok({"id": "gen-3", "status": "failed", "error": "upstream refused"})
            ],
        }
    )
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client)

    with pytest.raises(RuntimeError, match="upstream refused"):
        await module.text_to_image("prompt", str(tmp_path / "a.png"))


@pytest.mark.anyio
async def test_image_to_video_builds_input_from_catalog(monkeypatch, tmp_path):
    import layers.L3_visual.providers.imagineart as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    routes = _upload_routes()
    routes[("GET", f"{BASE}/models?limit=100")] = [_catalog(_SEEDANCE_INPUTS)]
    routes[("POST", f"{BASE}/video/generate")] = [_ok({"id": "vid-1", "status": "pending"}, status_code=202)]
    routes[("GET", f"{BASE}/generations/vid-1/status")] = [
        _ok({"id": "vid-1", "status": "processing"}),
        _ok({"id": "vid-1", "status": "completed", "videos": [{"url": CDN_VIDEO}]}),
    ]
    routes[("GET", CDN_VIDEO)] = [FakeResponse(content=mp4_bytes(b"vid"))]
    client = FakeAsyncClient(routes=routes)
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client)

    frame = tmp_path / "frame.png"
    frame.write_bytes(png_bytes(b"frame"))
    out = tmp_path / "clip.mp4"
    result = await module.image_to_video(str(frame), "slow push in", str(out), duration_sec=5, aspect_ratio="9:16")

    assert out.read_bytes() == mp4_bytes(b"vid")
    assert result.task_id == "vid-1"
    assert result.model == "seedance-2.0-frames"
    assert result.cost_usd is None
    assert result.cost_is_estimate is True
    assert result.actual_spec["resolution"] == "720p"
    submit = [kw for url, kw in client.posts if url.endswith("/video/generate")][0]
    assert submit["json"] == {
        "model": "seedance-2.0-frames",
        "input": {
            "prompt": "slow push in",
            "image_url": ASSET_URL,
            "duration": 5,
            "aspect_ratio": "9:16",
            "resolution": "720P",
        },
    }
    receipt = json.loads((tmp_path / "clip.mp4.imagineart.json").read_text())
    assert receipt["status"] == "completed"
    assert receipt["task_id"] == "vid-1"


def test_build_video_input_maps_partner_input_names():
    from layers.L3_visual.providers.imagineart import _build_video_input

    declared = [
        {"name": "prompt", "kind": "string", "required": True},
        {"name": "first_frame_image", "kind": "url", "required": True},
        {"name": "duration_seconds", "kind": "int", "required": False, "min": 4, "max": 15},
        {"name": "ratio", "kind": "enum", "required": False, "values": ["9:16", "16:9"]},
        {"name": "seed", "kind": "int", "required": False},
    ]
    values = {
        "prompt": "pan left",
        "image_url": ASSET_URL,
        "image_urls": [ASSET_URL],
        "duration": 8,
        "aspect_ratio": "9:16",
        "resolution": "720p",
        "generate_audio": False,
    }
    assert _build_video_input("kling-4.0-frames", declared, values) == {
        "prompt": "pan left",
        "first_frame_image": ASSET_URL,
        "duration_seconds": 8,
        "ratio": "9:16",
    }


def test_build_video_input_sends_the_catalog_enum_spelling():
    from layers.L3_visual.providers.imagineart import _build_video_input

    # Live catalog spellings: Seedance resolution is "720P" (the configured
    # default is "720p") and Kling declares duration as an enum of strings.
    declared = [
        {"name": "prompt", "kind": "string", "required": True},
        {"name": "image_url", "kind": "url", "required": True},
        {"name": "duration", "kind": "enum", "required": False, "values": ["5", "10"]},
        {"name": "resolution", "kind": "enum", "required": False, "values": ["480P", "720P", "1080P"]},
    ]
    values = {"prompt": "pan", "image_url": ASSET_URL, "duration": 5, "resolution": "720p"}
    assert _build_video_input("seedance-2.0-frames", declared, values) == {
        "prompt": "pan",
        "image_url": ASSET_URL,
        "duration": "5",
        "resolution": "720P",
    }
    # Asking for generated audio on a model that cannot do it is a spec
    # error, not a silently silent clip.
    with pytest.raises(ProviderSpecError, match="generate_audio"):
        _build_video_input("seedance-2.0-frames", declared, {**values, "generate_audio": True})


def test_build_video_input_rejects_unsuppliable_and_undeclared_specs():
    from layers.L3_visual.providers.imagineart import _build_video_input

    values = {"prompt": "pan", "image_url": ASSET_URL, "duration": 5, "aspect_ratio": "9:16"}
    with pytest.raises(ProviderSpecError, match="audio_url"):
        _build_video_input(
            "imagineart-frame-1.0",
            [{"name": "audio_url", "kind": "url", "required": True}],
            values,
        )
    with pytest.raises(ProviderSpecError, match="aspect_ratio"):
        _build_video_input(
            "seedance-2.0-frames",
            [{"name": "aspect_ratio", "kind": "enum", "required": False, "values": ["16:9", "1:1"]}],
            values,
        )
    with pytest.raises(ProviderSpecError, match="duration"):
        _build_video_input(
            "seedance-2.0-frames",
            [{"name": "duration", "kind": "int", "required": False, "min": 4, "max": 15}],
            {**values, "duration": 20},
        )


@pytest.mark.anyio
async def test_video_spec_errors_raise_before_submit(monkeypatch, tmp_path):
    import layers.L3_visual.providers.imagineart as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    client = FakeAsyncClient(routes={})
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client)
    frame = tmp_path / "frame.png"
    frame.write_bytes(png_bytes())

    with pytest.raises(ProviderSpecError, match="duration"):
        await module.image_to_video(str(frame), "pan", str(tmp_path / "v.mp4"), duration_sec=3)
    with pytest.raises(ProviderSpecError, match="first frame only"):
        await module.image_to_video(
            str(frame), "pan", str(tmp_path / "v.mp4"), ref_image_paths=[str(frame)]
        )
    assert client.posts == []


@pytest.mark.anyio
async def test_pending_error_and_resume_without_resubmitting(monkeypatch, tmp_path):
    import layers.L3_visual.providers.imagineart as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    routes = _upload_routes()
    routes[("GET", f"{BASE}/models?limit=100")] = [_catalog(_SEEDANCE_INPUTS)]
    routes[("POST", f"{BASE}/video/generate")] = [_ok({"id": "vid-9", "status": "pending"}, status_code=202)]
    routes[("GET", f"{BASE}/generations/vid-9/status")] = [
        # A result link to a private address must be refused by safe_download.
        _ok({"id": "vid-9", "status": "completed", "videos": [{"url": "https://127.0.0.1/video.mp4"}]}),
    ]
    client1 = FakeAsyncClient(routes=routes)
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client1)

    frame = tmp_path / "frame.png"
    frame.write_bytes(png_bytes(b"frame"))
    out = tmp_path / "clip.mp4"
    with pytest.raises(ProviderPendingError, match="vid-9"):
        await module.image_to_video(str(frame), "pan", str(out), duration_sec=5)
    receipt = json.loads((tmp_path / "clip.mp4.imagineart.json").read_text())
    assert receipt["status"] == "submitted"
    assert receipt["task_id"] == "vid-9"

    client2 = FakeAsyncClient(
        routes={
            ("GET", f"{BASE}/generations/vid-9/status"): [
                _ok({"id": "vid-9", "status": "completed", "videos": [{"url": CDN_VIDEO}]})
            ],
            ("GET", CDN_VIDEO): [FakeResponse(content=mp4_bytes(b"resumed"))],
        }
    )
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: client2)
    result = await module.image_to_video(str(frame), "pan", str(out), duration_sec=5)

    assert result.task_id == "vid-9"
    assert out.read_bytes() == mp4_bytes(b"resumed")
    # Resuming must not upload or submit (and pay) again.
    assert client2.posts == []
    assert client2.puts == []


@pytest.mark.anyio
async def test_registry_and_text_to_image_dispatch(monkeypatch, tmp_path):
    from layers.L3_visual import text_to_image as t2i_module
    from layers.L3_visual.providers import registry
    from layers.L3_visual.providers.base import ImageResult, VideoResult
    import layers.L3_visual.providers.imagineart as imagineart_mod

    caps = registry.get_capabilities("imagineart")
    assert caps.name == "imagineart"
    assert caps.strict_spec is True
    assert caps.verified is False
    assert caps.price_verified is False
    assert caps.durations == tuple(range(4, 16))
    assert registry.get_capabilities("imagine_art").name == "imagineart"

    called = {}

    async def _fake_t2i(**kw):
        called["t2i"] = kw
        return ImageResult(url=CDN_IMAGE, local_path=kw["output_path"], model="imagineart-2.0")

    async def _fake_i2v(**kw):
        called["i2v"] = kw
        return VideoResult(url=CDN_VIDEO, local_path=kw["output_path"], duration_sec=5, task_id="vid-1")

    monkeypatch.setattr(imagineart_mod, "text_to_image", _fake_t2i)
    monkeypatch.setattr(
        t2i_module,
        "get_settings",
        lambda: SimpleNamespace(
            visual_image_provider="imagineart",
            imagine_image_model="imagineart-2.0",
            kling_image_model="kling-v1-5",
            clip_consistency_enabled=False,
        ),
    )
    img_res = await t2i_module.generate_image("hello", str(tmp_path / "a.png"))
    assert img_res.model == "imagineart-2.0"
    assert called["t2i"]["model"] == "imagineart-2.0"

    monkeypatch.setattr(imagineart_mod, "image_to_video", _fake_i2v)
    monkeypatch.setattr(
        registry,
        "get_settings",
        lambda: SimpleNamespace(
            visual_video_provider="imagineart",
            video_provider_fallback="",
            imagine_usd_per_sec=0.13,
            usd_cny_rate=7.2,
            imagine_api_key="test-imagine-token",
        ),
    )
    vid_res = await registry.generate_video(
        image_path=str(tmp_path / "a.png"),
        prompt="pan",
        output_path=str(tmp_path / "v.mp4"),
        duration_sec=5,
        provider="imagineart",
    )
    assert vid_res.provider == "imagineart"
    # Estimate filled by the registry: 0.13 USD/s * 7.2 * 5s, never 0.
    assert vid_res.cost_cny == pytest.approx(4.68)
    assert called["i2v"]["duration_sec"] == 5


@pytest.mark.anyio
async def test_poll_429_respects_deadline(monkeypatch):
    import layers.L3_visual.providers.imagineart as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    routes = {
        ("GET", f"{BASE}/generations/gen-1/status"): [
            FakeResponse(status_code=429, headers={"retry-after": "30"})
        ]
    }
    client = FakeAsyncClient(routes=routes)
    with pytest.raises(TimeoutError, match="gen-1"):
        await module._poll(client, "gen-1", timeout_sec=0, poll_interval_sec=0.01)


@pytest.mark.anyio
async def test_fetch_model_inputs_url_encodes_cursor(monkeypatch):
    import layers.L3_visual.providers.imagineart as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    routes = {
        ("GET", f"{BASE}/models?limit=100"): [
            FakeResponse(
                {
                    "status": "success",
                    "data": [],
                    "pagination": {"next_cursor": "a+b/c=?"},
                }
            )
        ],
        ("GET", f"{BASE}/models?limit=100&cursor=a%2Bb%2Fc%3D%3F"): [
            _catalog(_SEEDANCE_INPUTS)
        ],
    }
    client = FakeAsyncClient(routes=routes)
    inputs = await module._fetch_model_inputs(client, "seedance-2.0-frames")
    assert inputs == _SEEDANCE_INPUTS
    assert client.gets[1][0].endswith("cursor=a%2Bb%2Fc%3D%3F")


@pytest.mark.anyio
async def test_upload_image_prefers_asset_url_from_status(monkeypatch, tmp_path):
    import layers.L3_visual.providers.imagineart as module

    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module, "check_url", lambda *args, **kwargs: None)
    frame = tmp_path / "frame.png"
    frame.write_bytes(png_bytes())
    routes = _upload_routes()
    routes[("GET", f"{BASE}/assets/files/asset-1/status")] = [
        _ok(
            {
                "id": "asset-1",
                "status": "finished",
                "url": "https://assets.example.com/frame.png",
            }
        )
    ]
    client = FakeAsyncClient(routes=routes)
    url = await module._upload_image(client, str(frame), poll_interval_sec=0.01)
    assert url == "https://assets.example.com/frame.png"
