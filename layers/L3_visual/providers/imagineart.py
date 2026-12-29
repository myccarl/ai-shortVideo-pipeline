"""Opt-in ImagineArt backend for L3 visual generation.

One ``IMAGINE_API_KEY`` covers ImagineArt's own image models and partner video
models (Seedance, Kling, ...), all behind the same async submit-and-poll API:

- Images: ``POST /image/generate`` (default ``imagineart-2.0``; a character
  reference switches to ``imagineart-2.0-edit`` with the reference uploaded
  through the assets API, since URL inputs take no local files).
- Videos: ``POST /video/generate`` (default ``seedance-2.0-frames``, first
  frame uploaded the same way). The request input is assembled from the
  model's declared inputs in ``GET /models``: the API rejects undeclared
  fields, and each partner model names its inputs slightly differently, so
  the catalog is the source of truth instead of a hard-coded schema. A
  required input this backend cannot supply, or a duration / ratio /
  resolution the model does not declare, raises ``ProviderSpecError``
  before anything is submitted or charged.

Docs: https://platform.imagine.art/docs
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import mimetypes
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from config.settings import get_settings
from layers.L3_visual.providers.base import (
    ImageProvider,
    ImageResult,
    ProviderPendingError,
    ProviderSpecError,
    ProviderTaskFailedError,
    VideoProvider,
    VideoResult,
)
from layers.L3_visual.providers.image_backends import ImageBackend
from layers.L3_visual.providers.task_receipt import file_sha256, read_task
from layers.L3_visual.providers.safe_download import check_url, safe_download

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.imagine.art/v1"
DEFAULT_IMAGE_MODEL = "imagineart-2.0"
EDIT_IMAGE_MODEL = "imagineart-2.0-edit"
DEFAULT_VIDEO_MODEL = "seedance-2.0-frames"
DEFAULT_VIDEO_RESOLUTION = "720p"
# Seedance 2.0 frame mode; other models picked via IMAGINE_VIDEO_MODEL are
# still checked against their declared inputs before submitting.
DURATIONS = tuple(range(4, 16))

_IMAGE_ASPECT_RATIOS = {"1:1", "9:16", "16:9", "4:3", "3:4", "2:3", "3:2", "21:9", "4:5", "5:4"}
_VIDEO_ASPECT_RATIOS = {"16:9", "9:16", "1:1", "4:3", "3:4", "21:9"}
_MAX_PROMPT_CHARS = 2000
# Published per-image prices (platform.imagine.art/docs); models not listed
# here report no cost rather than a guessed one.
_IMAGE_COST_USD = {
    "imagineart-2.0": 0.045,
    "imagineart-2.0-edit": 0.075,
    "imagineart-1.5": 0.03,
    "z-image-turbo": 0.015,
}
_UPLOAD_MIME_TYPES = {"image/png", "image/jpeg", "image/webp"}
_DEFAULT_PORTS = {"http": 80, "https": 443}


def is_imagineart_provider(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"imagineart", "imagine_art", "imagine-art", "imagine"}


def _api_key() -> str:
    cfg = get_settings()
    key = str(getattr(cfg, "imagine_api_key", "") or os.getenv("IMAGINE_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("IMAGINE_API_KEY is required for ImagineArt media generation")
    return key


def _base_url() -> str:
    cfg = get_settings()
    raw = str(getattr(cfg, "imagine_base_url", "") or DEFAULT_BASE_URL).strip().rstrip("/")
    parts = urlsplit(raw)
    if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
        raise RuntimeError(f"IMAGINE_BASE_URL must be a clean https:// URL: {raw}")
    return raw


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"}


def _allow_fake_ip_dns() -> bool:
    return bool(getattr(get_settings(), "imagine_allow_fake_ip_dns", True))


def _is_api_url(url: str) -> bool:
    """True only for links on the configured API origin; signed CDN links get no key."""
    try:
        base, target = urlsplit(_base_url()), urlsplit(url)
        base_port = base.port or _DEFAULT_PORTS.get(base.scheme.lower())
        target_port = target.port or _DEFAULT_PORTS.get(target.scheme.lower())
    except ValueError:
        return False
    return (
        base.scheme.lower() == target.scheme.lower()
        and (base.hostname or "").lower() == (target.hostname or "").lower()
        and base_port == target_port
        and not target.username
        and not target.password
    )


def _data(resp: Any, what: str) -> Any:
    """Unwrap the ``{"status": ..., "data": ...}`` envelope, surfacing API errors."""
    try:
        body = resp.json()
    except Exception:
        body = None
    if resp.status_code >= 400 or not isinstance(body, dict) or "data" not in body:
        detail = ""
        if isinstance(body, dict):
            detail = str(body.get("message") or body.get("error") or "")[:200]
        raise RuntimeError(f"ImagineArt {what} failed (HTTP {resp.status_code}): {detail or 'unexpected response'}")
    return body["data"]


async def _submit(client: httpx.AsyncClient, kind: str, model_id: str, model_input: dict[str, Any]) -> str:
    resp = await client.post(
        f"{_base_url()}/{kind}/generate",
        headers=_headers(),
        json={"model": model_id, "input": model_input},
    )
    data = _data(resp, f"{kind} generation submit")
    gen_id = data.get("id") if isinstance(data, dict) else None
    if not isinstance(gen_id, str) or not gen_id:
        raise RuntimeError("ImagineArt generation submit returned no id")
    return gen_id


async def _poll(
    client: httpx.AsyncClient,
    gen_id: str,
    *,
    timeout_sec: float,
    poll_interval_sec: float,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout_sec
    while True:
        resp = await client.get(f"{_base_url()}/generations/{quote(gen_id, safe='')}/status", headers=_headers())
        if resp.status_code == 429 or resp.status_code >= 500:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"ImagineArt generation timed out for id {gen_id}")
            try:
                wait = float(resp.headers.get("retry-after") or poll_interval_sec)
            except (TypeError, ValueError):
                wait = poll_interval_sec
            await asyncio.sleep(min(max(wait, poll_interval_sec), 60.0, remaining))
            continue
        data = _data(resp, "generation status")
        if not isinstance(data, dict):
            raise RuntimeError("ImagineArt generation status returned an unexpected shape")
        status = str(data.get("status", "")).lower()
        if status == "completed":
            return data
        if status == "failed":
            detail = data.get("error") or data.get("message") or "no detail given"
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("code") or detail
            raise ProviderTaskFailedError(f"ImagineArt generation failed (id {gen_id}): {str(detail)[:200]}")
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(f"ImagineArt generation timed out for id {gen_id}")
        await asyncio.sleep(poll_interval_sec)


def _output_url(data: dict[str, Any], key: str) -> str:
    items = data.get(key)
    if isinstance(items, list):
        for item in items:
            url = item.get("url") if isinstance(item, dict) else item
            if isinstance(url, str) and url:
                return url
    for fallback in ("url", "output_url"):
        url = data.get(fallback)
        if isinstance(url, str) and url:
            return url
    raise RuntimeError(f"ImagineArt generation completed without a {key} URL")


async def _upload_image(client: httpx.AsyncClient, path: str, *, poll_interval_sec: float,
                        expected_sha: str = "") -> str:
    """Upload a local image as an asset and return its public URL.

    URL inputs accept no local files, so the first frame / character
    reference goes through the three-step assets flow: create, PUT the raw
    bytes to the signed storage URL (no API key on that request), then wait
    until processing finishes.
    """
    mime_type = mimetypes.guess_type(path)[0] or ""
    if mime_type not in _UPLOAD_MIME_TYPES:
        raise ProviderSpecError(f"ImagineArt upload needs a PNG/JPEG/WebP image, got {path}")
    with open(path, "rb") as f:
        raw = f.read()
    if expected_sha and hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ProviderSpecError("ImagineArt 首帧在提交前发生变化，已取消本次请求")
    resp = await client.post(
        f"{_base_url()}/assets/files/uploads",
        headers=_headers(),
        json={"content_type": mime_type, "content_length": len(raw)},
    )
    upload = _data(resp, "asset upload create")
    upload_id = upload.get("id") if isinstance(upload, dict) else None
    upload_url = upload.get("upload_url") if isinstance(upload, dict) else None
    if not isinstance(upload_id, str) or not upload_id or not isinstance(upload_url, str) or not upload_url:
        raise RuntimeError("ImagineArt asset upload create returned no id/upload_url")
    # The PUT target comes from the response, so it gets the same public-host
    # check as a download link before any bytes are sent to it.
    check_url(upload_url, allow_fake_ip_dns=_allow_fake_ip_dns())
    put_resp = await client.put(upload_url, content=raw, headers={"Content-Type": mime_type})
    if put_resp.status_code >= 400:
        raise RuntimeError(f"ImagineArt asset upload failed (HTTP {put_resp.status_code})")

    deadline = asyncio.get_running_loop().time() + 60
    while True:
        status_resp = await client.get(f"{_base_url()}/assets/files/{quote(upload_id, safe='')}/status", headers=_headers())
        if status_resp.status_code >= 500 and asyncio.get_running_loop().time() < deadline:
            # The docs note the status can briefly answer 500 while processing.
            await asyncio.sleep(min(poll_interval_sec, 2.0))
            continue
        asset = _data(status_resp, "asset status")
        status = str(asset.get("status", "")).lower() if isinstance(asset, dict) else ""
        if status == "finished":
            if isinstance(asset, dict):
                for key in ("url", "asset_url", "public_url"):
                    asset_url = asset.get(key)
                    if isinstance(asset_url, str) and asset_url.startswith("https://"):
                        return asset_url
            # Documented stable pattern when the status carries no URL:
            # https://platform.imagine.art/docs (Uploads, step 3).
            return f"https://asset.imagine.art/processed/{upload_id}"
        if status == "error":
            raise RuntimeError(f"ImagineArt asset {upload_id} could not be processed")
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(f"ImagineArt asset {upload_id} is still processing after a minute")
        await asyncio.sleep(min(poll_interval_sec, 2.0))


async def _download(client: httpx.AsyncClient, url: str, output_path: str, *, kind: str) -> None:
    await safe_download(
        url,
        output_path,
        kind=kind,  # type: ignore[arg-type]
        client=client,
        auth_headers=lambda u: _headers() if _is_api_url(u) else None,
        allow_fake_ip_dns=_allow_fake_ip_dns(),
    )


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
    model_id = model or getattr(cfg, "imagine_image_model", "") or DEFAULT_IMAGE_MODEL
    full_prompt = f"{prompt}, {positive_suffix.strip()}" if positive_suffix else prompt
    if len(full_prompt) > _MAX_PROMPT_CHARS:
        raise ProviderSpecError(
            f"ImagineArt image prompt is {len(full_prompt)} chars, the API accepts at most {_MAX_PROMPT_CHARS}"
        )
    ratio = str(aspect_ratio or "9:16").strip()
    if ratio != "auto" and ratio not in _IMAGE_ASPECT_RATIOS:
        raise ProviderSpecError(f"ImagineArt image model {model_id} does not accept aspect_ratio={ratio!r}")
    if negative_prompt:
        log.info("[ImagineArt] negative_prompt is not an input of %s, ignoring it", model_id)
    poll_interval = float(getattr(cfg, "imagine_poll_interval_sec", 3.0) or 3.0)

    use_ref = bool(character_ref_path and os.path.isfile(character_ref_path))
    if character_ref_path and not use_ref:
        log.info("[ImagineArt] character_ref_path %s does not exist, falling back to text-to-image", character_ref_path)
    if use_ref and model_id == DEFAULT_IMAGE_MODEL:
        model_id = EDIT_IMAGE_MODEL
    elif use_ref and not model_id.endswith("-edit"):
        log.info("[ImagineArt] %s takes no reference image, ignoring character_ref_path", model_id)
        use_ref = False

    async with httpx.AsyncClient(timeout=timeout_sec) as client:
        model_input: dict[str, Any] = {"prompt": full_prompt}
        if ratio != "auto":
            model_input["aspect_ratio"] = ratio
        if use_ref:
            assert character_ref_path is not None
            model_input["image_urls"] = [await _upload_image(client, character_ref_path, poll_interval_sec=poll_interval)]
        gen_id = await _submit(client, "image", model_id, model_input)
        data = await _poll(client, gen_id, timeout_sec=timeout_sec, poll_interval_sec=poll_interval)
        image_url = _output_url(data, "images")
        await _download(client, image_url, output_path, kind="image")
    return ImageResult(
        url=image_url,
        local_path=output_path,
        model=model_id,
        cost_usd=_IMAGE_COST_USD.get(model_id),
    )


# Semantic values this backend can supply, keyed by the input names partner
# models declare for them in GET /models.
_VIDEO_INPUT_NAMES: dict[str, tuple[str, ...]] = {
    "prompt": ("prompt",),
    "image_url": ("image_url", "first_frame_image", "start_image_url", "first_frame", "start_frame_url", "image"),
    "image_urls": ("image_urls", "frames_images", "frame_images", "reference_image_urls", "reference_images"),
    "duration": ("duration", "duration_seconds", "duration_sec"),
    "aspect_ratio": ("aspect_ratio", "ratio"),
    "resolution": ("resolution",),
    "generate_audio": ("generate_audio", "native_audio", "with_audio", "audio"),
    "negative_prompt": ("negative_prompt",),
}
_NAME_TO_SEMANTIC = {name: semantic for semantic, names in _VIDEO_INPUT_NAMES.items() for name in names}


def _build_video_input(model_id: str, declared: list[Any], values: dict[str, Any]) -> dict[str, Any]:
    """Assemble the submit input from the model's declared inputs only."""
    # Audio is an explicit opt-in (IMAGINE_VIDEO_GENERATE_AUDIO): a model
    # that cannot generate it must say so, not silently ship a silent clip.
    if values.get("generate_audio") and not any(
        isinstance(spec, dict) and _NAME_TO_SEMANTIC.get(str(spec.get("name") or "")) == "generate_audio"
        for spec in declared
    ):
        raise ProviderSpecError(
            f"ImagineArt model {model_id} does not declare a generate_audio input; "
            "unset IMAGINE_VIDEO_GENERATE_AUDIO or pick a model that takes it"
        )
    model_input: dict[str, Any] = {}
    for spec in declared:
        if not isinstance(spec, dict):
            continue
        name = str(spec.get("name") or "")
        semantic = _NAME_TO_SEMANTIC.get(name)
        value = values.get(semantic) if semantic else None
        if value is None:
            if spec.get("required"):
                raise ProviderSpecError(
                    f"ImagineArt model {model_id} requires input {name!r}, which this backend cannot supply"
                )
            continue
        allowed = spec.get("values")
        if isinstance(allowed, list) and allowed and value not in allowed:
            # The catalog spells enums its own way (Seedance resolution is
            # "720P", Kling duration is the string "5"): send its spelling
            # when the value matches apart from case or type.
            match = next(
                (a for a in allowed if str(a).lower() == str(value).lower()), None
            )
            if match is None:
                raise ProviderSpecError(
                    f"ImagineArt model {model_id} input {name}={value!r} is not one of {allowed}"
                )
            value = match
        if semantic == "duration":
            for bound in ("min", "max"):
                limit = spec.get(bound)
                if isinstance(limit, (int, float)) and (
                    (bound == "min" and value < limit) or (bound == "max" and value > limit)
                ):
                    raise ProviderSpecError(
                        f"ImagineArt model {model_id} duration {value}s is outside its declared {bound}={limit}"
                    )
        model_input[name] = value
    return model_input


async def _fetch_model_inputs(client: httpx.AsyncClient, model_id: str) -> list[Any]:
    cursor: str | None = None
    for _ in range(10):
        url = f"{_base_url()}/models?limit=100" + (f"&cursor={quote(str(cursor), safe='')}" if cursor else "")
        resp = await client.get(url, headers=_headers())
        body = resp.json() if resp.status_code < 400 else {}
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list):
            raise RuntimeError(f"ImagineArt model catalog lookup failed (HTTP {resp.status_code})")
        for row in data:
            if isinstance(row, dict) and row.get("id") == model_id:
                inputs = row.get("inputs")
                if not isinstance(inputs, list):
                    raise RuntimeError(f"ImagineArt model {model_id} lists no inputs in GET /models")
                return inputs
        pagination = body.get("pagination") if isinstance(body, dict) else None
        cursor = pagination.get("next_cursor") if isinstance(pagination, dict) else None
        if not cursor:
            break
    raise RuntimeError(
        f"ImagineArt model {model_id!r} is not in GET /models for this key; check IMAGINE_VIDEO_MODEL"
    )


def _receipt_path(output_path: str) -> str:
    return f"{output_path}.imagineart.json"


def _request_fingerprint(**fields: Any) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode("utf-8")).hexdigest()


def _load_resumable_receipt(receipt_path: str, fingerprint: str) -> dict[str, Any] | None:
    if not os.path.isfile(receipt_path):
        return None
    try:
        with open(receipt_path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("status") != "submitted" or data.get("request_fingerprint") != fingerprint:
        return None
    task_id = data.get("task_id")
    return data if isinstance(task_id, str) and task_id else None


def _write_receipt(receipt_path: str, record: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(receipt_path) or ".", exist_ok=True)
    tmp_path = f"{receipt_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2)
    os.replace(tmp_path, receipt_path)


async def image_to_video(
    image_path: str,
    prompt: str,
    output_path: str,
    duration_sec: int = 5,
    aspect_ratio: str = "9:16",
    quality: str = "standard",
    character_ref_path: str | None = None,
    ref_image_paths: list[str] | None = None,
    camera_control: dict | None = None,
    timeout_sec: int | None = None,
    *,
    model: str = "",
    resume_task_id: str | None = None,
    existing_task: str | None = None,
) -> VideoResult:
    cfg = get_settings()
    model_id = model or getattr(cfg, "imagine_video_model", "") or DEFAULT_VIDEO_MODEL
    resolution = str(getattr(cfg, "imagine_video_resolution", "") or DEFAULT_VIDEO_RESOLUTION)
    generate_audio = bool(getattr(cfg, "imagine_video_generate_audio", False))
    poll_timeout = int(timeout_sec or getattr(cfg, "imagine_poll_timeout_sec", 900) or 900)
    poll_interval = float(getattr(cfg, "imagine_poll_interval_sec", 3.0) or 3.0)

    try:
        duration = int(duration_sec)
    except (TypeError, ValueError) as exc:
        raise ProviderSpecError(f"Invalid duration_sec={duration_sec!r} for ImagineArt model {model_id}") from exc
    if duration not in DURATIONS:
        raise ProviderSpecError(
            f"ImagineArt model {model_id} supports duration {DURATIONS[0]}..{DURATIONS[-1]}s, got {duration}s"
        )
    ratio = str(aspect_ratio or "9:16").strip()
    if ratio not in _VIDEO_ASPECT_RATIOS:
        raise ProviderSpecError(f"ImagineArt video model {model_id} does not accept aspect_ratio={ratio!r}")
    if ref_image_paths or character_ref_path:
        raise ProviderSpecError(
            f"ImagineArt model {model_id} takes the first frame only, no extra reference images"
        )
    if camera_control:
        log.info("[ImagineArt] camera_control is not an input of %s, ignoring it", model_id)
    if quality and str(quality).strip().lower() not in {"standard", "pro", "quality", "high"}:
        log.info("[ImagineArt] quality=%s ignored by %s video schema", quality, model_id)
    if not image_path or not os.path.isfile(image_path):
        raise FileNotFoundError(f"ImagineArt start frame not found: {image_path}")

    stat = os.stat(image_path)
    fingerprint = _request_fingerprint(
        model=model_id,
        prompt=prompt,
        duration=duration,
        resolution=resolution,
        aspect_ratio=ratio,
        generate_audio=generate_audio,
        image_path=os.path.abspath(image_path),
        image_size=stat.st_size,
        image_mtime_ns=stat.st_mtime_ns,
    )
    receipt_path = _receipt_path(output_path)
    existing = (read_task(Path(receipt_path), "imagineart", existing_task) if existing_task is not None
                else _load_resumable_receipt(receipt_path, fingerprint))

    async with httpx.AsyncClient(timeout=max(poll_timeout, 60)) as client:
        if resume_task_id or existing is not None:
            task_id = resume_task_id or existing["task_id"]  # type: ignore[index]
            receipt = existing or {
                "provider": "imagineart",
                "model": model_id,
                "task_id": task_id,
                "request_fingerprint": fingerprint,
                "status": "submitted",
            }
            _write_receipt(receipt_path, receipt)
            log.info("[ImagineArt] resuming existing video task_id=%s", task_id)
        else:
            frame_sha = file_sha256(image_path)
            frame_url = await _upload_image(client, image_path, poll_interval_sec=poll_interval, expected_sha=frame_sha)
            declared = await _fetch_model_inputs(client, model_id)
            model_input = _build_video_input(
                model_id,
                declared,
                {
                    "prompt": prompt,
                    "image_url": frame_url,
                    "image_urls": [frame_url],
                    "duration": duration,
                    "aspect_ratio": ratio,
                    "resolution": resolution,
                    "generate_audio": generate_audio,
                },
            )
            task_id = await _submit(client, "video", model_id, model_input)
            receipt = {
                "provider": "imagineart",
                "model": model_id,
                "task_id": task_id,
                "request_fingerprint": fingerprint,
                "submitted_images": [frame_sha],
                "status": "submitted",
            }
            # Saved before polling: a rerun resumes this task instead of
            # submitting (and paying for) a second one.
            _write_receipt(receipt_path, receipt)

        try:
            data = await _poll(client, task_id, timeout_sec=poll_timeout, poll_interval_sec=poll_interval)
            download_url = _output_url(data, "videos")
            await _download(client, download_url, output_path, kind="video")
        except ProviderTaskFailedError as exc:
            # Nothing left to resume: a rerun has to submit a new task.
            receipt.update(status="failed", last_error=str(exc))
            _write_receipt(receipt_path, receipt)
            raise
        except Exception as exc:
            receipt["last_error"] = str(exc)
            _write_receipt(receipt_path, receipt)
            raise ProviderPendingError(f"ImagineArt task_id={task_id} pending after error: {exc}") from exc

        receipt["video_sha256"] = file_sha256(output_path)
        receipt["status"] = "completed"
        _write_receipt(receipt_path, receipt)

    return VideoResult(
        url=download_url,
        local_path=output_path,
        duration_sec=float(duration),
        task_id=task_id,
        model=model_id,
        # The API does not report the charged cost per generation, so the
        # registry fills in the per-second estimate (IMAGINE_USD_PER_SEC).
        cost_usd=None,
        cost_cny=0.0,
        cost_is_estimate=True,
        has_audio=generate_audio,
        actual_spec={
            "model": model_id,
            "duration_sec": duration,
            "resolution": resolution,
            "aspect_ratio": ratio,
        },
    )


class ImagineArtImageProvider(ImageProvider):
    """ImagineArt implementation of the L3 ImageProvider interface."""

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
        character_ref_path: str | None = None,
    ) -> ImageResult:
        target = output_path or os.path.join(
            self.output_dir or tempfile.gettempdir(),
            f"imagineart_img_{uuid.uuid4().hex}.png",
        )
        return await text_to_image(
            prompt=prompt,
            output_path=target,
            negative_prompt=negative_prompt,
            aspect_ratio=aspect_ratio,
            model=self.model,
            character_ref_path=character_ref_path,
        )


class ImagineArtVideoProvider(VideoProvider):
    """ImagineArt implementation of the L3 VideoProvider interface."""

    def __init__(self, *, model: str = "", output_dir: str | None = None) -> None:
        self.model = model
        self.output_dir = output_dir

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
            f"imagineart_vid_{uuid.uuid4().hex}.mp4",
        )
        return await image_to_video(
            image_path=image_path,
            prompt=prompt,
            output_path=target,
            duration_sec=duration_sec,
            aspect_ratio=aspect_ratio,
            quality=model_name,
            model=self.model,
        )


# Picked when VISUAL_IMAGE_PROVIDER is this name or an alias (see providers/image_backends.py).
IMAGE_BACKEND = ImageBackend(
    name="imagineart",
    module=__name__,
    model_setting="imagine_image_model",
    aliases=("imagine_art", "imagine-art"),
    edits=lambda cfg: (cfg.imagine_image_model or DEFAULT_IMAGE_MODEL) == DEFAULT_IMAGE_MODEL
    or cfg.imagine_image_model.endswith("-edit"),
)
