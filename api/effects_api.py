"""Web workbench: effect templates and the quick clips made with them (services/effects)."""
from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from filelock import Timeout as StoryBusy
from pydantic import BaseModel, Field

from api.ecom_api import EcomImage, _decode
from api.web_api import _provider_dict, require_web_auth, require_web_auth_with_query, stream_file_response
from layers.L3_visual.providers import registry
from services.accounts.usage import QuotaExceeded
from services.ecom.library import LibraryNotFound
from services.effects import jobs, snap_trip, stories, templates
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


# Multi-scene photo stories share web authentication and media delivery with quick effects.


class StoryPhoto(BaseModel):
    image: EcomImage
    voice: snap_trip.Voice = "en"
    mode: snap_trip.CaptionMode = "both"


class StoryEdit(BaseModel):
    revision: int
    lines: list[snap_trip.Line] = Field(min_length=11, max_length=11)
    mode: snap_trip.CaptionMode
    voice: snap_trip.Voice | None = None
    approved: bool


class StoryAction(BaseModel):
    revision: int
    action: str
    units: list[str]
    agreed_cny: float = Field(ge=0, allow_inf_nan=False)
    consent: bool


@router.get("/stories", dependencies=[Depends(require_web_auth)])
async def story_list():
    return {"jobs": stories.listing(), "scenes": [row[:4] for row in snap_trip.SCENES],
            "defaults": snap_trip.defaults(), "indices": [row[0] for row in snap_trip.LINES]}


@router.post("/stories", dependencies=[Depends(require_web_auth)], status_code=201)
async def new_story(body: StoryPhoto):
    try:
        state = await asyncio.to_thread(stories.create, _decode([body.image])[0], body.voice, body.mode)
        return stories.public(state)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/stories/{key}", dependencies=[Depends(require_web_auth)])
async def story_detail(key: str):
    return stories.public(_found(stories.load, key))


@router.put("/stories/{key}", dependencies=[Depends(require_web_auth)])
async def save_story(key: str, body: StoryEdit):
    _found(stories.load, key)
    try:
        return stories.edit(key, body.revision, [line.model_dump() for line in body.lines], body.mode, body.approved, body.voice)
    except StoryBusy:
        raise HTTPException(409, "正在制作，请稍后修改。") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/stories/{key}/actions", dependencies=[Depends(require_web_auth)])
async def produce_story(key: str, body: StoryAction):
    try:
        return await stories.start(key, body.revision, body.action, body.units, body.agreed_cny, body.consent)
    except StoryBusy:
        raise HTTPException(409, "制作中，请勿重复提交。") from None
    except QuotaExceeded as exc:
        raise HTTPException(402, str(exc)) from exc
    except LibraryNotFound:
        raise HTTPException(404, "故事不存在") from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete("/stories/{key}", dependencies=[Depends(require_web_auth)], status_code=204)
async def remove_story(key: str, revision: int) -> None:
    _found(stories.load, key)
    try:
        stories.delete(key, revision)
    except (StoryBusy, ValueError):
        raise HTTPException(409, "任务未结束或版本已变化，请刷新。") from None


@router.get("/stories/{key}/files/{name}", dependencies=[Depends(require_web_auth_with_query)])
async def story_file(key: str, name: str, request: Request, download: bool = False):
    path = _found(stories.asset, key, name)
    mime = {".jpg": "image/jpeg", ".mp4": "video/mp4", ".srt": "application/x-subrip"}[path.suffix]
    res = stream_file_response(path, request, media_type=mime, download_name="响指旅行_"+name if download else None)
    res.headers["Cache-Control"] = "private, no-store"
    return res
