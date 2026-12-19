"""Opt-in storyboard generation through the Pixel Router jobs API."""

import asyncio
import logging
import math
import mimetypes
import os
import re
import time
import uuid

import httpx

from config.settings import get_settings

from .base import ImageResult, ProviderSpecError
from .image_backends import ImageBackend
from .safe_download import safe_download

_API = "https://pixelrouter.ai/v1"


async def _run(client, key, body, limit):
    if (
        not key
        or not key.startswith("pr_live_")
        or not math.isfinite(limit)
        or limit <= 0
    ):
        raise ValueError("Set a live Pixel Router key and positive USD cap")
    token = str(uuid.uuid4())
    headers = {"Authorization": "Bearer " + key}
    job_id = None
    deadline = time.monotonic() + 1800
    try:
        response = await client.post(
            _API + "/generations",
            json={**body, "max_cost": limit},
            headers={**headers, "Idempotency-Key": token},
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
    except Exception:
        raise RuntimeError(
            f"Check Pixel Router activity before retrying. Job {job_id}, request {token}"
        ) from None


async def _upload(client, key, path):
    if not key or not key.startswith("pr_live_"):
        raise ValueError("A live Pixel Router key is required")
    mime = mimetypes.guess_type(str(path))[0]
    if mime not in ("image/png", "image/jpeg", "image/webp"):
        raise ValueError("Expected a PNG, JPEG or WebP reference")
    with open(path, "rb") as source:
        data = source.read(8388609)
    if len(data) > 8388608:
        raise ValueError("Image references must be at most 8 MiB")
    response = await client.post(
        _API + "/uploads",
        content=data,
        headers={"Authorization": "Bearer " + key, "Content-Type": mime},
    )
    response.raise_for_status()
    return response.json()["url"]


IMAGE_BACKEND = ImageBackend(
    name="pixelrouter", module=__name__, model_setting="pixelrouter_image_model"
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
    async with httpx.AsyncClient(timeout=timeout_sec, follow_redirects=False) as client:
        if character_ref_path:
            if not cfg.pixelrouter_upload_references:
                raise ProviderSpecError(
                    "Enable PIXELROUTER_UPLOAD_REFERENCES to share a temporary character image"
                )
            body["reference_images"] = [
                await _upload(client, cfg.pixelrouter_api_key, character_ref_path)
            ]
        job = await _run(client, cfg.pixelrouter_api_key, body, cfg.pixelrouter_max_usd)
        try:
            await safe_download(job["output"], output_path, kind="image", client=client)
        except Exception:
            raise RuntimeError(
                f"Recover Pixel Router job {job['id']} before retrying"
            ) from None
    return ImageResult(
        url=job["output"],
        local_path=output_path,
        model=job["model"],
        cost_usd=job["cost_usd"],
    )
