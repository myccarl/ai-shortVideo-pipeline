from __future__ import annotations

import asyncio
import base64
import logging
import mimetypes
import os
import tempfile
import uuid
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from config.settings import get_settings
from layers.L3_visual.providers.base import (
    ImageProvider,
    ImageResult,
    VideoProvider,
    VideoResult,
)

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_IMAGE_MODEL = "black-forest-labs/flux.2-klein-4b"
DEFAULT_VIDEO_MODEL = "x-ai/grok-imagine-video-1.5-lite"
DEFAULT_VIDEO_RESOLUTION = "480p"
DEFAULT_HTTP_REFERER = "https://github.com/myccarl/ai-shortVideo-pipeline"
DEFAULT_APP_TITLE = "myAiVideos"

_DEFAULT_PORTS = {"http": 80, "https": 443}
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_TERMINAL_FAILURE_STATUSES = {"failed", "error", "canceled", "cancelled", "expired"}


def is_openrouter_provider(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"openrouter", "openrouter_ai", "openrouter-ai"}


def _api_key() -> str:
    cfg = get_settings()
    key = getattr(cfg, "openrouter_api_key", "") or os.getenv("OPENROUTER_API_KEY") or ""
    key = str(key).strip()
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY is required for OpenRouter media generation")
    return key


def _base_url() -> str:
    cfg = get_settings()
    return (
        getattr(cfg, "openrouter_base_url", "")
        or os.getenv("OPENROUTER_BASE_URL")
        or DEFAULT_BASE_URL
    ).rstrip("/")


def _http_referer() -> str:
    cfg = get_settings()
    return (
        getattr(cfg, "openrouter_http_referer", "")
        or os.getenv("OPENROUTER_HTTP_REFERER")
        or DEFAULT_HTTP_REFERER
    ).strip()


def _app_title() -> str:
    cfg = get_settings()
    return (
        getattr(cfg, "openrouter_app_title", "")
        or os.getenv("OPENROUTER_APP_TITLE")
        or DEFAULT_APP_TITLE
    ).strip()


def _attribution_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    referer = _http_referer()
    title = _app_title()
    if referer:
        headers["HTTP-Referer"] = referer
    if title:
        headers["X-Title"] = title
    return headers


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {_api_key()}",
        "Content-Type": "application/json",
        **_attribution_headers(),
    }


def _auth_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {_api_key()}",
        **_attribution_headers(),
    }


def _origin_and_path(url: str) -> tuple[tuple[str, str, int | None], str] | None:
    try:
        parts = urlsplit(url)
        port = parts.port or _DEFAULT_PORTS.get(parts.scheme.lower())
    except ValueError:
        return None
    if not parts.scheme or not parts.hostname or parts.username or parts.password:
        return None
    return (parts.scheme.lower(), parts.hostname.lower(), port), parts.path or "/"


def _is_api_url(url: str) -> bool:
    """True only for links on the configured OpenRouter API origin and base path."""
    base = _origin_and_path(_base_url())
    target = _origin_and_path(url)
    if base is None or target is None or base[0] != target[0]:
        return False
    base_path = base[1].rstrip("/")
    return not base_path or target[1] == base_path or target[1].startswith(base_path + "/")


def _encode_file_data_url(path: str) -> str:
    with open(path, "rb") as f:
        content = f.read()
    mime_type = mimetypes.guess_type(path)[0] or "image/png"
    b64 = base64.b64encode(content).decode()
    return f"data:{mime_type};base64,{b64}"


async def _download(client: httpx.AsyncClient, url: str, output_path: str) -> None:
    target = url
    for _ in range(6):
        headers = _auth_headers() if _is_api_url(target) else None
        resp = await client.get(target, headers=headers, follow_redirects=False)
        status = getattr(resp, "status_code", 200)
        resp_headers = getattr(resp, "headers", {}) or {}
        if status in _REDIRECT_STATUSES:
            location = resp_headers.get("location") or resp_headers.get("Location")
            if not location:
                raise RuntimeError(f"OpenRouter download redirect missing location for {target}")
            target = urljoin(target, location)
            continue
        resp.raise_for_status()
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        with open(output_path, "wb") as f:
            f.write(resp.content)
        return
    raise RuntimeError(f"OpenRouter download exceeded redirect limit for {url}")


def _first_string(value: Any) -> str | None:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item:
                return item
    return None


def _fit_duration(spec: dict[str, Any] | None, duration_sec: int | None) -> int:
    try:
        duration = max(1, int(duration_sec or 5))
    except (TypeError, ValueError):
        duration = 5
    if not spec:
        return duration
    raw = spec.get("supported_durations")
    if not isinstance(raw, list):
        return duration
    lengths = sorted({int(v) for v in raw if isinstance(v, (int, float)) and int(v) > 0})
    if not lengths:
        return duration
    return next((v for v in lengths if v >= duration), lengths[-1])


def _fit_choice(spec: dict[str, Any] | None, field: str, value: str | None) -> str | None:
    candidate = str(value or "").strip()
    if not spec:
        return candidate or None
    raw = spec.get(field)
    if not isinstance(raw, list) or not raw:
        return candidate or None
    allowed = [str(v) for v in raw if isinstance(v, str) and v.strip()]
    if not allowed:
        return candidate or None
    if candidate in allowed:
        return candidate
    return allowed[0]


def _fit_generate_audio(spec: dict[str, Any] | None, generate_audio: bool) -> bool | None:
    if not spec:
        return bool(generate_audio)
    if "generate_audio" in spec and not spec.get("generate_audio"):
        return None
    return bool(generate_audio)


async def _fetch_video_models(client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    try:
        resp = await client.get(f"{_base_url()}/videos/models", headers=_auth_headers())
        resp.raise_for_status()
        data = resp.json().get("data")
        if not isinstance(data, list):
            return {}
        catalog: dict[str, dict[str, Any]] = {}
        for row in data:
            if not isinstance(row, dict):
                continue
            model_id = row.get("id")
            if isinstance(model_id, str) and model_id:
                catalog[model_id] = row
            slug = row.get("canonical_slug")
            if isinstance(slug, str) and slug and slug not in catalog:
                catalog[slug] = row
        return catalog
    except Exception as exc:
        log.warning("[OpenRouter] could not fetch /videos/models catalog: %s", exc)
        return {}


async def _poll_video(
    client: httpx.AsyncClient,
    task_id: str,
    poll_url: str,
    *,
    timeout_sec: int,
    poll_interval_sec: float,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout_sec
    current_url = poll_url
    while True:
        headers = _auth_headers() if _is_api_url(current_url) else None
        resp = await client.get(current_url, headers=headers)
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        next_poll = data.get("polling_url")
        if isinstance(next_poll, str) and next_poll and _is_api_url(next_poll):
            current_url = next_poll
        status = str(data.get("status", "")).lower()
        if status in {"completed", "succeeded", "success"}:
            return data
        if status in _TERMINAL_FAILURE_STATUSES:
            err = data.get("error")
            if isinstance(err, dict):
                msg = err.get("message") or err.get("code") or status
            else:
                msg = err or data.get("message") or status
            raise RuntimeError(f"OpenRouter video generation {status}: {msg}")
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(f"OpenRouter video generation timed out for task {task_id}")
        await asyncio.sleep(poll_interval_sec)


async def text_to_image(
    prompt: str,
    output_path: str,
    *,
    negative_prompt: str = "",
    aspect_ratio: str = "9:16",
    size: str = "",
    model: str = "",
    character_ref_path: str | None = None,
    positive_suffix: str = "",
    timeout_sec: int = 300,
) -> ImageResult:
    cfg = get_settings()
    model_id = model or getattr(cfg, "openrouter_image_model", "") or DEFAULT_IMAGE_MODEL
    full_prompt = f"{prompt}, {positive_suffix.strip()}" if positive_suffix else prompt
    if negative_prompt:
        log.info("[OpenRouter] negative_prompt is ignored by %s schema", model_id)

    payload: dict[str, Any] = {
        "model": model_id,
        "prompt": full_prompt,
        "n": 1,
    }
    if size:
        payload["size"] = size
    elif aspect_ratio:
        payload["aspect_ratio"] = aspect_ratio
    if character_ref_path:
        if os.path.isfile(character_ref_path):
            payload["input_references"] = [
                {"type": "image_url", "image_url": {"url": _encode_file_data_url(character_ref_path)}}
            ]
        else:
            log.info("[OpenRouter] character_ref_path %s does not exist, ignoring", character_ref_path)

    async with httpx.AsyncClient(timeout=timeout_sec) as client:
        resp = await client.post(f"{_base_url()}/images", headers=_headers(), json=payload)
        resp.raise_for_status()
        body = resp.json()
        items = body.get("data") if isinstance(body, dict) else None
        first = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else None
        if not first:
            raise RuntimeError("OpenRouter image generation returned no data entry")

        b64_data = first.get("b64_json")
        image_url = first.get("url")
        if isinstance(b64_data, str) and b64_data:
            raw = base64.b64decode(b64_data)
            os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
            with open(output_path, "wb") as f:
                f.write(raw)
            return ImageResult(url=image_url or output_path, local_path=output_path, model=model_id)

        if isinstance(image_url, str) and image_url:
            await _download(client, image_url, output_path)
            return ImageResult(url=image_url, local_path=output_path, model=model_id)

        raise RuntimeError("OpenRouter image generation returned neither url nor b64_json")


async def image_to_video(
    image_path: str,
    prompt: str,
    output_path: str,
    duration_sec: int = 5,
    aspect_ratio: str = "9:16",
    quality: str = "standard",
    character_ref_path: str | None = None,
    camera_control: dict | None = None,
    timeout_sec: int = 600,
    *,
    model: str = "",
    catalog_cache: dict[str, dict[str, Any]] | None = None,
) -> VideoResult:
    if not os.path.isfile(image_path):
        raise FileNotFoundError(f"OpenRouter start frame not found: {image_path}")

    cfg = get_settings()
    model_id = model or getattr(cfg, "openrouter_video_model", "") or DEFAULT_VIDEO_MODEL
    resolution = getattr(cfg, "openrouter_video_resolution", "") or DEFAULT_VIDEO_RESOLUTION
    generate_audio = bool(getattr(cfg, "openrouter_video_generate_audio", False))
    if character_ref_path:
        log.info("[OpenRouter] character_ref_path is ignored by %s video schema", model_id)
    if camera_control:
        log.info("[OpenRouter] camera_control is ignored by %s video schema", model_id)
    if quality and str(quality).strip().lower() not in {"standard", "pro", "quality", "high"}:
        log.info("[OpenRouter] quality=%s ignored by %s video schema", quality, model_id)

    frame_data_url = _encode_file_data_url(image_path)

    async with httpx.AsyncClient(timeout=timeout_sec) as client:
        if catalog_cache is not None and model_id in catalog_cache:
            catalog = catalog_cache
        elif catalog_cache is not None and catalog_cache.get("__loaded__"):
            catalog = catalog_cache
        else:
            catalog = await _fetch_video_models(client)
            if catalog_cache is not None:
                catalog_cache.update(catalog)
                catalog_cache["__loaded__"] = {}  # marker so empty/failed fetch isn't retried per client
        spec = catalog.get(model_id)

        fitted_duration = _fit_duration(spec, duration_sec)
        fitted_resolution = _fit_choice(spec, "supported_resolutions", resolution)
        fitted_ratio = _fit_choice(spec, "supported_aspect_ratios", aspect_ratio)
        fitted_audio = _fit_generate_audio(spec, generate_audio)

        payload: dict[str, Any] = {
            "model": model_id,
            "prompt": prompt,
            "duration": fitted_duration,
            "frame_images": [
                {
                    "type": "image_url",
                    "image_url": {"url": frame_data_url},
                    "frame_type": "first_frame",
                }
            ],
        }
        if fitted_resolution:
            payload["resolution"] = fitted_resolution
        if fitted_ratio:
            payload["aspect_ratio"] = fitted_ratio
        if fitted_audio is not None:
            payload["generate_audio"] = fitted_audio

        resp = await client.post(f"{_base_url()}/videos", headers=_headers(), json=payload)
        resp.raise_for_status()
        created = resp.json()
        created_data = created.get("data") if isinstance(created.get("data"), dict) else created
        task_id = created_data.get("id") or created_data.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            raise RuntimeError("OpenRouter video generation returned no task id")

        default_poll_url = f"{_base_url()}/videos/{task_id}"
        created_poll_url = created_data.get("polling_url")
        poll_url = (
            created_poll_url
            if isinstance(created_poll_url, str) and created_poll_url and _is_api_url(created_poll_url)
            else default_poll_url
        )

        result = await _poll_video(
            client,
            task_id,
            poll_url,
            timeout_sec=timeout_sec,
            poll_interval_sec=5,
        )

        signed_url = _first_string(result.get("urls")) or _first_string(result.get("url")) or _first_string(result.get("video_url"))
        unsigned_url = _first_string(result.get("unsigned_urls"))
        download_url = signed_url or unsigned_url or f"{_base_url()}/videos/{task_id}/content"

        await _download(client, download_url, output_path)

    return VideoResult(
        url=download_url,
        local_path=output_path,
        duration_sec=float(result.get("duration") or fitted_duration),
        task_id=task_id,
        model=str(result.get("model") or model_id),
    )


class OpenRouterImageProvider(ImageProvider):
    """OpenRouter implementation of the L3 ImageProvider interface."""

    def __init__(self, *, model: str = "", output_dir: str | None = None) -> None:
        self.model = model
        self.output_dir = output_dir

    async def text_to_image(
        self,
        prompt: str,
        negative_prompt: str = "",
        aspect_ratio: str = "9:16",
        *,
        output_path: str | None = None,
        size: str = "",
    ) -> ImageResult:
        target = output_path or os.path.join(
            self.output_dir or tempfile.gettempdir(),
            f"openrouter_img_{uuid.uuid4().hex}.png",
        )
        return await text_to_image(
            prompt=prompt,
            output_path=target,
            negative_prompt=negative_prompt,
            aspect_ratio=aspect_ratio,
            size=size,
            model=self.model,
        )


class OpenRouterVideoProvider(VideoProvider):
    """OpenRouter implementation of the L3 VideoProvider interface with per-client model cache."""

    def __init__(self, *, model: str = "", output_dir: str | None = None) -> None:
        self.model = model
        self.output_dir = output_dir
        self._video_models_cache: dict[str, dict[str, Any]] = {}

    async def image_to_video(
        self,
        image_path: str,
        prompt: str,
        duration_sec: int = 5,
        aspect_ratio: str = "9:16",
        model_name: str = "standard",
        *,
        output_path: str | None = None,
    ) -> VideoResult:
        target = output_path or os.path.join(
            self.output_dir or tempfile.gettempdir(),
            f"openrouter_vid_{uuid.uuid4().hex}.mp4",
        )
        return await image_to_video(
            image_path=image_path,
            prompt=prompt,
            output_path=target,
            duration_sec=duration_sec,
            aspect_ratio=aspect_ratio,
            quality=model_name,
            model=self.model,
            catalog_cache=self._video_models_cache,
        )
