from __future__ import annotations

import base64
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from layers.L3_visual.providers.base import ImageResult, ProviderSpecError

BASE = "https://aiapi.example/v1"


def _picture(kind: str = "JPEG") -> bytes:
    out = io.BytesIO()
    Image.effect_noise((90, 160), 60).convert("RGB").save(out, kind)
    return out.getvalue()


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
        "ai_api_key": "ai-key",
        "aiapi_network_base_url": BASE,
        "aiapi_network_image_model": "z-image-turbo",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.anyio
async def test_aiapi_network_text_to_image_sends_pixel_size_and_saves_b64(monkeypatch, tmp_path):
    import layers.L3_visual.providers.aiapi_network as module

    picture = _picture()
    fake_client = FakeAsyncClient(routes={
        ("POST", f"{BASE}/images/generations"): [
            FakeResponse({"data": [{"b64_json": base64.b64encode(picture).decode()}]})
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

    assert result == ImageResult(url=str(out), local_path=str(out), model="z-image-turbo")
    assert out.read_bytes() == picture
    assert [p.name for p in tmp_path.iterdir()] == ["frame.png"]
    url, kwargs = fake_client.posts[0]
    assert url == f"{BASE}/images/generations"
    assert kwargs["json"] == {
        "model": "z-image-turbo",
        "prompt": "cinematic frame, photoreal",
        "n": 1,
        "size": "720x1280",
        "response_format": "b64_json",
    }
    assert kwargs["headers"]["Authorization"] == "Bearer ai-key"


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
async def test_aiapi_network_text_to_image_rejects_download_urls(monkeypatch, tmp_path, link):
    import layers.L3_visual.providers.aiapi_network as module

    # No GET route is registered: any attempt to follow the link would fail the test.
    fake_client = FakeAsyncClient(routes={
        ("POST", f"{BASE}/images/generations"): [FakeResponse({"data": [{"url": link}]})],
    })
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_client)

    out = tmp_path / "frame.png"
    with pytest.raises(RuntimeError, match="download URL"):
        await module.text_to_image("frame", str(out), aspect_ratio="16:9", model="nano-banana-2-1")

    assert fake_client.gets == []
    assert not out.exists()
    assert fake_client.posts[0][1]["json"]["response_format"] == "b64_json"
    assert fake_client.posts[0][1]["json"]["model"] == "nano-banana-2-1"
    assert fake_client.posts[0][1]["json"]["size"] == "1280x720"


@pytest.mark.anyio
async def test_aiapi_network_text_to_image_rejects_invalid_base64(monkeypatch, tmp_path):
    import layers.L3_visual.providers.aiapi_network as module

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
@pytest.mark.parametrize("kind", ["PNG", "JPEG", "WEBP"])
async def test_aiapi_network_accepts_readable_images(monkeypatch, tmp_path, kind):
    import layers.L3_visual.providers.aiapi_network as module

    picture = _picture(kind)
    monkeypatch.setattr(module, "MAX_IMAGE_BYTES", len(picture))  # exactly at the limit
    fake_client = FakeAsyncClient(routes={
        ("POST", f"{BASE}/images/generations"): [
            FakeResponse({"data": [{"b64_json": base64.b64encode(picture).decode()}]})
        ],
    })
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_client)

    out = tmp_path / "frame.png"
    await module.text_to_image("frame", str(out))
    assert out.read_bytes() == picture


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        b"service temporarily unavailable",
        b"\x89PNG\r\n\x1a\n",
        _picture("PNG")[:-2000],
        _picture("JPEG")[:-2000],
        _picture("WEBP")[:-2000],
    ],
    ids=["text", "header-only", "cut-png", "cut-jpeg", "cut-webp"],
)
async def test_aiapi_network_rejects_unreadable_images(monkeypatch, tmp_path, body):
    import layers.L3_visual.providers.aiapi_network as module

    fake_client = FakeAsyncClient(routes={
        ("POST", f"{BASE}/images/generations"): [
            FakeResponse({"data": [{"b64_json": base64.b64encode(body).decode()}]})
        ],
    })
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_client)

    with pytest.raises(RuntimeError, match="not a readable image"):
        await module.text_to_image("frame", str(tmp_path / "frame.png"))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.anyio
async def test_aiapi_network_bounds_the_decoded_image(monkeypatch, tmp_path):
    import layers.L3_visual.providers.aiapi_network as module

    picture = _picture()
    fake_client = FakeAsyncClient(routes={
        ("POST", f"{BASE}/images/generations"): [
            FakeResponse({"data": [{"b64_json": base64.b64encode(picture).decode()}]})
        ],
    })
    monkeypatch.setattr(module, "MAX_IMAGE_BYTES", len(picture) - 3)
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_client)

    with pytest.raises(RuntimeError, match="more than"):
        await module.text_to_image("frame", str(tmp_path / "frame.png"))
    assert list(tmp_path.iterdir()) == []


def test_aiapi_network_checks_size_after_base64_rounding(monkeypatch):
    import layers.L3_visual.providers.aiapi_network as module

    # Two and three bytes both encode to four characters, just like 32 MiB and 32 MiB + 1.
    monkeypatch.setattr(module, "MAX_IMAGE_BYTES", 2)
    with pytest.raises(RuntimeError, match="more than 2 bytes"):
        module._inline_image({"b64_json": base64.b64encode(b"abc").decode()})


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["write", "replace"])
async def test_aiapi_network_failed_save_cleans_only_its_own_file(monkeypatch, tmp_path, failure):
    import layers.L3_visual.providers.aiapi_network as module

    out = tmp_path / "frame.png"
    out.write_bytes(b"previous frame")
    other = tmp_path / "frame.png.part"
    other.write_bytes(b"another request")
    fake_client = FakeAsyncClient(routes={
        ("POST", f"{BASE}/images/generations"): [
            FakeResponse({"data": [{"b64_json": base64.b64encode(_picture("PNG")).decode()}]})
        ],
    })
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_client)

    create_part = module.tempfile.NamedTemporaryFile

    def partial_file(**kwargs):
        part = create_part(**kwargs)
        write = part.write

        def fail_write(content):
            write(content[:8])
            raise OSError("disk full")

        part.write = fail_write
        return part

    def locked(source, target):
        raise PermissionError("destination busy")

    with monkeypatch.context() as patch:
        if failure == "write":
            patch.setattr(module.tempfile, "NamedTemporaryFile", partial_file)
        else:
            patch.setattr(module.os, "replace", locked)
        with pytest.raises(OSError, match="disk full" if failure == "write" else "destination busy"):
            await module.text_to_image("frame", str(out))
    assert out.read_bytes() == b"previous frame"
    assert other.read_bytes() == b"another request"
    assert set(tmp_path.iterdir()) == {out, other}


@pytest.mark.anyio
async def test_aiapi_network_refuses_a_reference_before_any_request(monkeypatch, tmp_path):
    import layers.L3_visual.providers.aiapi_network as module

    fake_client = FakeAsyncClient(routes={})
    monkeypatch.setattr(module, "get_settings", lambda: _settings())
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: fake_client)

    ref = tmp_path / "lead.png"
    ref.write_bytes(_picture("PNG"))
    out = tmp_path / "frame.png"
    with pytest.raises(ProviderSpecError, match="参考图"):
        await module.text_to_image("frame", str(out), character_ref_path=str(ref))
    assert fake_client.posts == []
    assert not out.exists()


@pytest.mark.parametrize("name", ["aiapi_network", "aiapi-network"])
def test_frame_review_follows_the_model_for_both_names(monkeypatch, name):
    from services.generation import frame_review

    seen = []
    for model in ("z-image-turbo", "qwen-image-3"):
        cfg = _settings(visual_image_provider=name, aiapi_network_image_model=model)
        monkeypatch.setattr(frame_review, "get_settings", lambda cfg=cfg: cfg)
        seen.append(frame_review.image_model())
    assert seen == ["aiapi_network/z-image-turbo", "aiapi_network/qwen-image-3"]


@pytest.mark.anyio
async def test_aiapi_network_text_to_image_without_image_raises(monkeypatch, tmp_path):
    import layers.L3_visual.providers.aiapi_network as module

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
def test_aiapi_network_size_follows_aspect_ratio(ratio, size):
    import layers.L3_visual.providers.aiapi_network as module

    assert module._size_for(ratio) == size


def test_aiapi_network_requires_api_key(monkeypatch):
    import layers.L3_visual.providers.aiapi_network as module

    monkeypatch.delenv("AI_API_KEY", raising=False)
    monkeypatch.setattr(module, "get_settings", lambda: _settings(ai_api_key=""))
    with pytest.raises(RuntimeError, match="AI_API_KEY"):
        module._api_key()


@pytest.mark.anyio
async def test_generate_image_routes_to_aiapi_network(monkeypatch, tmp_path):
    import layers.L3_visual.text_to_image as module

    captured = {}

    async def fake_aiapi_network_text_to_image(**kwargs):
        captured.update(kwargs)
        return ImageResult(url=kwargs["output_path"], local_path=kwargs["output_path"], model="ai")

    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(
        visual_image_provider="aiapi_network",
        aiapi_network_image_model="z-image-turbo",
        kling_image_model="kling-v1-5",
        clip_consistency_enabled=False,
    ))
    monkeypatch.setattr("layers.L3_visual.providers.aiapi_network.text_to_image", fake_aiapi_network_text_to_image)

    out = tmp_path / "frame.png"
    result = await module.generate_image("prompt", str(out), aspect_ratio="16:9")

    assert result.model == "ai"
    assert captured["prompt"] == "prompt"
    assert captured["aspect_ratio"] == "16:9"
    assert captured["model"] == "z-image-turbo"
