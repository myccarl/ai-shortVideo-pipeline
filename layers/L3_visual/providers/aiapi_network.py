"""AI API (aiapi.network) text-to-image backend, OpenAI-compatible images API."""
from __future__ import annotations

import base64
import binascii
import io
import logging
import os
import tempfile

import httpx
from PIL import Image

from config.settings import get_settings
from layers.L3_visual.providers.base import ImageResult, ProviderSpecError
from layers.L3_visual.providers.image_backends import ImageBackend
from layers.L3_visual.providers.safe_download import DEFAULT_MAX_BYTES

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.aiapi.network/v1"
DEFAULT_IMAGE_MODEL = "z-image-turbo"
# Long side of the frame in pixels; the short side follows the requested aspect ratio.
LONG_SIDE = 1280
MAX_IMAGE_BYTES = DEFAULT_MAX_BYTES["image"]


def _api_key() -> str:
    cfg = get_settings()
    key = getattr(cfg, "ai_api_key", "") or os.getenv("AI_API_KEY")
    if not key:
        raise RuntimeError("AI_API_KEY is required for AI API image generation")
    return key


def _base_url() -> str:
    cfg = get_settings()
    return (
        getattr(cfg, "aiapi_network_base_url", "")
        or os.getenv("AIAPI_NETWORK_BASE_URL")
        or DEFAULT_BASE_URL
    ).rstrip("/")


def _size_for(aspect_ratio: str) -> tuple[int, int]:
    """Pixel size for an "W:H" ratio, long side LONG_SIDE, both sides multiples of 16."""
    try:
        w, h = (float(x) for x in str(aspect_ratio).split(":"))
        ratio = w / h
    except (TypeError, ValueError, ZeroDivisionError):
        ratio = 9 / 16
    if ratio >= 1:
        return LONG_SIDE, max(16, round(LONG_SIDE / ratio / 16) * 16)
    return max(16, round(LONG_SIDE * ratio / 16) * 16), LONG_SIDE


def _check_image(content: bytes) -> bytes:
    """Return the bytes only if they are a complete, readable PNG, JPEG or WebP picture."""
    try:
        with Image.open(io.BytesIO(content), formats=("PNG", "JPEG", "WEBP")) as image:
            image.verify()
        # verify() checks the structure only; load() decodes every pixel and finds cut-off data.
        with Image.open(io.BytesIO(content), formats=("PNG", "JPEG", "WEBP")) as image:
            image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise RuntimeError("AI API image generation returned data that is not a readable image") from exc
    return content


def _inline_image(item: dict) -> bytes:
    """Decode the inline image of one result item; download URLs are rejected, not fetched."""
    b64 = item.get("b64_json")
    if isinstance(b64, str) and b64:
        if len(b64) > (MAX_IMAGE_BYTES + 2) // 3 * 4:
            raise RuntimeError(f"AI API image generation returned more than {MAX_IMAGE_BYTES} bytes")
        try:
            content = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise RuntimeError("AI API image generation returned invalid base64 image data") from exc
        # The encoded length is rounded up to a full four-character group.
        if len(content) > MAX_IMAGE_BYTES:
            raise RuntimeError(f"AI API image generation returned more than {MAX_IMAGE_BYTES} bytes")
        return _check_image(content)
    if item.get("url"):
        raise RuntimeError(
            "AI API image generation returned a download URL instead of inline b64_json data; "
            "image URLs are not fetched"
        )
    raise RuntimeError("AI API image generation returned no image")


async def text_to_image(
    prompt: str,
    output_path: str,
    *,
    negative_prompt: str = "",
    aspect_ratio: str = "9:16",
    model: str = "",
    character_ref_path: str | None = None,
    positive_suffix: str = "",
    timeout_sec: int = 300,
) -> ImageResult:
    cfg = get_settings()
    model_id = model or getattr(cfg, "aiapi_network_image_model", "") or DEFAULT_IMAGE_MODEL
    full_prompt = f"{prompt}, {positive_suffix.strip()}" if positive_suffix else prompt
    if character_ref_path:
        # A text-only picture would be charged and would not show the referenced person or product.
        raise ProviderSpecError(
            "AI API (aiapi.network) 后端只支持文生图，不能使用参考图；未提交、未扣费。"
            "请将 VISUAL_IMAGE_PROVIDER 换成支持参考图的后端"
        )
    if negative_prompt:
        log.info("[AI API] negative_prompt is not part of the images API, ignored")
    width, height = _size_for(aspect_ratio)
    # Ask for inline image data only. Download links are never followed, so a response
    # cannot point this process at an arbitrary host.
    payload = {
        "model": model_id,
        "prompt": full_prompt,
        "n": 1,
        "size": f"{width}x{height}",
        "response_format": "b64_json",
    }

    async with httpx.AsyncClient(timeout=timeout_sec) as client:
        resp = await client.post(
            f"{_base_url()}/images/generations",
            headers={"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"},
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json().get("data") or []
    content = _inline_image(data[0] if data and isinstance(data[0], dict) else {})

    directory = os.path.dirname(output_path) or "."
    os.makedirs(directory, exist_ok=True)
    # Keep the rename atomic and never reuse another request's staging file.
    part = tempfile.NamedTemporaryFile(dir=directory, suffix=".part", delete=False)
    try:
        with part:
            part.write(content)
        os.replace(part.name, output_path)
    except OSError:
        try:
            os.unlink(part.name)
        except OSError as exc:
            log.warning("[AI API] could not remove temporary image %s: %s", part.name, exc)
        raise
    return ImageResult(url=output_path, local_path=output_path, model=model_id)


# Picked when VISUAL_IMAGE_PROVIDER is this name or an alias (see providers/image_backends.py).
IMAGE_BACKEND = ImageBackend(
    name="aiapi_network",
    module=__name__,
    model_setting="aiapi_network_image_model",
    aliases=("aiapi-network",),
)
