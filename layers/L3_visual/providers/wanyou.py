"""Opt-in WanYou API (lxmone.xyz) image & video provider for L3 visual generation.

Supports:
- Images: POST /v1/images/generations (T2I) and multipart POST /v1/images/edits
  when a character/product reference image is provided (e.g. gpt-image-2,
  gpt-image-2.6, seedream-5.0-pro, nano-banana-3).
- Videos: POST /v1/videos (Seedance 2.5 native assets, Seedance 2.0, Wan 3.0,
  MiniMax H3) and POST /v1/videos/generations (Protocol B -hc / -b / -c models),
  with task receipt persistence for safe resume without re-billing.
- Live zero-auth model discovery via GET /api/v1/docs/model-catalog filtering
  available == True so newly added or retired models stay synced automatically.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import ipaddress
import json
import logging
import mimetypes
import os
import re
import socket
import tempfile
import uuid
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from config.settings import get_settings
from layers.L3_visual.providers.base import (
    ImageProvider,
    ImageResult,
    ProviderPendingError,
    ProviderSpecError,
    VideoProvider,
    VideoResult,
)

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://lxmone.xyz/v1"
DEFAULT_IMAGE_MODEL = "gpt-image-2"
DEFAULT_VIDEO_MODEL = "seedance2.5-720s"
DEFAULT_VIDEO_RESOLUTION = "720p"

_DEFAULT_PORTS = {"http": 80, "https": 443}
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_TERMINAL_FAILURE_STATUSES = {"failed", "error", "canceled", "cancelled", "expired"}
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
_MP4_BRANDS = (b"ftyp",)
_MAX_IMAGE_DOWNLOAD_BYTES = 32 * 1024 * 1024
_MAX_VIDEO_DOWNLOAD_BYTES = 256 * 1024 * 1024

_ASPECT_RATIO_TO_SIZE = {
    "9:16": "1024x1536",
    "16:9": "1536x1024",
    "1:1": "1024x1024",
    "3:4": "1024x1536",
    "4:3": "1536x1024",
}

_PROTOCOL_B_EXACT = {"minimax-h3-b", "minimax-h3-c"}
_AT_IMAGE_RE = re.compile(r"@image\d+\b", re.IGNORECASE)


def is_wanyou_provider(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"wanyou", "lxmone", "lxmone.xyz", "lxmone_xyz"}


def _api_key() -> str:
    cfg = get_settings()
    key = (
        getattr(cfg, "wanyou_api_key", "")
        or os.getenv("WANYOU_API_KEY")
        or os.getenv("LXMONE_API_KEY")
        or ""
    )
    key = str(key).strip()
    if not key:
        raise RuntimeError("WANYOU_API_KEY is required for WanYou (lxmone.xyz) media generation")
    return key


def _base_url() -> str:
    cfg = get_settings()
    raw = (
        getattr(cfg, "wanyou_base_url", "")
        or os.getenv("WANYOU_BASE_URL")
        or DEFAULT_BASE_URL
    ).strip().rstrip("/")
    parts = urlsplit(raw)
    if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
        raise RuntimeError(f"WANYOU_BASE_URL must be a clean https:// URL: {raw}")
    return raw


def _catalog_url() -> str:
    parts = urlsplit(_base_url())
    return f"{parts.scheme}://{parts.netloc}/api/v1/docs/model-catalog"


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_api_key()}"}


def _json_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {_api_key()}",
        "Content-Type": "application/json",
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
    """True only for links on the configured WanYou API origin and base path."""
    base = _origin_and_path(_base_url())
    target = _origin_and_path(url)
    if base is None or target is None or base[0] != target[0]:
        return False
    base_path = base[1].rstrip("/")
    return not base_path or target[1] == base_path or target[1].startswith(base_path + "/")


def _allow_fake_ip_dns() -> bool:
    return bool(getattr(get_settings(), "wanyou_allow_fake_ip_dns", True))


def _validate_download_url(url: str) -> None:
    """Ensure media downloads target trusted public HTTPS destinations only."""
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise RuntimeError(f"Unsafe WanYou download URL: {url}") from exc
    if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
        raise RuntimeError(f"WanYou download requires a clean https:// URL: {url}")
    host = parts.hostname.lower().rstrip(".")
    if host == "localhost" or "." not in host or any(host.endswith(suffix) for suffix in _LOCAL_SUFFIXES):
        raise RuntimeError(f"Refusing WanYou download from non-public host: {host}")
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            raise RuntimeError(f"Refusing WanYou download from non-global IP: {host}")
        return
    port = parts.port or 443
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return
    for info in infos:
        addr = info[4][0].split("%", 1)[0]
        try:
            resolved = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if resolved.is_global:
            continue
        if _allow_fake_ip_dns() and resolved.version == 4 and resolved in _FAKE_IP_NETWORK:
            continue
        raise RuntimeError(f"Refusing WanYou download resolving to non-global IP: {host}")


def _looks_like_mp4(head: bytes) -> bool:
    return len(head) >= 8 and head[4:8] in _MP4_BRANDS


def _encode_file_base64(path: str) -> str:
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


def _encode_file_data_url(path: str) -> str:
    mime_type = mimetypes.guess_type(path)[0] or "image/png"
    return f"data:{mime_type};base64,{_encode_file_base64(path)}"


def _aspect_ratio_to_size(aspect_ratio: str, explicit_size: str = "") -> str:
    if explicit_size and explicit_size.strip():
        return explicit_size.strip()
    ratio = str(aspect_ratio or "9:16").strip()
    return _ASPECT_RATIO_TO_SIZE.get(ratio, "1024x1536")


def _is_seedance25_model(model_id: str) -> bool:
    m = model_id.strip().lower()
    return m.startswith("seedance2.5") or m.startswith("seedance-2.5")


def _is_protocol_b_model(model_id: str) -> bool:
    m = model_id.strip().lower()
    return m.endswith("-hc") or m in _PROTOCOL_B_EXACT


def _is_minimax_h3_model(model_id: str) -> bool:
    m = model_id.strip().lower()
    return m.startswith("minimax-h3") and not _is_protocol_b_model(m)


def _ensure_at_image_prompt(prompt: str, asset_count: int) -> str:
    cleaned = prompt.strip()
    if asset_count <= 0 or _AT_IMAGE_RE.search(cleaned):
        return cleaned
    return f"@image1 {cleaned}" if cleaned else "@image1"


def _first_string(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item.strip():
                return item.strip()
    return None


def _extract_video_download_url(data: dict[str, Any], task_id: str) -> str:
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    for candidate in (
        meta.get("direct_url"),
        meta.get("video_url"),
        meta.get("url"),
        data.get("video_url"),
        data.get("url"),
        data.get("urls"),
        data.get("output_url"),
    ):
        found = _first_string(candidate)
        if found:
            return found
    return f"{_base_url()}/videos/{task_id}/content"


def _extract_cost_usd(payload: Any) -> float | None:
    if not isinstance(payload, dict):
        return None
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    cost = usage.get("cost")
    if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
        return float(cost)
    return None


async def fetch_live_models(
    *,
    purpose: str | None = None,
    client: httpx.AsyncClient | None = None,
    timeout_sec: float = 15.0,
) -> list[dict[str, Any]]:
    """Fetch currently available models from WanYou's zero-auth model catalog.

    Filters strictly to entries with ``available is True`` and optional ``purpose``
    (``"image"``, ``"video"``, or ``"language"``).
    """
    url = _catalog_url()
    purpose_norm = purpose.strip().lower() if isinstance(purpose, str) and purpose.strip() else None

    async def _run(http_client: httpx.AsyncClient) -> list[dict[str, Any]]:
        resp = await http_client.get(url)
        resp.raise_for_status()
        body = resp.json()
        if isinstance(body, list):
            rows = body
        elif isinstance(body, dict):
            rows = body.get("models") or body.get("data") or []
        else:
            rows = []
        result: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("available") is not True:
                continue
            if purpose_norm and str(row.get("purpose", "")).strip().lower() != purpose_norm:
                continue
            model_id = row.get("id") or row.get("model")
            if isinstance(model_id, str) and model_id.strip():
                result.append(row)
        return result

    if client is not None:
        return await _run(client)
    async with httpx.AsyncClient(timeout=timeout_sec) as owned_client:
        return await _run(owned_client)


async def _download(
    client: httpx.AsyncClient,
    url: str,
    output_path: str,
    *,
    max_bytes: int = _MAX_VIDEO_DOWNLOAD_BYTES,
    expect_mp4: bool = False,
) -> None:
    target = url
    for _ in range(6):
        _validate_download_url(target)
        headers = _auth_headers() if _is_api_url(target) else None
        resp = await client.get(target, headers=headers, follow_redirects=False)
        status = getattr(resp, "status_code", 200)
        resp_headers = getattr(resp, "headers", {}) or {}
        if status in _REDIRECT_STATUSES:
            location = resp_headers.get("location") or resp_headers.get("Location")
            if not location:
                raise RuntimeError(f"WanYou download redirect missing location for {target}")
            target = urljoin(target, location)
            continue
        resp.raise_for_status()
        content = resp.content
        if len(content) > max_bytes:
            raise RuntimeError(f"WanYou download exceeded {max_bytes} byte limit")
        if expect_mp4 and not _looks_like_mp4(content[:12]):
            raise RuntimeError(f"WanYou download is not an MP4 file: {target}")
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        part_path = output_path + ".part"
        try:
            with open(part_path, "wb") as f:
                f.write(content)
            os.replace(part_path, output_path)
        finally:
            if os.path.exists(part_path):
                os.remove(part_path)
        return
    raise RuntimeError(f"WanYou download exceeded redirect limit for {url}")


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
    model_id = model or getattr(cfg, "wanyou_image_model", "") or DEFAULT_IMAGE_MODEL
    full_prompt = f"{prompt}, {positive_suffix.strip()}" if positive_suffix else prompt
    if negative_prompt:
        log.info("[WanYou] negative_prompt is ignored by %s image schema", model_id)
    resolved_size = _aspect_ratio_to_size(aspect_ratio, size)

    async with httpx.AsyncClient(timeout=timeout_sec) as client:
        if character_ref_path and os.path.isfile(character_ref_path):
            mime_type = mimetypes.guess_type(character_ref_path)[0] or "image/png"
            filename = os.path.basename(character_ref_path) or "reference.png"
            with open(character_ref_path, "rb") as ref_file:
                ref_bytes = ref_file.read()
            resp = await client.post(
                f"{_base_url()}/images/edits",
                headers=_auth_headers(),
                data={
                    "model": model_id,
                    "prompt": full_prompt,
                    "size": resolved_size,
                    "n": "1",
                },
                files=[("image[]", (filename, ref_bytes, mime_type))],
            )
        else:
            if character_ref_path:
                log.info("[WanYou] character_ref_path %s does not exist, falling back to T2I", character_ref_path)
            resp = await client.post(
                f"{_base_url()}/images/generations",
                headers=_json_headers(),
                json={
                    "model": model_id,
                    "prompt": full_prompt,
                    "size": resolved_size,
                    "n": 1,
                    "response_format": "url",
                },
            )
        resp.raise_for_status()
        body = resp.json()
        items = body.get("data") if isinstance(body, dict) else None
        first = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else None
        if not first:
            raise RuntimeError("WanYou image generation returned no data entry")

        cost_usd = _extract_cost_usd(body)
        b64_data = first.get("b64_json")
        image_url = first.get("url")
        if isinstance(b64_data, str) and b64_data:
            try:
                raw = base64.b64decode(b64_data, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise RuntimeError("WanYou image generation returned invalid base64 image data") from exc
            os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
            part_path = output_path + ".part"
            try:
                with open(part_path, "wb") as f:
                    f.write(raw)
                os.replace(part_path, output_path)
            finally:
                if os.path.exists(part_path):
                    os.remove(part_path)
            return ImageResult(url=image_url or output_path, local_path=output_path, model=model_id, cost_usd=cost_usd)

        if isinstance(image_url, str) and image_url:
            await _download(client, image_url, output_path, max_bytes=_MAX_IMAGE_DOWNLOAD_BYTES)
            return ImageResult(url=image_url, local_path=output_path, model=model_id, cost_usd=cost_usd)

        raise RuntimeError("WanYou image generation returned neither url nor b64_json")


def _receipt_path(output_path: str) -> str:
    return f"{output_path}.wanyou.json"


def _request_fingerprint(
    *,
    model_id: str,
    prompt: str,
    duration: int,
    resolution: str,
    aspect_ratio: str,
    generate_audio: bool,
    image_paths: list[str],
) -> str:
    canonical = json.dumps(
        {
            "model": model_id,
            "prompt": prompt,
            "duration": duration,
            "resolution": resolution,
            "aspect_ratio": aspect_ratio,
            "generate_audio": generate_audio,
            "image_paths": [os.path.abspath(p) for p in image_paths],
        },
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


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
    if not isinstance(task_id, str) or not task_id:
        return None
    return data


def _write_receipt(receipt_path: str, record: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(receipt_path) or ".", exist_ok=True)
    tmp_path = f"{receipt_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2)
    os.replace(tmp_path, receipt_path)


def _validate_video_duration(model_id: str, duration_sec: int | float | None) -> int:
    try:
        duration = int(duration_sec if duration_sec is not None else 5)
    except (TypeError, ValueError) as exc:
        raise ProviderSpecError(f"Invalid duration_sec={duration_sec!r} for WanYou model {model_id}") from exc
    if _is_seedance25_model(model_id) or model_id.strip().lower().startswith(("seedance-2.0", "sd2.0-")):
        if duration < 4 or duration > 15:
            raise ProviderSpecError(
                f"WanYou model {model_id} supports duration 4..15s, got {duration}s"
            )
    elif duration < 1 or duration > 30:
        raise ProviderSpecError(
            f"WanYou model {model_id} supports duration 1..30s, got {duration}s"
        )
    return duration


def _build_video_request(
    *,
    model_id: str,
    prompt: str,
    duration: int,
    aspect_ratio: str,
    resolution: str,
    generate_audio: bool,
    image_paths: list[str],
) -> tuple[str, dict[str, Any]]:
    base = _base_url()
    if _is_seedance25_model(model_id):
        if not image_paths:
            raise ProviderSpecError(
                f"WanYou model {model_id} requires at least one reference image"
            )
        assets = [
            {"category": "image", "data_base64": _encode_file_base64(p)}
            for p in image_paths
        ]
        payload: dict[str, Any] = {
            "model": model_id,
            "prompt": _ensure_at_image_prompt(prompt, len(assets)),
            "duration": duration,
            "size": aspect_ratio or "9:16",
            "assets": assets,
        }
        return f"{base}/videos", payload

    if _is_protocol_b_model(model_id):
        payload = {
            "model": model_id,
            "prompt": prompt,
            "duration_seconds": duration,
            "aspect_ratio": aspect_ratio or "9:16",
            "resolution": resolution,
        }
        if image_paths:
            payload["first_frame"] = _encode_file_data_url(image_paths[0])
            if len(image_paths) > 1:
                payload["reference_images"] = [_encode_file_data_url(p) for p in image_paths[1:]]
        return f"{base}/videos/generations", payload

    if _is_minimax_h3_model(model_id):
        payload = {
            "model": model_id,
            "prompt": prompt,
            "seconds": duration,
            "aspect_ratio": aspect_ratio or "9:16",
            "resolution": resolution,
            "generate_audio": generate_audio,
        }
        if image_paths:
            payload["first_frame"] = _encode_file_data_url(image_paths[0])
            if len(image_paths) > 1:
                payload["reference_images"] = [_encode_file_data_url(p) for p in image_paths[1:]]
        return f"{base}/videos", payload

    # Standard /v1/videos protocol: seedance-2.0*, sd2.0-*, wan3.0-*, etc.
    payload = {
        "model": model_id,
        "prompt": prompt,
        "duration": duration,
        "aspect_ratio": aspect_ratio or "9:16",
        "resolution": resolution,
    }
    if image_paths:
        payload["first_frame"] = _encode_file_data_url(image_paths[0])
        if len(image_paths) > 1:
            payload["reference_images"] = [_encode_file_data_url(p) for p in image_paths[1:]]
    return f"{base}/videos", payload


async def _poll_video(
    client: httpx.AsyncClient,
    task_id: str,
    poll_url: str,
    *,
    timeout_sec: int,
    poll_interval_sec: float,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout_sec
    while True:
        headers = _auth_headers() if _is_api_url(poll_url) else None
        resp = await client.get(poll_url, headers=headers)
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        status = str(data.get("status", "")).lower()
        if status in {"completed", "succeeded", "success"}:
            return data
        if status in _TERMINAL_FAILURE_STATUSES:
            err = data.get("error")
            if isinstance(err, dict):
                msg = err.get("message") or err.get("code") or status
            else:
                msg = err or data.get("message") or status
            raise RuntimeError(f"WanYou video generation {status}: {msg}")
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(f"WanYou video generation timed out for task {task_id}")
        await asyncio.sleep(poll_interval_sec)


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
) -> VideoResult:
    cfg = get_settings()
    model_id = model or getattr(cfg, "wanyou_video_model", "") or DEFAULT_VIDEO_MODEL
    resolution = getattr(cfg, "wanyou_video_resolution", "") or DEFAULT_VIDEO_RESOLUTION
    generate_audio = bool(getattr(cfg, "wanyou_video_generate_audio", False))
    poll_timeout = int(timeout_sec or getattr(cfg, "wanyou_poll_timeout_sec", 900) or 900)
    poll_interval = float(getattr(cfg, "wanyou_poll_interval_sec", 5.0) or 5.0)

    if camera_control:
        log.info("[WanYou] camera_control is ignored by %s video schema", model_id)
    if quality and str(quality).strip().lower() not in {"standard", "pro", "quality", "high"}:
        log.info("[WanYou] quality=%s ignored by %s video schema", quality, model_id)

    all_images: list[str] = []
    if image_path:
        if not os.path.isfile(image_path):
            raise FileNotFoundError(f"WanYou start frame not found: {image_path}")
        all_images.append(image_path)
    extra_refs = list(ref_image_paths or [])
    if character_ref_path and character_ref_path not in extra_refs:
        extra_refs.insert(0, character_ref_path)
    for ref in extra_refs:
        if ref and os.path.isfile(ref) and ref not in all_images:
            all_images.append(ref)

    validated_duration = _validate_video_duration(model_id, duration_sec)
    create_url, payload = _build_video_request(
        model_id=model_id,
        prompt=prompt,
        duration=validated_duration,
        aspect_ratio=aspect_ratio,
        resolution=resolution,
        generate_audio=generate_audio,
        image_paths=all_images,
    )

    fingerprint = _request_fingerprint(
        model_id=model_id,
        prompt=prompt,
        duration=validated_duration,
        resolution=resolution,
        aspect_ratio=aspect_ratio,
        generate_audio=generate_audio,
        image_paths=all_images,
    )
    receipt_path = _receipt_path(output_path)
    existing_receipt = _load_resumable_receipt(receipt_path, fingerprint)

    async with httpx.AsyncClient(timeout=poll_timeout) as client:
        if resume_task_id:
            task_id = resume_task_id
            poll_url = f"{_base_url()}/videos/{task_id}"
            receipt = {
                "provider": "wanyou",
                "model": model_id,
                "task_id": task_id,
                "poll_url": poll_url,
                "request_fingerprint": fingerprint,
                "status": "submitted",
            }
            _write_receipt(receipt_path, receipt)
        elif existing_receipt is not None:
            task_id = existing_receipt["task_id"]
            saved_poll = existing_receipt.get("poll_url")
            poll_url = (
                saved_poll
                if isinstance(saved_poll, str) and saved_poll and _is_api_url(saved_poll)
                else f"{_base_url()}/videos/{task_id}"
            )
            receipt = existing_receipt
            log.info("[WanYou] resuming existing video task_id=%s", task_id)
        else:
            resp = await client.post(create_url, headers=_json_headers(), json=payload)
            resp.raise_for_status()
            created = resp.json()
            created_data = created.get("data") if isinstance(created.get("data"), dict) else created
            task_id = created_data.get("id") or created_data.get("task_id")
            if not isinstance(task_id, str) or not task_id:
                raise RuntimeError("WanYou video generation returned no task id")
            poll_url = f"{_base_url()}/videos/{task_id}"
            receipt = {
                "provider": "wanyou",
                "model": model_id,
                "task_id": task_id,
                "poll_url": poll_url,
                "request_fingerprint": fingerprint,
                "status": "submitted",
            }
            _write_receipt(receipt_path, receipt)

        try:
            result = await _poll_video(
                client,
                task_id,
                poll_url,
                timeout_sec=poll_timeout,
                poll_interval_sec=poll_interval,
            )
            download_url = _extract_video_download_url(result, task_id)
            await _download(
                client,
                download_url,
                output_path,
                max_bytes=_MAX_VIDEO_DOWNLOAD_BYTES,
                expect_mp4=True,
            )
        except Exception as exc:
            receipt["last_error"] = str(exc)
            _write_receipt(receipt_path, receipt)
            raise ProviderPendingError(f"WanYou task_id={task_id} pending after error: {exc}") from exc

        cost_usd = _extract_cost_usd(result)
        usd_cny_rate = float(getattr(cfg, "usd_cny_rate", 7.2) or 7.2)
        cost_cny = round(cost_usd * usd_cny_rate, 4) if cost_usd is not None else 0.0
        duration_out = float(result.get("duration") or result.get("seconds") or validated_duration)
        receipt["status"] = "completed"
        if cost_usd is not None:
            receipt["cost_usd"] = cost_usd
        _write_receipt(receipt_path, receipt)

    actual_model = str(result.get("model") or model_id)
    usage = dict(result.get("usage")) if isinstance(result.get("usage"), dict) else {}
    return VideoResult(
        url=download_url,
        local_path=output_path,
        duration_sec=duration_out,
        task_id=task_id,
        model=actual_model,
        cost_usd=cost_usd,
        cost_cny=cost_cny,
        cost_is_estimate=(cost_usd is None),
        ref_images_used=max(0, len(all_images) - 1),
        usage=usage,
        actual_spec={
            "model": actual_model,
            "duration_sec": duration_out,
            "resolution": resolution,
            "aspect_ratio": aspect_ratio,
        },
    )


class WanyouImageProvider(ImageProvider):
    """WanYou (lxmone.xyz) implementation of the L3 ImageProvider interface."""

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
        character_ref_path: str | None = None,
    ) -> ImageResult:
        target = output_path or os.path.join(
            self.output_dir or tempfile.gettempdir(),
            f"wanyou_img_{uuid.uuid4().hex}.png",
        )
        return await text_to_image(
            prompt=prompt,
            output_path=target,
            negative_prompt=negative_prompt,
            aspect_ratio=aspect_ratio,
            size=size,
            model=self.model,
            character_ref_path=character_ref_path,
        )


class WanyouVideoProvider(VideoProvider):
    """WanYou (lxmone.xyz) implementation of the L3 VideoProvider interface."""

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
        ref_image_paths: list[str] | None = None,
    ) -> VideoResult:
        target = output_path or os.path.join(
            self.output_dir or tempfile.gettempdir(),
            f"wanyou_vid_{uuid.uuid4().hex}.mp4",
        )
        return await image_to_video(
            image_path=image_path,
            prompt=prompt,
            output_path=target,
            duration_sec=duration_sec,
            aspect_ratio=aspect_ratio,
            quality=model_name,
            model=self.model,
            ref_image_paths=ref_image_paths,
        )
