"""Opt-in image backend through the LiteLLM SDK: any image model LiteLLM supports, or a LiteLLM proxy.

``LITELLM_IMAGE_MODEL`` takes a LiteLLM model name such as ``openai/gpt-image-1``,
``vertex_ai/gemini-2.5-flash-image`` or ``litellm_proxy/<model>``. Provider keys come from
the provider's usual environment variables; ``LITELLM_API_KEY`` / ``LITELLM_API_BASE`` are
only needed for a proxy or a self-hosted endpoint.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import io
import logging
import os

from config.settings import get_settings
from layers.L3_visual.providers.base import ImageResult
from layers.L3_visual.providers.image_backends import ImageBackend
from layers.L3_visual.providers.safe_download import safe_download

log = logging.getLogger(__name__)

# The sizes LiteLLM itself maps to Gemini / Vertex aspect ratios (and DALL-E 3 accepts as is).
# Other ratios send no size, so the model uses its default.
SIZES = {
    "1:1": "1024x1024",
    "9:16": "1024x1792",
    "16:9": "1792x1024",
    "3:4": "896x1280",
    "4:3": "1280x896",
}
# Gemini image models document best results with up to three input images.
MAX_REFS = 3


def _read(path: str) -> io.BytesIO:
    # Gemini and Vertex image edit accept file objects, not (name, bytes) tuples.
    with open(path, "rb") as f:
        return io.BytesIO(f.read())


async def _call(prompt: str, output_path: str, aspect_ratio: str, model: str, images: list[str],
                timeout_sec: int) -> ImageResult:
    import litellm

    cfg = get_settings()
    model_id = model or cfg.litellm_image_model
    if not model_id:
        raise ValueError("Set LITELLM_IMAGE_MODEL to a LiteLLM model name, e.g. openai/gpt-image-1")
    kwargs = {"model": model_id, "prompt": prompt, "n": 1, "timeout": timeout_sec, "drop_params": True}
    size = cfg.litellm_image_size or SIZES.get(str(aspect_ratio).strip())
    if size:
        kwargs["size"] = size
    if cfg.litellm_api_key:
        kwargs["api_key"] = cfg.litellm_api_key
    if cfg.litellm_api_base:
        kwargs["api_base"] = cfg.litellm_api_base

    if images:
        files = [await asyncio.to_thread(_read, p) for p in images]
        response = await litellm.aimage_edit(image=files, **kwargs)
    else:
        response = await litellm.aimage_generation(**kwargs)

    item = response.data[0] if response.data else None
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    if item is not None and item.b64_json:
        try:
            content = base64.b64decode(item.b64_json, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise RuntimeError(f"{model_id} returned invalid base64 image data") from exc
        with open(output_path, "wb") as f:
            f.write(content)
    elif item is not None and item.url:
        await safe_download(item.url, output_path, kind="image", timeout_sec=timeout_sec)
    else:
        raise RuntimeError(f"{model_id} returned no image")
    return ImageResult(url=output_path, local_path=output_path, model=model_id)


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
    """One frame; with a character photo the model edits from it to keep the face consistent."""
    full_prompt = f"{prompt}, {positive_suffix.strip()}" if positive_suffix else prompt
    if negative_prompt:
        log.info("[LiteLLM] negative_prompt is not part of the OpenAI images API, ignored")
    refs = [character_ref_path] if character_ref_path and os.path.isfile(character_ref_path) else []
    return await _call(full_prompt, output_path, aspect_ratio, model, refs, timeout_sec)


async def compose_image(
    prompt: str, output_path: str, ref_image_paths: list[str], aspect_ratio: str = "9:16",
) -> ImageResult:
    """One picture made from several; the prompt names them @img1, @img2, ... in order."""
    if not 1 <= len(ref_image_paths) <= MAX_REFS:
        raise ValueError(f"LiteLLM compose takes 1 to {MAX_REFS} pictures")
    return await _call(prompt, output_path, aspect_ratio, "", list(ref_image_paths), 300)


# Picked when VISUAL_IMAGE_PROVIDER is this name (see providers/image_backends.py).
IMAGE_BACKEND = ImageBackend(
    name="litellm",
    module=__name__,
    model_setting="litellm_image_model",
    edits=lambda cfg: True,
    max_refs=lambda cfg: MAX_REFS,
)
