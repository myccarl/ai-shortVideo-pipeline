"""The opt-in LiteLLM image backend, run through the real LiteLLM SDK against a local images API."""
from __future__ import annotations

import asyncio
import base64
import json
import threading
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import litellm
import pytest

from layers.L3_visual.providers import image_backends
from layers.L3_visual.providers import litellm as provider

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16


class ImagesAPI(BaseHTTPRequestHandler):
    """Records each request and answers with the next queued (status, body)."""

    requests: list = []
    replies: list = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).requests.append((self.path, self.headers, body))
        status, reply = type(self).replies.pop(0)
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def _image(**item):
    return 200, {"created": 0, "data": [item]}


def _multipart(headers, body):
    message = BytesParser(policy=HTTP).parsebytes(
        f"Content-Type: {headers['Content-Type']}\r\n\r\n".encode() + body
    )
    return [
        (part.get_param("name", header="content-disposition"), part.get_payload(decode=True))
        for part in message.iter_parts()
    ]


@pytest.fixture(scope="module")
def api_base():
    server = ThreadingHTTPServer(("127.0.0.1", 0), ImagesAPI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()
    server.server_close()


@pytest.fixture
def cfg(monkeypatch, api_base):
    ImagesAPI.requests.clear()
    ImagesAPI.replies.clear()
    settings = SimpleNamespace(
        litellm_image_model="openai/gpt-image-1",
        litellm_image_size="",
        litellm_api_key="sk-test",
        litellm_api_base=api_base,
    )
    monkeypatch.setattr(provider, "get_settings", lambda: settings)
    return settings


def test_text_to_image_generates_a_portrait_frame(cfg, tmp_path):
    ImagesAPI.replies.append(_image(b64_json=base64.b64encode(PNG).decode()))
    out = tmp_path / "clips" / "1.png"

    result = asyncio.run(provider.text_to_image(
        "a cat on a roof", str(out), negative_prompt="blurry", positive_suffix=" sharp ",
    ))

    assert out.read_bytes() == PNG
    assert (result.local_path, result.model) == (str(out), "openai/gpt-image-1")
    [(path, headers, body)] = ImagesAPI.requests
    sent = json.loads(body)
    assert path == "/v1/images/generations"
    assert headers["Authorization"] == "Bearer sk-test"
    assert (sent["model"], sent["prompt"], sent["size"], sent["n"]) == (
        "gpt-image-1", "a cat on a roof, sharp", "1024x1792", 1,
    )
    assert "negative_prompt" not in sent


def test_character_photo_is_edited_not_ignored(cfg, tmp_path):
    ref = tmp_path / "face.png"
    ref.write_bytes(PNG)
    ImagesAPI.replies.append(_image(b64_json=base64.b64encode(PNG).decode()))

    asyncio.run(provider.text_to_image("the same woman at a desk", str(tmp_path / "f.png"),
                                       aspect_ratio="16:9", character_ref_path=str(ref)))

    [(path, headers, body)] = ImagesAPI.requests
    parts = dict((name, value) for name, value in _multipart(headers, body) if name != "image[]")
    assert path == "/v1/images/edits"
    assert [v for n, v in _multipart(headers, body) if n == "image[]"] == [PNG]
    assert (parts["prompt"], parts["size"]) == (b"the same woman at a desk", b"1792x1024")


def test_missing_character_photo_falls_back_to_generation(cfg, tmp_path):
    ImagesAPI.replies.append(_image(b64_json=base64.b64encode(PNG).decode()))
    asyncio.run(provider.text_to_image("x", str(tmp_path / "f.png"),
                                       character_ref_path=str(tmp_path / "gone.png")))
    assert ImagesAPI.requests[0][0] == "/v1/images/generations"


def test_compose_sends_every_picture_in_order(cfg, tmp_path):
    a, b = tmp_path / "a.png", tmp_path / "b.jpg"
    a.write_bytes(PNG)
    b.write_bytes(JPEG)
    ImagesAPI.replies.append(_image(b64_json=base64.b64encode(PNG).decode()))

    result = asyncio.run(provider.compose_image("@img1 holds @img2", str(tmp_path / "c.png"),
                                                [str(a), str(b)], aspect_ratio="1:1"))

    [(path, headers, body)] = ImagesAPI.requests
    assert path == "/v1/images/edits"
    assert [v for n, v in _multipart(headers, body) if n == "image[]"] == [PNG, JPEG]
    assert dict(_multipart(headers, body))["size"] == b"1024x1024"
    assert result.model == "openai/gpt-image-1"


def test_compose_refuses_more_pictures_than_offered(cfg, tmp_path):
    with pytest.raises(ValueError):
        asyncio.run(provider.compose_image("x", str(tmp_path / "c.png"), ["p"] * (provider.MAX_REFS + 1)))
    assert ImagesAPI.requests == []


def test_size_setting_overrides_and_unknown_ratio_sends_none(cfg, tmp_path):
    ImagesAPI.replies.extend([_image(b64_json=base64.b64encode(PNG).decode())] * 2)
    cfg.litellm_image_size = "1024x1536"
    asyncio.run(provider.text_to_image("x", str(tmp_path / "a.png")))
    cfg.litellm_image_size = ""
    asyncio.run(provider.text_to_image("x", str(tmp_path / "b.png"), aspect_ratio="2:3"))

    first, second = (json.loads(body) for _, _, body in ImagesAPI.requests)
    assert first["size"] == "1024x1536"
    assert "size" not in second


def test_url_results_go_through_safe_download(cfg, tmp_path, monkeypatch):
    seen = []

    async def download(url, path, **kwargs):
        seen.append((url, path, kwargs["kind"]))

    monkeypatch.setattr(provider, "safe_download", download)
    ImagesAPI.replies.append(_image(url="https://cdn.example.org/frame.png"))
    out = str(tmp_path / "u.png")

    asyncio.run(provider.text_to_image("x", out))

    assert seen == [("https://cdn.example.org/frame.png", out, "image")]


@pytest.mark.parametrize("item", [{}, {"b64_json": "not base64!"}])
def test_empty_or_broken_image_raises(cfg, tmp_path, item):
    ImagesAPI.replies.append(_image(**item))
    with pytest.raises(RuntimeError):
        asyncio.run(provider.text_to_image("x", str(tmp_path / "e.png")))
    assert not (tmp_path / "e.png").exists()


def test_bad_key_fails_on_the_first_request(cfg, tmp_path):
    ImagesAPI.replies.append((401, {"error": {"message": "bad key", "type": "authentication_error"}}))
    with pytest.raises(litellm.AuthenticationError):
        asyncio.run(provider.text_to_image("x", str(tmp_path / "e.png")))
    assert len(ImagesAPI.requests) == 1


def test_model_is_required(cfg, tmp_path):
    cfg.litellm_image_model = ""
    with pytest.raises(ValueError):
        asyncio.run(provider.text_to_image("x", str(tmp_path / "e.png")))
    assert ImagesAPI.requests == []


def test_registered_as_an_editing_compose_backend():
    backend = image_backends.get_image_backend("LiteLLM")
    cfg = SimpleNamespace(litellm_image_model="vertex_ai/gemini-2.5-flash-image", image_cost_cny=0.2)
    assert backend.name == "litellm"
    assert backend.edits(cfg) and backend.max_refs(cfg) == provider.MAX_REFS
    assert backend.default_model(cfg) == "vertex_ai/gemini-2.5-flash-image"
