"""Web workbench: places and props on the project canvas. Uploads only, nothing here costs money."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from api import web_api
from api.ecom_api import _IMAGE_TYPES, EcomImage, _decode
from api.web_api import require_web_auth, require_web_auth_with_query, stream_file_response
from services.ecom.library import LibraryNotFound
from services.generation import materials, subjects

router = APIRouter(prefix="/api/v1/web", tags=["materials"])
MAX_PER_PROJECT = 6


class MaterialBody(BaseModel):
    kind: Literal["place", "prop"]
    title: str = Field(..., min_length=1, max_length=materials.MAX_TITLE)
    appearance: str = Field(default="", max_length=materials.MAX_APPEARANCE)
    images: list[EcomImage] = Field(..., min_length=1, max_length=materials.MAX_IMAGES)


class MaterialPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=materials.MAX_TITLE)
    appearance: str | None = Field(default=None, max_length=materials.MAX_APPEARANCE)
    images: list[EcomImage] = Field(default_factory=list, max_length=materials.MAX_IMAGES)


class UseMaterialBody(BaseModel):
    # None = let the text of each shot decide
    shots: list[int] | None = Field(default=None, max_length=200)


def _run(job, *args):
    try:
        return job(*args)
    except LibraryNotFound:
        raise HTTPException(status_code=404, detail="素材不存在") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/materials", dependencies=[Depends(require_web_auth)])
async def list_materials() -> dict[str, Any]:
    return {"materials": materials.listing()}


@router.post("/materials", status_code=201, dependencies=[Depends(require_web_auth)])
async def create_material(body: MaterialBody) -> dict[str, Any]:
    return _run(materials.create, body.kind, body.title, body.appearance, _decode(body.images))


@router.patch("/materials/{material_id}", dependencies=[Depends(require_web_auth)])
async def update_material(material_id: str, body: MaterialPatch) -> dict[str, Any]:
    return _run(materials.update, material_id, body.title, body.appearance, _decode(body.images))


@router.delete("/materials/{material_id}", status_code=204, dependencies=[Depends(require_web_auth)])
async def delete_material(material_id: str) -> None:
    _run(materials.delete, material_id)


@router.get("/materials/{material_id}/images/{index}", dependencies=[Depends(require_web_auth_with_query)])
async def get_material_image(material_id: str, index: int, request: Request) -> StreamingResponse:
    path = _run(materials.image_path, material_id, index)
    if path is None:
        raise HTTPException(status_code=404, detail="图片不存在")
    return stream_file_response(path, request, media_type=_IMAGE_TYPES.get(path.suffix.lower(), "image/jpeg"))


@asynccontextmanager
async def _editing(project_id: str):
    """The project's storyboard, saved back when the block succeeds."""
    proj = await web_api._load_project_or_404(project_id)
    async with web_api.get_generation_queue().run(web_api._queue_ticket(project_id, uses_slot=False)):
        store = web_api._get_state_store()
        key, review = web_api._open_review((await store.get(proj.conversation_id)).payload)
        if not review:
            raise HTTPException(status_code=400, detail="分镜出来后才能添加场景和道具")
        yield proj, review
        await store.save(proj.conversation_id, **{key: review, "subjects": review.get("subjects") or []})


@router.put("/projects/{project_id}/materials/{material_id}", dependencies=[Depends(require_web_auth)])
async def use_material(project_id: str, material_id: str, body: UseMaterialBody) -> dict[str, Any]:
    """Add a place or prop to the project (or take its latest pictures) and choose its shots.

    Free. Shots already made keep their takes and are marked as out of date.
    """
    if not materials.is_material(material_id):
        raise HTTPException(status_code=404, detail="素材不存在")
    async with _editing(project_id) as (proj, review):
        items = review.get("subjects") or []
        if any(s["id"] == material_id for s in items):
            _run(subjects.refresh, review, [material_id])
            if body.shots is not None:
                _run(subjects.link, review, material_id, body.shots)
        else:
            if sum(materials.is_material(s["id"]) for s in items) >= MAX_PER_PROJECT:
                raise HTTPException(status_code=400, detail=f"每个项目最多 {MAX_PER_PROJECT} 个场景和道具")
            _run(materials.get, material_id)  # a deleted one stays where it is, but cannot be added
            subjects.replace(review, [*items, *_run(subjects.snapshots, [material_id])])
            _run(subjects.link, review, material_id, body.shots)
    return await web_api._build_project_detail(proj)


@router.delete("/projects/{project_id}/materials/{material_id}", dependencies=[Depends(require_web_auth)])
async def remove_material(project_id: str, material_id: str) -> dict[str, Any]:
    async with _editing(project_id) as (proj, review):
        items = review.get("subjects") or []
        if not materials.is_material(material_id) or all(s["id"] != material_id for s in items):
            raise HTTPException(status_code=404, detail="素材不存在")
        subjects.replace(review, [s for s in items if s["id"] != material_id])
    return await web_api._build_project_detail(proj)
