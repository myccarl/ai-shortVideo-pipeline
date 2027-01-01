"""Offline coverage for HopBase's synchronous GPT Image endpoint."""
from __future__ import annotations

import base64
import io
import json
import logging
from unittest.mock import Mock

import httpx
import pytest
from PIL import Image

from config.settings import Settings
from layers.L3_visual import text_to_image
from layers.L3_visual.providers import hopbase
from layers.L3_visual.providers.base import ImageResult, ProviderSpecError
from layers.L3_visual.providers.image_backends import get_image_backend
from services.generation import cost, frame_review


def _png(size=(720, 1280)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def cfg(monkeypatch):
    settings = Settings(
        _env_file=None, clip_consistency_enabled=False,
        visual_image_provider="hopbase", hopbase_api_key="test-key",
        hopbase_base_url="https://api.hop-base.com/v1", hopbase_image_model="gpt-image-2",
    )
    for module in (hopbase, text_to_image, frame_review, cost):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    return settings


@pytest.fixture
def endpoint(monkeypatch):
    client = httpx.AsyncClient
    reply = httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(_png()).decode()}]})
    handler = Mock(return_value=reply)
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw))
    return handler


def test_opt_in_only(cfg):
    assert Settings.model_fields["visual_image_provider"].default == "kling_image3"
    assert get_image_backend("kling_image3").name == "kling_image3"
    backend = get_image_backend("hopbase")
    assert not backend.edits(cfg)
    assert backend.max_refs(cfg) == 0
    assert frame_review.image_model() == "hopbase/gpt-image-2"
    cfg.hopbase_image_model = "gpt-image-2.5-flare"
    assert frame_review.image_model() == "hopbase/gpt-image-2.5-flare"


def test_frame_estimate_uses_configured_cost(cfg):
    cfg.first_frame_candidates = 2
    cfg.image_cost_cny = 0.37
    assert cost.estimate_clip_cost("kling", 5).first_frames == 0.74


@pytest.mark.asyncio
async def test_generate_image(cfg, endpoint, tmp_path, caplog):
    out = tmp_path / "frames" / "shot.png"
    with caplog.at_level(logging.INFO):
        result = await text_to_image.generate_image(
            "harbour", str(out), positive_suffix="  sunset ", negative_prompt="fog",
        )
    assert result == ImageResult(url=str(out), local_path=str(out), width=720, height=1280, model="gpt-image-2")
    assert out.read_bytes() == _png()
    assert list(out.parent.iterdir()) == [out]
    assert "negative_prompt" in caplog.text
    endpoint.assert_called_once()
    request = endpoint.call_args.args[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.hop-base.com/v1/images/generations"
    assert request.headers["Authorization"] == "Bearer test-key"
    assert request.headers["Content-Type"] == "application/json"
    assert request.extensions["timeout"]["read"] >= 300
    assert json.loads(request.content) == {
        "model": "gpt-image-2", "prompt": "harbour, sunset", "size": "720x1280",
        "n": 1, "output_format": "png",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("usage", "cny", "usd"), [
    ({"cost": 0.3264, "cost_usd": 0.048}, 0.3264, 0.048),
    ({"cost": 0, "cost_usd": 0}, 0, 0),
    ({"cost_usd": "0.048"}, None, 0.048),
    ({"cost": "NaN", "cost_usd": False}, None, None),
    (None, None, None),
])
async def test_reported_cost(cfg, endpoint, tmp_path, usage, cny, usd):
    body = endpoint.return_value.json()
    if usage is not None:
        body["usage"] = usage
    endpoint.return_value = httpx.Response(200, json=body)
    result = await text_to_image.generate_image("sea", str(tmp_path / "shot.png"))
    assert result.cost_cny == cny
    assert result.cost_usd == usd


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["", "gpt-image-2"])
async def test_overrides(cfg, endpoint, tmp_path, model):
    endpoint.return_value = httpx.Response(200, json={
        "data": [{"b64_json": base64.b64encode(_png((1280, 720))).decode()}],
    })
    cfg.hopbase_base_url = "https://images.example/v1/"
    cfg.hopbase_image_model = "gpt-image-2.5-flare"
    result = await text_to_image.generate_image("sea", str(tmp_path / "shot.png"), model=model, aspect_ratio="16:9")
    endpoint.assert_called_once()
    request = endpoint.call_args.args[0]
    assert str(request.url) == "https://images.example/v1/images/generations"
    assert json.loads(request.content)["model"] == result.model == (model or cfg.hopbase_image_model)
    assert json.loads(request.content)["size"] == "1280x720"
    assert (result.width, result.height) == (1280, 720)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 404, 429, 500, 503, "timeout"])
async def test_no_paid_retry(cfg, endpoint, tmp_path, status):
    if status == "timeout":
        endpoint.side_effect = httpx.ReadTimeout("timeout")
    else:
        endpoint.return_value = httpx.Response(status)
    with pytest.raises(httpx.ReadTimeout if status == "timeout" else httpx.HTTPStatusError) as exc:
        await text_to_image.generate_image("sea", str(tmp_path / "shot.png"))
    if status != "timeout":
        assert exc.value.response.status_code == status
    endpoint.assert_called_once()
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"error": {"message": "failed"}, "data": [{"b64_json": base64.b64encode(_png()).decode()}]},
    {"data": [{"b64_json": base64.b64encode(_png((9, 16))).decode()}]},
    {"data": [{"b64_json": base64.b64encode(_png((480, 480))).decode()}]},
    {"data": []}, {"data": "broken"}, {"data": [{"url": "https://files.example/image.png"}]},
    {"data": [{"b64_json": "!"}]}, {"data": [{"b64_json": base64.b64encode(_png()[:40]).decode()}]},
])
async def test_bad_response_preserves_previous_frame(cfg, endpoint, tmp_path, body):
    endpoint.return_value = httpx.Response(200, content="  \n" + json.dumps(body))
    out = tmp_path / "shot.png"
    out.write_bytes(b"previous")
    with pytest.raises(RuntimeError, match="HopBase"):
        await hopbase.text_to_image("sea", str(out))
    endpoint.assert_called_once()
    assert out.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [out]


@pytest.mark.asyncio
async def test_reject_before_submission(cfg, endpoint, tmp_path):
    out = str(tmp_path / "shot.png")
    with pytest.raises(ProviderSpecError, match="参考图"):
        await text_to_image.generate_image("sea", out, character_ref_path="product.png")
    with pytest.raises(ProviderSpecError, match="aspect ratio"):
        await hopbase.text_to_image("sea", out, aspect_ratio="4:1")
    cfg.hopbase_image_model = ""
    with pytest.raises(ProviderSpecError, match="HOPBASE_IMAGE_MODEL"):
        await hopbase.text_to_image("sea", out)
    cfg.hopbase_base_url = "http://images.example/v1"
    with pytest.raises(RuntimeError, match="HOPBASE_BASE_URL"):
        await hopbase.text_to_image("sea", out)
    cfg.hopbase_api_key = " "
    with pytest.raises(RuntimeError, match="HOPBASE_API_KEY"):
        await hopbase.text_to_image("sea", out)
    endpoint.assert_not_called()


@pytest.mark.parametrize(("ratio", "size"), [
    ("3:1", "1536x512"), ("1:3", "512x1536"), ("1:1", "1280x1280"), ("4:3", "1280x960"),
])
def test_valid_sizes(ratio, size):
    assert hopbase._size_for(ratio) == size


def test_size_limit_includes_base64_rounding(monkeypatch):
    monkeypatch.setattr(hopbase, "MAX_IMAGE_BYTES", 2)
    for content in (b"abc", b"abcd"):
        with pytest.raises(RuntimeError, match="size limit"):
            hopbase._decode_png({"data": [{"b64_json": base64.b64encode(content).decode()}]}, "720x1280")


@pytest.mark.asyncio
async def test_failed_replace_cleans_up(cfg, endpoint, tmp_path, monkeypatch):
    def busy(*args):
        raise PermissionError("busy")

    monkeypatch.setattr(hopbase.os, "replace", busy)
    out = tmp_path / "shot.png"
    out.write_bytes(b"previous")
    with pytest.raises(PermissionError):
        await hopbase.text_to_image("sea", str(out))
    assert out.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [out]
