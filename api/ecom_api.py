"""Web workbench: e-commerce product videos (pipeline/ecommerce_video) from the browser."""
from __future__ import annotations

import base64
import binascii
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from api.web_api import _provider_dict, require_web_auth, require_web_auth_with_query, stream_file_response
from config.settings import get_settings
from layers.L3_visual.providers import registry as video_registry
from services.ecom import web_jobs
from services.ecom.web_jobs import EcomJobError

router = APIRouter(prefix="/api/v1/web/ecom", tags=["web-ecommerce"])


class EcomImage(BaseModel):
    filename: str = Field(..., min_length=1, max_length=200)
    data_base64: str = Field(..., min_length=10)


class CreateEcomJobRequest(BaseModel):
    title: str = Field(..., max_length=200)
    details: str = Field(default="", max_length=4000)
    price: str = Field(default="", max_length=40)
    price_note: str = Field(default="", max_length=40)
    cta: str = Field(default="", max_length=40)
    category: str = Field(default="", max_length=20)
    provider: str | None = Field(default=None, max_length=40)
    budget_cny: float | None = None
    images: list[EcomImage] = Field(default_factory=list, max_length=web_jobs.MAX_IMAGES)


def _decode(images: list[EcomImage]) -> list[tuple[str, bytes]]:
    out = []
    for img in images:
        raw = img.data_base64.split(",", 1)[-1]
        try:
            out.append((img.filename, base64.b64decode(raw, validate=True)))
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=400, detail=f"{img.filename}：图片数据不是合法的 base64")
    return out


def _job_or_404(job_id: str) -> dict[str, Any]:
    detail = web_jobs.get_job(job_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="作业不存在")
    return detail


@router.get("/options", dependencies=[Depends(require_web_auth)])
async def ecom_options() -> dict[str, Any]:
    include_fake = bool(os.getenv("WEB_FAKE_PIPELINE"))
    return {
        "video_providers": [_provider_dict(c.name) for c in video_registry.list_providers(include_fake=include_fake)],
        "default_video_provider": video_registry.default_provider_name(),
        "categories": [
            {"value": "", "label": "自动判断"},
            {"value": "apparel", "label": "服装"},
            {"value": "hard_goods", "label": "硬货（数码、家居、日用等）"},
        ],
        "default_budget_cny": float(get_settings().product_budget_cny),
        "max_budget_cny": web_jobs.HARD_BUDGET_CAP_CNY,
        "max_images": web_jobs.MAX_IMAGES,
        "fake_mode": include_fake,
    }


@router.post("/jobs", status_code=201, dependencies=[Depends(require_web_auth)])
async def create_ecom_job(body: CreateEcomJobRequest) -> dict[str, Any]:
    images = _decode(body.images)
    try:
        spec = web_jobs.validate_request(
            title=body.title,
            details=body.details,
            images=images,
            price=body.price,
            price_note=body.price_note,
            cta=body.cta,
            category=body.category,
            provider=body.provider,
            budget_cny=body.budget_cny,
        )
    except EcomJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    job_id = web_jobs.create_job(spec, images)
    web_jobs.start_job(job_id)
    return _job_or_404(job_id)


@router.get("/jobs", dependencies=[Depends(require_web_auth)])
async def list_ecom_jobs(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    return {"jobs": web_jobs.list_jobs(limit=limit)}


@router.get("/jobs/{job_id}", dependencies=[Depends(require_web_auth)])
async def get_ecom_job(job_id: str) -> dict[str, Any]:
    return _job_or_404(job_id)


@router.post("/jobs/{job_id}/resume", dependencies=[Depends(require_web_auth)])
async def resume_ecom_job(job_id: str) -> dict[str, Any]:
    _job_or_404(job_id)
    try:
        return web_jobs.resume_job(job_id)
    except EcomJobError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/jobs/{job_id}/video", dependencies=[Depends(require_web_auth_with_query)])
async def get_ecom_video(job_id: str, request: Request, download: bool = Query(False)) -> StreamingResponse:
    detail = _job_or_404(job_id)
    path = web_jobs.report_file(job_id, "video")
    if path is None:
        raise HTTPException(status_code=404, detail="成片还没生成")
    name = f"{detail['title'][:40] or job_id}.mp4" if download else None
    return stream_file_response(path, request, media_type="video/mp4", download_name=name)


@router.get("/jobs/{job_id}/cover", dependencies=[Depends(require_web_auth_with_query)])
async def get_ecom_cover(job_id: str, request: Request) -> StreamingResponse:
    _job_or_404(job_id)
    path = web_jobs.report_file(job_id, "cover")
    if path is None:
        raise HTTPException(status_code=404, detail="封面还没生成")
    return stream_file_response(path, request, media_type="image/jpeg")


_IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


@router.get("/jobs/{job_id}/images/{index}", dependencies=[Depends(require_web_auth_with_query)])
async def get_ecom_image(job_id: str, index: int, request: Request) -> StreamingResponse:
    _job_or_404(job_id)
    path = web_jobs.job_image_path(job_id, index)
    if path is None:
        raise HTTPException(status_code=404, detail="图片不存在")
    return stream_file_response(path, request, media_type=_IMAGE_TYPES.get(path.suffix.lower(), "image/jpeg"))
