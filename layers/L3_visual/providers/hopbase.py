"""Opt-in HopBase GPT Image generation. See https://hop-base.com/en/docs/media/gpt-image."""
from __future__ import annotations

import base64
import binascii
import io
import logging
import math
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from PIL import Image

from config.settings import get_settings
from layers.L3_visual.providers.base import ImageResult, ProviderSpecError
from layers.L3_visual.providers.image_backends import ImageBackend
from layers.L3_visual.providers.safe_download import DEFAULT_MAX_BYTES

log = logging.getLogger(__name__)
MAX_IMAGE_BYTES = DEFAULT_MAX_BYTES["image"]


def _size_for(aspect_ratio: str) -> str:
    """Round to multiples of 16 and keep even a 3:1 frame above 655,360 pixels."""
    try:
        w, h = (int(side) for side in aspect_ratio.split(":"))
    except ValueError as exc:
        raise ProviderSpecError("HopBase expects a W:H aspect ratio") from exc
    if min(w, h) <= 0 or max(w, h) > 3 * min(w, h):
        raise ProviderSpecError("HopBase GPT Image requires an aspect ratio between 1:3 and 3:1")
    long_side = 1280 if max(w, h) <= 2.5 * min(w, h) else 1536
    short_side = round(long_side * min(w, h) / max(w, h) / 16) * 16
    return f"{long_side}x{short_side}" if w >= h else f"{short_side}x{long_side}"


def _decode_png(body: dict, requested_size: str) -> tuple[bytes, int, int]:
    # A long-running generation can fail after the server has already sent HTTP 200.
    if not isinstance(body, dict) or body.get("error"):
        raise RuntimeError("HopBase image generation failed, check the request in the console")
    data = body.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise RuntimeError("HopBase returned no image")
    encoded = data[0].get("b64_json")
    if not isinstance(encoded, str) or not encoded:
        raise RuntimeError("HopBase returned no inline b64_json image")
    if len(encoded) > (MAX_IMAGE_BYTES + 2) // 3 * 4:
        raise RuntimeError("HopBase image exceeds the size limit")
    try:
        content = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise RuntimeError("HopBase returned invalid base64") from exc
    if len(content) > MAX_IMAGE_BYTES:
        raise RuntimeError("HopBase image exceeds the size limit")
    try:
        with Image.open(io.BytesIO(content), formats=("PNG",)) as image:
            width, height = image.size
            if f"{width}x{height}" != requested_size:
                raise RuntimeError(f"HopBase returned {width}x{height}, expected {requested_size}")
            image.verify()
        with Image.open(io.BytesIO(content), formats=("PNG",)) as image:
            image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise RuntimeError("HopBase returned an unreadable PNG") from exc
    return content, width, height


def _charge(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        amount = float(value)
    except (ValueError, OverflowError):
        return None
    return amount if math.isfinite(amount) and amount >= 0 else None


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
    if character_ref_path:
        raise ProviderSpecError("HopBase 后端仅支持文生图，不能使用参考图。未提交、未扣费。")
    cfg = get_settings()
    key = cfg.hopbase_api_key.strip()
    if not key:
        raise RuntimeError("HOPBASE_API_KEY is required for HopBase image generation")
    base_url = cfg.hopbase_base_url.strip().rstrip("/")
    parts = urlsplit(base_url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise RuntimeError("HOPBASE_BASE_URL must be an HTTPS base URL without credentials, query or fragment")
    model_id = (model or cfg.hopbase_image_model).strip()
    if not model_id:
        raise ProviderSpecError("HOPBASE_IMAGE_MODEL must name a GPT Image model")
    if negative_prompt:
        log.info("[HopBase] GPT Image does not support negative_prompt, ignored")
    payload = {
        "model": model_id,
        "prompt": f"{prompt}, {positive_suffix.strip()}" if positive_suffix else prompt,
        "size": _size_for(aspect_ratio),
        "n": 1,
        "output_format": "png",
    }
    async with httpx.AsyncClient(timeout=timeout_sec) as client:
        response = await client.post(
            f"{base_url}/images/generations",
            headers={"Authorization": f"Bearer {key}"},
            json=payload,
        )
        response.raise_for_status()
        body = response.json()
        content, width, height = _decode_png(body, payload["size"])
        usage = body.get("usage")
        if not isinstance(usage, dict):
            usage = {}

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Stage on the same filesystem so a failed write never replaces a good frame.
    with tempfile.TemporaryDirectory(dir=target.parent) as directory:
        part = Path(directory) / "frame.png"
        part.write_bytes(content)
        os.replace(part, target)
    return ImageResult(
        url=output_path, local_path=output_path, width=width, height=height, model=model_id,
        cost_usd=_charge(usage.get("cost_usd")), cost_cny=_charge(usage.get("cost")),
    )


IMAGE_BACKEND = ImageBackend(name="hopbase", module=__name__, model_setting="hopbase_image_model")
