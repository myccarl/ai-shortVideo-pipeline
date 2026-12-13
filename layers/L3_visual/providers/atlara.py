from __future__ import annotations

import base64
import logging
import os

import httpx

from config.settings import get_settings
from layers.L3_visual.providers.base import ImageResult

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.atlara.ai/v1"
DEFAULT_IMAGE_MODEL = "black-forest-labs/flux.2-klein-4b"
# Long side of the frame in pixels; the short side follows the requested aspect ratio.
LONG_SIDE = 1280


def is_atlara_provider(value: str | None) -> bool:
    return str(value or "").strip().lower() == "atlara"


def _api_key() -> str:
    cfg = get_settings()
    key = getattr(cfg, "atlara_api_key", "") or os.getenv("ATLARA_API_KEY")
    if not key:
        raise RuntimeError("ATLARA_API_KEY is required for Atlara image generation")
    return key


def _base_url() -> str:
    cfg = get_settings()
    return (
        getattr(cfg, "atlara_base_url", "")
        or os.getenv("ATLARA_BASE_URL")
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
    model_id = model or getattr(cfg, "atlara_image_model", "") or DEFAULT_IMAGE_MODEL
    full_prompt = f"{prompt}, {positive_suffix.strip()}" if positive_suffix else prompt
    if character_ref_path:
        log.info("[Atlara] character_ref_path is ignored by %s", model_id)
    if negative_prompt:
        log.info("[Atlara] negative_prompt is not part of the OpenAI images API, ignored")
    width, height = _size_for(aspect_ratio)
    payload = {"model": model_id, "prompt": full_prompt, "n": 1, "size": f"{width}x{height}"}

    async with httpx.AsyncClient(timeout=timeout_sec) as client:
        resp = await client.post(
            f"{_base_url()}/images/generations",
            headers={"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"},
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json().get("data") or []
        item = data[0] if data and isinstance(data[0], dict) else {}
        if item.get("b64_json"):
            content = base64.b64decode(item["b64_json"])
        elif item.get("url"):
            # A plain link to a file host: fetched without the API key.
            img = await client.get(item["url"], follow_redirects=True)
            img.raise_for_status()
            content = img.content
        else:
            raise RuntimeError("Atlara image generation returned no image")

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "wb") as f:
        f.write(content)
    return ImageResult(url=output_path, local_path=output_path, model=model_id)
