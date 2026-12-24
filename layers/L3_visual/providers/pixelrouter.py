"""Opt-in storyboard generation through the Pixel Router jobs API."""

import asyncio
import hashlib
import json
import logging
import math
import mimetypes
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

import httpx

from config.settings import get_settings

from .base import ImageResult, ProviderSpecError
from .image_backends import ImageBackend
from .safe_download import safe_download

_API = "https://pixelrouter.ai/v1"


def _save(path, receipt, *, create=False):
    # Flush before publishing. A concurrent first writer must never replace a
    # request key that another worker could already have submitted.
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            json.dump(receipt, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            if create:
                os.link(staged, path)
            else:
                staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


async def _run(client, key, body, limit, *, receipt=None, path=None):
    if (
        not key
        or not key.startswith("pr_live_")
        or not math.isfinite(limit)
        or limit <= 0
    ):
        raise ValueError("Set a live Pixel Router key and positive USD cap")
    if receipt is None:
        receipt = {"token": str(uuid.uuid4()), "id": None}
    token = receipt["token"]
    headers = {"Authorization": "Bearer " + key}
    job_id = receipt["id"]
    deadline = time.monotonic() + 1800
    try:
        if job_id is None:
            response = await client.post(
                _API + "/generations",
                json={**body, "max_cost": limit},
                headers={**headers, "Idempotency-Key": token},
            )
        else:
            if not re.fullmatch(r"live_[0-9a-f-]{36}", job_id):
                raise ValueError()
            response = await client.get(
                _API + "/generations/" + job_id, headers=headers
            )
        while True:
            response.raise_for_status()
            job = response.json()
            if not job_id:
                job_id = job["id"]
                if not re.fullmatch(r"live_[0-9a-f-]{36}", job_id):
                    job_id = None
                    raise ValueError()
            if job["id"] != job_id or job["sandbox"] is not False:
                raise ValueError()
            if path is not None and receipt["id"] is None:
                receipt["id"] = job_id
                _save(path, receipt)
            if job["status"] == "completed":
                if not (
                    0 <= job["cost_usd"] <= limit
                    and job["output"].startswith("https://")
                    and job["type"] == body["type"]
                    and job["model"]
                    and body["model"] in ("auto", job["model"])
                ):
                    raise ValueError()
                return job
            if job["status"] not in ("unknown", "pending"):
                raise ValueError()
            wait = max(
                1,
                int(
                    response.headers.get("Retry-After")
                    or job.get("retry_after_seconds")
                    or 5
                ),
            )
            if time.monotonic() + wait >= deadline:
                raise TimeoutError()
            await asyncio.sleep(wait)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            response = await client.get(
                _API + "/generations/" + job_id,
                headers=headers,
                timeout=min(60, remaining),
            )
    except (
        httpx.HTTPError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        OSError,
        OverflowError,
    ):
        raise RuntimeError(
            f"Check Pixel Router activity before retrying. Job {job_id}, request {token}"
        ) from None


def _reference(path):
    mime = mimetypes.guess_type(str(path))[0]
    if mime not in ("image/png", "image/jpeg", "image/webp"):
        raise ValueError("Expected a PNG, JPEG or WebP reference")
    with open(path, "rb") as source:
        data = source.read(8388609)
    if len(data) > 8388608:
        raise ValueError("Image references must be at most 8 MiB")
    return mime, data


async def _upload(client, key, reference):
    mime, data = reference
    response = await client.post(
        _API + "/uploads",
        content=data,
        headers={"Authorization": "Bearer " + key, "Content-Type": mime},
    )
    response.raise_for_status()
    return response.json()["url"]


IMAGE_BACKEND = ImageBackend(
    name="pixelrouter", module=__name__, model_setting="pixelrouter_image_model",
    edits=lambda cfg: bool(cfg.pixelrouter_upload_references),
)


async def text_to_image(
    prompt,
    output_path,
    *,
    negative_prompt="",
    aspect_ratio="9:16",
    model="",
    character_ref_path=None,
    positive_suffix="",
    timeout_sec=300,
):
    cfg = get_settings()
    if negative_prompt:
        logging.getLogger(__name__).info("Pixel Router omits separate negative prompts")
    body = {
        "type": "image",
        "model": model or cfg.pixelrouter_image_model,
        "prompt": f"{prompt}, {positive_suffix}" if positive_suffix else prompt,
        "aspect_ratio": aspect_ratio,
    }
    key = cfg.pixelrouter_api_key
    limit = cfg.pixelrouter_max_usd
    if (
        not key
        or not key.startswith("pr_live_")
        or not math.isfinite(limit)
        or limit <= 0
    ):
        raise ValueError("Set a live Pixel Router key and positive USD cap")
    if character_ref_path and not cfg.pixelrouter_upload_references:
        raise ProviderSpecError(
            "Enable PIXELROUTER_UPLOAD_REFERENCES to share a temporary character image"
        )
    reference = _reference(character_ref_path) if character_ref_path else None
    identity = [body, limit, key]
    if reference:
        identity.extend([reference[0], hashlib.sha256(reference[1]).hexdigest()])
    fingerprint = hashlib.sha256(
        json.dumps(identity, sort_keys=True).encode()
    ).hexdigest()
    path = Path(str(output_path) + ".pixelrouter.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=timeout_sec, follow_redirects=False) as client:
        try:
            receipt = json.loads(path.read_text())
        except FileNotFoundError:
            receipt = {
                "fingerprint": fingerprint,
                "token": str(uuid.uuid4()),
                "id": None,
            }
            if reference:
                receipt["reference"] = await _upload(client, key, reference)
            _save(path, receipt, create=True)
        if receipt["fingerprint"] != fingerprint:
            raise RuntimeError(
                "Pending Pixel Router request differs. Check activity or choose a new output path."
            )
        if reference:
            body["reference_images"] = [receipt["reference"]]
        job = await _run(client, key, body, limit, receipt=receipt, path=path)
        try:
            await safe_download(job["output"], output_path, kind="image", client=client)
        except (httpx.HTTPError, OSError, RuntimeError, ValueError):
            raise RuntimeError(
                f"Recover Pixel Router job {job['id']} before retrying"
            ) from None
        path.unlink(missing_ok=True)
    return ImageResult(
        url=job["output"],
        local_path=output_path,
        model=job["model"],
        cost_usd=job["cost_usd"],
    )
