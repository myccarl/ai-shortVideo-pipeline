"""Opt-in loopling backend for L3 image-to-video (``VISUAL_VIDEO_PROVIDER=loopling``).

One ``LOOPLING_API_KEY`` covers several video models behind one submit-and-poll API:

- ``GET /v1/models``: the models on sale with their resolutions and prices.
- ``POST /v1/files``: uploads the first frame and answers a ``file_...`` id.
- ``POST /v1/video/generations``: submits with an ``Idempotency-Key``.
- ``GET /v1/video/generations/{id}``: polled until the clip is done; the answer then
  carries a signed link to it.

The order is saved beside the receipt before the submit, its key included. When nobody answered, a
rerun repeats the same request with the same key and gets the first clip instead of a second one. From
the generation id on, ``paid_task`` keeps the job like every other backend's.

Docs: https://loopling.ai/developers/docs/create-video-generation
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from config.settings import get_settings
from layers.L3_visual.providers.base import (
    ProviderPendingError,
    ProviderSpecError,
    ProviderTaskFailedError,
    VideoResult,
    failure_text,
)
from layers.L3_visual.providers.safe_download import safe_download
from layers.L3_visual.providers.task_receipt import PaidTask, paid_task

# Not a setting, so the API key is never sent to another host.
API_URL = "https://loopling.ai/v1"
DEFAULT_VIDEO_MODEL = "seedance-2.0-mini"
# Lengths every image-to-video model on loopling takes.
DURATIONS = tuple(range(4, 16))

# Between repeats of a submit nobody answered: about a minute in all.
_SUBMIT_PAUSES_SEC = (2, 4, 8, 16, 32)
_POLL_INTERVAL_SEC = 5.0
_DEADLINE_GRACE_SEC = 60.0
# Only when an answer names no deadline of its own.
_MAX_WAIT_SEC = 6 * 3600.0
_USAGE_URL = "https://loopling.ai/developers/usage"
_ORDER_FIELDS = ("request_fingerprint", "model", "first_frame_url", "submitted_images", "idempotency_key")


class _Failed(ProviderTaskFailedError):
    """The generation ended without a clip to collect. The API itself says whether the same request can succeed."""

    transient = False


def _charged_cny(generation: dict[str, Any]) -> float | None:
    """What loopling says the generation cost, 0 for one that failed. None: the answer does not say."""
    charged = generation.get("usd_payg_charged")
    if isinstance(charged, bool) or not isinstance(charged, (int, float)):
        return None
    return round(charged * float(get_settings().usd_cny_rate), 4)


async def _call(
    client: httpx.AsyncClient, method: str, path: str, *, headers: dict[str, str] | None = None, **kwargs: Any
) -> tuple[int, dict[str, Any]]:
    """Return the HTTP status and JSON object, or status 0 when no answer arrived."""
    auth = {"Authorization": f"Bearer {get_settings().loopling_api_key.strip()}"}
    try:
        resp = await client.request(method, API_URL + path, headers={**auth, **(headers or {})}, **kwargs)
    except httpx.HTTPError:
        return 0, {}
    try:
        body = resp.json()
    except ValueError:
        body = None
    return resp.status_code, body if isinstance(body, dict) else {}


def _reason(status: int, body: dict[str, Any]) -> str:
    error = body.get("error")
    error = error if isinstance(error, dict) else {}
    words = [f"HTTP {status}" if status else "no answer", error.get("code"), error.get("message")]
    return " ".join(str(word) for word in words if word)[:500]


def _refused(status: int, body: dict[str, Any]) -> bool:
    """An error in loopling's own format is final and costs nothing, except 409 and 500.

    Those two, a gateway's error page and a lost connection leave the outcome open.
    """
    error = body.get("error")
    return (
        isinstance(error, dict)
        and bool(error.get("type") and error.get("message"))
        and status not in (409, 500)
    )


async def _check_model(client: httpx.AsyncClient, model: str, resolution: str) -> None:
    """Stop before the upload when the model cannot make this clip, or costs more than reserved."""
    status, body = await _call(client, "GET", "/models")
    rows = body.get("data")
    if status != 200 or not isinstance(rows, list):
        raise RuntimeError(f"loopling model list unavailable ({_reason(status, body)}); nothing was submitted")
    on_offer = {row["id"]: row for row in rows if row["type"] == "video" and row["constraints"]["frames"]}
    row = on_offer.get(model)
    if row is None:
        raise ProviderSpecError(
            f"loopling has no image-to-video model {model!r}; LOOPLING_VIDEO_MODEL can be: {', '.join(on_offer)}"
        )
    resolutions = row["availability"]["resolutions"]
    if resolution not in resolutions:
        raise ProviderSpecError(f"loopling model {model} renders {', '.join(resolutions)}, not {resolution}")
    if not (row["available"] and resolutions[resolution]):
        raise RuntimeError(f"loopling model {model} is not available at {resolution} right now; nothing was submitted")
    listed = row["pricing"]["usd_payg_per_second"][resolution]
    reserved = float(get_settings().loopling_usd_per_sec)
    if listed > reserved:
        raise ProviderSpecError(
            f"loopling lists {model} at {resolution} for ${listed}/s, but LOOPLING_USD_PER_SEC={reserved}; "
            "raise it so that budgets reserve enough"
        )


async def _upload_frame(client: httpx.AsyncClient, name: str, frame: bytes) -> str:
    status, body = await _call(client, "POST", "/files", files={"file": (name, frame)})
    file_id = body.get("id")
    if status not in (200, 201) or not file_id:
        raise RuntimeError(f"loopling first frame upload failed ({_reason(status, body)}); nothing was submitted")
    return str(file_id)


def _order_path(task: PaidTask) -> Path:
    return Path(f"{task.path}.order")


def _open_order(task: PaidTask) -> PaidTask:
    """The order file beside the receipt: empty, or this very request from a run that got no clear answer to it."""
    order = PaidTask(_order_path(task), {})
    try:
        row = json.loads(order.path.read_bytes())
        if row["request_fingerprint"] == task.receipt["request_fingerprint"]:
            order.receipt = {key: row[key] for key in _ORDER_FIELDS}
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ProviderPendingError(
            f"loopling cannot read {order.path}, and the order in it may have been charged. "
            f"Look for the clip at {_USAGE_URL} before ordering it again"
        ) from exc
    return order


async def _submit(client: httpx.AsyncClient, payload: dict[str, Any], image_path: str, task: PaidTask) -> None:
    """Order the clip until loopling answers with an id or a refusal; repeats carry the same key and body."""
    order = _open_order(task)
    sent_before = bool(order.receipt)
    if not sent_before:
        await _check_model(client, payload["model"], payload["resolution"])
        frame = Path(image_path).read_bytes()
        order.save(
            request_fingerprint=task.receipt["request_fingerprint"],
            model=payload["model"],
            first_frame_url=await _upload_frame(client, os.path.basename(image_path), frame),
            submitted_images=[hashlib.sha256(frame).hexdigest()],
            idempotency_key=str(uuid.uuid4()),
        )
    sent = order.receipt
    for pause in (*_SUBMIT_PAUSES_SEC, 0):
        status, body = await _call(
            client,
            "POST",
            "/video/generations",
            json={**payload, "first_frame_url": sent["first_frame_url"]},
            headers={"Idempotency-Key": sent["idempotency_key"]},
        )
        if status in (200, 202) and body.get("id"):
            task.receipt.update(sent)
            task.accepted(str(body["id"]), sent["submitted_images"])
            return
        reason = _reason(status, body)
        if _refused(status, body):
            if sent_before:
                break  # refusing a repeat does not say what became of the first one
            order.path.unlink()  # nothing was ordered, so there is nothing to come back for
            error = ProviderSpecError if status == 400 else RuntimeError
            raise error(f"loopling refused the request, nothing was charged: {reason}")
        sent_before = True
        await asyncio.sleep(pause)
    raise ProviderPendingError(
        f"loopling did not confirm the submission ({reason}). Look for the clip at "
        f"{_USAGE_URL} before ordering it again; its key is in {order.path}"
    )


def _seconds_allowed(generation: dict[str, Any]) -> float:
    """loopling's own limit, taken from two of its times so that a wrong local clock does no harm."""
    try:
        created, deadline = (datetime.fromisoformat(generation[k]) for k in ("created_at", "deadline_at"))
        return (deadline - created).total_seconds() + _DEADLINE_GRACE_SEC
    except (KeyError, TypeError, ValueError):
        return _MAX_WAIT_SEC


async def _wait(client: httpx.AsyncClient, task: PaidTask) -> dict[str, Any]:
    clock = asyncio.get_running_loop().time
    started, allowed, interval = clock(), _MAX_WAIT_SEC, _POLL_INTERVAL_SEC
    while True:
        status, body = await _call(client, "GET", f"/video/generations/{quote(task.id, safe='')}")
        if status == 200 and body.get("status"):
            state = body["status"]
            if state in ("succeeded", "failed", "cancelled"):
                task.receipt["actual_cost_cny"] = _charged_cny(body)
            if state in ("failed", "cancelled"):
                error = body.get("error") if isinstance(body.get("error"), dict) else {}
                reason = failure_text(error, "no reason given")[:500]
                failed = _Failed(f"loopling generation {task.id} {state}: {reason}", task.id)
                failed.transient = error.get("retryable") is True
                raise failed
            if body.get("result_expired"):
                raise _Failed(f"loopling generation {task.id} was deleted from the account", task.id)
            if state == "succeeded":
                return body
            # The deadline may move later while a clip renders, so every answer is read for it.
            allowed = _seconds_allowed(body)
            interval = max(_POLL_INTERVAL_SEC, float(body.get("estimated_seconds") or 0) / 10)
        elif status == 404 and _refused(status, body):
            raise _Failed(f"loopling generation {task.id} is unknown to this API key", task.id)
        elif 400 <= status < 500 and status not in (408, 429):
            raise RuntimeError(_reason(status, body))
        remaining = started + allowed - clock()
        if remaining <= 0:
            raise TimeoutError("no result by its deadline")
        await asyncio.sleep(min(interval, remaining))


async def image_to_video(
    *,
    image_path: str,
    prompt: str,
    output_path: str,
    duration_sec: int = 5,
    aspect_ratio: str = "9:16",
    quality: str = "standard",  # noqa: ARG001 - LOOPLING_VIDEO_RESOLUTION decides, not quality
    ref_image_paths: list[str] | None = None,
    camera_control: dict | None = None,  # noqa: ARG001 - the registry puts the move into the prompt
    existing_task: str | None = None,
) -> VideoResult:
    cfg = get_settings()
    if not cfg.loopling_api_key.strip():
        raise RuntimeError("LOOPLING_API_KEY is required for loopling video generation")
    if ref_image_paths:
        raise ProviderSpecError("loopling takes the first frame only here, no extra reference images")
    if duration_sec not in DURATIONS:
        raise ProviderSpecError(f"loopling clips run {DURATIONS[0]}..{DURATIONS[-1]}s here, got {duration_sec}s")
    payload: dict[str, Any] = {
        "model": cfg.loopling_video_model.strip() or DEFAULT_VIDEO_MODEL,
        "prompt": prompt,
        "resolution": cfg.loopling_video_resolution,
        "aspect_ratio": aspect_ratio,
        "duration": duration_sec,
        "generate_audio": cfg.loopling_video_generate_audio,
        # Tells loopling which integration a request comes from; nothing about the user.
        "metadata": {"client": "ai-shortVideo-pipeline"},
    }
    async with (
        httpx.AsyncClient(timeout=60) as client,
        paid_task("loopling", output_path, {**payload, "image": image_path}, existing_task) as task,
    ):
        if not task.id:
            await _submit(client, payload, image_path, task)
        _order_path(task).unlink(missing_ok=True)  # it has its answer
        generation = await _wait(client, task)
        video = generation["video"]
        try:
            # A signed link: fetched without the API key.
            await safe_download(video["url"], output_path, kind="video", client=client)
        except Exception as exc:
            # httpx names the whole address in its errors; the query is what opens a signed link.
            raise RuntimeError(str(exc).split("?", 1)[0] or type(exc).__name__) from None
    cost_cny = task.receipt["actual_cost_cny"]
    return VideoResult(
        url=video["url"],
        local_path=output_path,
        duration_sec=float(video.get("duration_seconds") or duration_sec),
        task_id=task.id,
        model=task.receipt["model"],
        cost_usd=generation.get("usd_payg_charged"),
        cost_cny=cost_cny or 0.0,
        # Without a reported charge the registry fills in the estimate.
        cost_is_estimate=cost_cny is None,
        has_audio=payload["generate_audio"],
        actual_spec={key: video.get(key) for key in ("resolution", "aspect_ratio", "duration_seconds")},
    )
