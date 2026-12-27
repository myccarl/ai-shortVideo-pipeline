"""Web workbench: effect templates and the quick clips made with them (services/effects)."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from api.ecom_api import EcomImage, _decode
from api.web_api import _provider_dict, require_web_auth, require_web_auth_with_query, stream_file_response
from layers.L3_visual.providers import registry
from services.accounts.usage import QuotaExceeded
from services.ecom.library import LibraryNotFound
from services.effects import jobs, templates
from services.generation.fakes import is_fake_pipeline_enabled

router = APIRouter(prefix="/api/v1/web/effects", tags=["effects"])


class CreateEffectRequest(BaseModel):
    template_id: str = Field(..., max_length=40)
    provider: str = Field(..., max_length=40)
    duration_sec: int
    aspect_ratio: Literal["9:16", "1:1", "16:9"] = "9:16"
    note: str = Field(default="", max_length=jobs.MAX_NOTE)
    images: list[EcomImage] = Field(..., min_length=1, max_length=2)
    agreed_cny: float = Field(..., ge=0)  # the price shown on the button the user pressed


class RetryRequest(BaseModel):
    agreed_cny: float = Field(..., ge=0)


async def _call(work):
    try:
        return await work
    except LibraryNotFound:
        raise HTTPException(status_code=404, detail="作品不存在") from None
    except QuotaExceeded as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except jobs.EffectError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _found(fn, *args):
    try:
        return fn(*args)
    except LibraryNotFound:
        raise HTTPException(status_code=404, detail="作品不存在") from None
    except jobs.EffectError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/templates", dependencies=[Depends(require_web_auth)])
async def list_templates() -> dict[str, Any]:
    fake = is_fake_pipeline_enabled()
    providers = [
        {k: d.get(k) for k in ("name", "label", "available", "price_verified", "native_audio")}
        | {"two_images": caps.end_frame, "prices": prices}
        for caps in registry.list_providers(include_fake=fake)
        if (prices := jobs.prices(caps.name)) and (d := _provider_dict(caps.name))
    ]
    return {
        "categories": templates.categories(),
        "templates": [t.public() for t in templates.listing()],
        "providers": providers,
        "default_provider": registry.default_provider_name(),
        "fake_mode": fake,
    }


@router.get("/jobs", dependencies=[Depends(require_web_auth)])
async def list_jobs(limit: int = Query(60, ge=1, le=200)) -> dict[str, Any]:
    return {"jobs": jobs.listing(limit)}


@router.post("/jobs", status_code=201, dependencies=[Depends(require_web_auth)])
async def create_job(body: CreateEffectRequest) -> dict[str, Any]:
    return await _call(jobs.create(
        template_id=body.template_id, provider=body.provider, duration=body.duration_sec, aspect=body.aspect_ratio,
        note=body.note, images=_decode(body.images), agreed_cny=body.agreed_cny,
    ))


@router.get("/jobs/{job_id}", dependencies=[Depends(require_web_auth)])
async def get_job(job_id: str) -> dict[str, Any]:
    return _found(jobs.get, job_id)


@router.post("/jobs/{job_id}/retry", dependencies=[Depends(require_web_auth)])
async def retry_job(job_id: str, body: RetryRequest) -> dict[str, Any]:
    return await _call(jobs.retry(job_id, body.agreed_cny))


@router.delete("/jobs/{job_id}", status_code=204, dependencies=[Depends(require_web_auth)])
async def delete_job(job_id: str) -> None:
    _found(jobs.delete, job_id)


@router.get("/jobs/{job_id}/images/{index}", dependencies=[Depends(require_web_auth_with_query)])
async def get_image(job_id: str, index: int, request: Request) -> StreamingResponse:
    path = _found(jobs.image_path, job_id, index)
    if path is None:
        raise HTTPException(status_code=404, detail="图片不存在")
    return stream_file_response(path, request, media_type="image/jpeg")


@router.get("/jobs/{job_id}/video", dependencies=[Depends(require_web_auth_with_query)])
async def get_video(job_id: str, request: Request, download: bool = Query(False)) -> StreamingResponse:
    path = _found(jobs.video_path, job_id)
    if path is None:
        raise HTTPException(status_code=404, detail="视频还没生成")
    name = f"{jobs.get(job_id)['title']}.mp4" if download else None
    return stream_file_response(path, request, media_type="video/mp4", download_name=name)
