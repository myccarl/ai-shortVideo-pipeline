"""Opt-in loopling backend for L3 image-to-video (``VISUAL_VIDEO_PROVIDER=loopling``).

One ``LOOPLING_API_KEY`` covers several video models behind one submit-and-poll API:

- ``GET /v1/models``: the models on sale with their resolutions and prices.
- ``POST /v1/files``: uploads the first frame and answers a ``file_...`` id.
- ``POST /v1/video/generations``: submits with an ``Idempotency-Key``.
- ``GET /v1/video/generations/{id}``: polled until the clip is done; the answer then
  carries a signed link to it.

The receipt is written before the submit, with the request and its key, so an order nobody answered is an open
job like any other. It goes by ``order-<key>`` until loopling names it, and the next run sends the same request
under the same key, which brings the first clip instead of a second one. What each outcome means for the next
run and for the budget: "loopling receipts" in ``docs/adding-a-visual-backend.md``.

API: https://loopling.ai/developers/docs/create-video-generation
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from config.settings import get_settings
from layers.L3_visual.providers.base import (
    ProviderNotOrderedError,
    ProviderSpecError,
    ProviderTaskFailedError,
    VideoResult,
    failure_text,
)
from layers.L3_visual.providers.safe_download import safe_download
from layers.L3_visual.providers.task_receipt import PaidTask, paid_task, read_task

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
_BY_HAND = 'settle it by hand ("loopling receipts" in docs/adding-a-visual-backend.md)'


class _Failed(ProviderTaskFailedError):
    """The generation ended without a clip to collect. The API itself says whether the same request can succeed."""

    transient = False


def _api_key() -> str:
    return get_settings().loopling_api_key.strip()


def _key_mark() -> str:
    """Shows that the API key was changed since an order, without keeping the key."""
    return hashlib.sha256(_api_key().encode()).hexdigest()[:16]


def _generation_id(receipt: dict[str, Any]) -> str:
    """The clip's id at loopling. Empty until an order is confirmed."""
    task_id = receipt.get("task_id", "")
    return receipt.get("generation_id") or ("" if task_id.startswith("order-") else task_id)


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
    auth = {"Authorization": f"Bearer {_api_key()}"}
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
        raise RuntimeError(f"model list unavailable ({_reason(status, body)})")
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
        raise RuntimeError(f"model {model} is not available at {resolution} right now")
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
        raise RuntimeError(f"first frame upload failed ({_reason(status, body)})")
    return str(file_id)


async def _place(
    client: httpx.AsyncClient, payload: dict[str, Any], image_path: str, task: PaidTask, known_as: str | None,
) -> None:
    """Write a new order into the receipt. From here on a run can finish it, but not place another."""
    earlier = read_task(task.path, "loopling", missing_ok=True)
    if "order" in earlier and not _generation_id(earlier):
        # A spec error, so that no other model is asked either: the earlier clip may exist and be charged.
        raise ProviderSpecError(
            f"loopling has not confirmed {earlier['task_id']}, an earlier order for this clip, so nothing was ordered "
            f"now. Undo the change and run again to finish that order, or {_BY_HAND}"
        )
    await _check_model(client, payload["model"], payload["resolution"])
    frame = Path(image_path).read_bytes()
    frame_id = await _upload_frame(client, os.path.basename(image_path), frame)
    key = str(uuid.uuid4())
    order = PaidTask(task.path, {
        **task.receipt,
        "model": payload["model"],
        "generate_audio": payload["generate_audio"],
        "idempotency_key": key,
        "order": {"body": {**payload, "first_frame_url": frame_id}, "api_key_sha256": _key_mark()},
        **({"earlier": earlier} if earlier else {}),
    })
    try:
        order.accepted(known_as or f"order-{key}", [hashlib.sha256(frame).hexdigest()])
    except OSError:
        Path(f"{task.path}.tmp").unlink(missing_ok=True)  # it would read as the trace of a lost job
        raise
    task.receipt = order.receipt


def _confirm(task: PaidTask, generation_id: str, known_as: str | None) -> None:
    """loopling has the order. A caller that already knows it by ``known_as`` goes on asking for it by that name."""
    del task.receipt["order"]
    if task.receipt.get("earlier", {}).get("status") != "submitted":
        task.receipt.pop("earlier", None)  # only a job that is still out needs its receipt kept
    task.receipt["generation_id"] = generation_id
    task.accepted(known_as or generation_id, task.receipt["submitted_images"])


def _withdraw(task: PaidTask) -> None:
    """Nothing was ordered after all: leave behind what stood there before."""
    if "earlier" in task.receipt:
        PaidTask(task.path, task.receipt["earlier"]).save()
    else:
        task.path.unlink()
    task.receipt = {}


async def _submit(client: httpx.AsyncClient, task: PaidTask, known_as: str | None, *, repeated: bool) -> None:
    """Send the order until loopling answers with an id or a refusal: always the same body under the same key."""
    order, key = task.receipt["order"], task.receipt["idempotency_key"]
    if order["api_key_sha256"] != _key_mark():
        raise RuntimeError(
            "it was ordered with another LOOPLING_API_KEY, and under this one it would be a second order. "
            f"Put that key back and run again, or {_BY_HAND}"
        )
    for pause in (*_SUBMIT_PAUSES_SEC, 0):
        status, body = await _call(
            client, "POST", "/video/generations", json=order["body"], headers={"Idempotency-Key": key})
        if status in (200, 202) and body.get("id"):
            _confirm(task, str(body["id"]), known_as)
            return
        reason = _reason(status, body)
        if _refused(status, body):
            if repeated:
                break  # refusing a repeat does not say what became of the first one
            _withdraw(task)
            error = ProviderSpecError if status == 400 else ProviderNotOrderedError
            raise error(f"loopling refused the request, nothing was charged: {reason}")
        repeated = True
        await asyncio.sleep(pause)
    raise RuntimeError(
        f"loopling did not confirm the order ({reason}). Run again to finish this same order, without a second "
        f"clip, or {_BY_HAND}"
    )


def _seconds_allowed(generation: dict[str, Any]) -> float:
    """loopling's own limit, taken from two of its times so that a wrong local clock does no harm."""
    try:
        created, deadline = (datetime.fromisoformat(generation[k]) for k in ("created_at", "deadline_at"))
        return (deadline - created).total_seconds() + _DEADLINE_GRACE_SEC
    except (KeyError, TypeError, ValueError):
        return _MAX_WAIT_SEC


async def _wait(client: httpx.AsyncClient, task: PaidTask) -> dict[str, Any]:
    clock, name = asyncio.get_running_loop().time, _generation_id(task.receipt)
    started, allowed, interval = clock(), _MAX_WAIT_SEC, _POLL_INTERVAL_SEC
    while True:
        status, body = await _call(client, "GET", f"/video/generations/{quote(name, safe='')}")
        if status == 200 and body.get("status"):
            state = body["status"]
            if state in ("succeeded", "failed", "cancelled"):
                task.receipt["actual_cost_cny"] = _charged_cny(body)
            if state in ("failed", "cancelled"):
                error = body.get("error") if isinstance(body.get("error"), dict) else {}
                reason = failure_text(error, "no reason given")[:500]
                failed = _Failed(f"loopling generation {name} {state}: {reason}", task.id)
                failed.transient = error.get("retryable") is True
                raise failed
            if body.get("result_expired"):
                raise _Failed(f"loopling generation {name} was deleted from the account", task.id)
            if state == "succeeded":
                return body
            # The deadline may move later while a clip renders, so every answer is read for it.
            allowed = _seconds_allowed(body)
            interval = max(_POLL_INTERVAL_SEC, float(body.get("estimated_seconds") or 0) / 10)
        elif 400 <= status < 500 and status not in (408, 429):
            # A changed key gets 401 or 404 for a generation that may be done and paid: that is no failure of it.
            hint = "; LOOPLING_API_KEY must be of the account that ordered it" if status in (401, 404) else ""
            raise RuntimeError(f"{name}: {_reason(status, body)}{hint}")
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
    # Without the model, resolution and sound: they are settings, and changing one must not buy the clip again.
    request = {"prompt": prompt, "aspect_ratio": aspect_ratio, "duration": duration_sec, "image": image_path}
    async with (
        httpx.AsyncClient(timeout=60) as client,
        paid_task("loopling", output_path, request, existing_task) as task,
    ):
        if not _api_key():
            raise ProviderNotOrderedError("LOOPLING_API_KEY is required for loopling video generation")
        if not _generation_id(task.receipt):
            repeated = "order" in task.receipt  # an earlier run may have sent it
            if not repeated:
                if ref_image_paths:
                    raise ProviderSpecError("loopling takes the first frame only here, no extra reference images")
                if duration_sec not in DURATIONS:
                    raise ProviderSpecError(
                        f"loopling clips run {DURATIONS[0]}..{DURATIONS[-1]}s here, got {duration_sec}s")
                try:
                    await _place(client, payload, image_path, task, existing_task)
                except ProviderSpecError:
                    raise
                except Exception as exc:
                    raise ProviderNotOrderedError(f"nothing was submitted to loopling: {exc}") from exc
            await _submit(client, task, existing_task, repeated=repeated)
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
        has_audio=task.receipt["generate_audio"],
        actual_spec={key: video.get(key) for key in ("resolution", "aspect_ratio", "duration_seconds")},
    )
