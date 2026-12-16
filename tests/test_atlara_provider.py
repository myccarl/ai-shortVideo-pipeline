from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest

from layers.L3_visual.providers.base import ImageResult

BASE = "https://atlara.example/v1"


class FakeResponse:
    def __init__(self, data=None, *, content: bytes = b""):
        self._data = data if data is not None else {}
        self.content = content

    def json(self):
        return self._data

    def raise_for_status(self):
        return None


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


def _settings(**overrides):
    values = {
        "atlara_api_key": "atl-key",
        "atlara_base_url": BASE,
        "atlara_image_model": "black-forest-labs/flux.2-klein-4b",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.anyio
async def test_atlara_text_to_image_sends_pixel_size_and_saves_b64(monkeypatch, tmp_path):
    import layers.L3_visual.providers.atlara as module

    fake_client = FakeAsyncClient(routes={
        ("POST", f"{BASE}/images/generations"): [
            FakeResponse({"data": [{"b64_json": base64.b64encode(b"jpeg-bytes").decode()}]})
        ],
    })
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_client)

    out = tmp_path / "frame.png"
    result = await module.text_to_image(
        "cinematic frame",
        str(out),
        negative_prompt="text, watermark",
        aspect_ratio="9:16",
        positive_suffix="photoreal",
    )

    assert result == ImageResult(url=str(out), local_path=str(out), model="black-forest-labs/flux.2-klein-4b")
    assert out.read_bytes() == b"jpeg-bytes"
    url, kwargs = fake_client.posts[0]
    assert url == f"{BASE}/images/generations"
    assert kwargs["json"] == {
        "model": "black-forest-labs/flux.2-klein-4b",
        "prompt": "cinematic frame, photoreal",
        "n": 1,
        "size": "720x1280",
        "response_format": "b64_json",
    }
    assert kwargs["headers"]["Authorization"] == "Bearer atl-key"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "link",
    [
        "https://files.example/image.png",
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8080/internal.png",
        "file:///etc/passwd",
    ],
)
async def test_atlara_text_to_image_rejects_download_urls(monkeypatch, tmp_path, link):
    import layers.L3_visual.providers.atlara as module

    # No GET route is registered: any attempt to follow the link would fail the test.
    fake_client = FakeAsyncClient(routes={
        ("POST", f"{BASE}/images/generations"): [FakeResponse({"data": [{"url": link}]})],
    })
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_client)

    out = tmp_path / "frame.png"
    with pytest.raises(RuntimeError, match="download URL"):
        await module.text_to_image("frame", str(out), aspect_ratio="16:9", model="google/gemini-3.1-flash-image")

    assert fake_client.gets == []
    assert not out.exists()
    assert fake_client.posts[0][1]["json"]["response_format"] == "b64_json"
    assert fake_client.posts[0][1]["json"]["model"] == "google/gemini-3.1-flash-image"
    assert fake_client.posts[0][1]["json"]["size"] == "1280x720"


@pytest.mark.anyio
async def test_atlara_text_to_image_rejects_invalid_base64(monkeypatch, tmp_path):
    import layers.L3_visual.providers.atlara as module

    fake_client = FakeAsyncClient(routes={
        ("POST", f"{BASE}/images/generations"): [FakeResponse({"data": [{"b64_json": "not base64!"}]})],
    })
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_client)

    out = tmp_path / "frame.png"
    with pytest.raises(RuntimeError, match="invalid base64"):
        await module.text_to_image("frame", str(out))
    assert not out.exists()


@pytest.mark.anyio
async def test_atlara_text_to_image_without_image_raises(monkeypatch, tmp_path):
    import layers.L3_visual.providers.atlara as module

    fake_client = FakeAsyncClient(routes={
        ("POST", f"{BASE}/images/generations"): [FakeResponse({"data": []})],
    })
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_client)

    with pytest.raises(RuntimeError, match="no image"):
        await module.text_to_image("frame", str(tmp_path / "frame.png"))


@pytest.mark.parametrize(
    ("ratio", "size"),
    [("9:16", (720, 1280)), ("16:9", (1280, 720)), ("1:1", (1280, 1280)), ("3:4", (960, 1280)), ("bad", (720, 1280))],
)
def test_atlara_size_follows_aspect_ratio(ratio, size):
    import layers.L3_visual.providers.atlara as module

    assert module._size_for(ratio) == size


def test_atlara_requires_api_key(monkeypatch):
    import layers.L3_visual.providers.atlara as module

    monkeypatch.delenv("ATLARA_API_KEY", raising=False)
    monkeypatch.setattr(module, "get_settings", lambda: _settings(atlara_api_key=""))
    with pytest.raises(RuntimeError, match="ATLARA_API_KEY"):
        module._api_key()


@pytest.mark.anyio
async def test_generate_image_routes_to_atlara(monkeypatch, tmp_path):
    import layers.L3_visual.text_to_image as module

    captured = {}

    async def fake_atlara_text_to_image(**kwargs):
        captured.update(kwargs)
        return ImageResult(url=kwargs["output_path"], local_path=kwargs["output_path"], model="atl")

    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(
        visual_image_provider="atlara",
        atlara_image_model="black-forest-labs/flux.2-klein-4b",
        kling_image_model="kling-v1-5",
        clip_consistency_enabled=False,
    ))
    monkeypatch.setattr("layers.L3_visual.providers.atlara.text_to_image", fake_atlara_text_to_image)

    out = tmp_path / "frame.png"
    result = await module.generate_image("prompt", str(out), aspect_ratio="16:9")

    assert result.model == "atl"
    assert captured["prompt"] == "prompt"
    assert captured["aspect_ratio"] == "16:9"
    assert captured["model"] == "black-forest-labs/flux.2-klein-4b"
