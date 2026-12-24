"""Web workbench: make a picture (a still from a take, an edit, or several combined) and use it as a shot's opening image."""
from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator

from api import web_api
from api.materials_api import MAX_PER_PROJECT, editing
from api.web_api import require_web_auth
from layers.L2_creative.style_engine import get_template
from services.accounts import usage
from services.generation import cost as gen_cost
from services.generation import frame_edit, materials, subjects
from services.generation.orchestrator import DEFAULT_STYLE, GenerationOrchestrator

router = APIRouter(prefix="/api/v1/web", tags=["frames"])


class GrabBody(BaseModel):
    shot: int = Field(..., ge=0)  # the shot the take belongs to; the still may be meant for another one
    version: int = Field(..., ge=1)
    time_sec: float = Field(..., ge=0, le=600, allow_inf_nan=False)


class EditBody(BaseModel):
    note: str = Field(..., min_length=1, max_length=300)
    estimated_cost_cny: float


class PictureRef(BaseModel):
    """The lead, a product / place / prop of the project, or an opening image of any shot."""
    type: Literal["character", "subject", "frame"]
    id: str | None = Field(default=None, max_length=64)
    shot: int | None = Field(default=None, ge=0)
    n: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _complete(self):
        given = {k for k in ("id", "shot", "n") if getattr(self, k) is not None}
        if given != {"character": set(), "subject": {"id"}, "frame": {"shot", "n"}}[self.type]:
            raise ValueError("图片选择不完整")
        return self


class ComposeBody(BaseModel):
    refs: list[PictureRef] = Field(..., min_length=2, max_length=20)
    note: str = Field(default="", max_length=300)
    estimated_cost_cny: float


class SaveMaterialBody(BaseModel):
    kind: Literal["place", "prop"]
    title: str = Field(..., min_length=1, max_length=materials.MAX_TITLE)


def _clip_or_404(review: dict[str, Any], index: int) -> dict[str, Any]:
    clips = review.get("enriched_clips") or []
    if not 0 <= index < len(clips):
        raise HTTPException(status_code=404, detail=f"没有第 {index + 1} 段")
    return clips[index]


@router.post("/projects/{project_id}/clips/{index}/frames/grab", dependencies=[Depends(require_web_auth)])
async def grab_frame(project_id: str, index: int, body: GrabBody) -> dict[str, Any]:
    """Free. The still joins the shot's opening images; nothing is chosen or re-shot yet."""
    async with editing(project_id) as (proj, review):
        _clip_or_404(review, index)
        _clip_or_404(review, body.shot)
        try:
            record = await frame_edit.grab(review, index, body.shot, body.version, body.time_sec)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"n": record["n"], "project": await web_api._build_project_detail(proj)}


@router.post(
    "/projects/{project_id}/clips/{index}/frames/{n}/edit", status_code=202, dependencies=[Depends(require_web_auth)]
)
async def edit_frame(project_id: str, index: int, n: int, body: EditBody, bg: BackgroundTasks) -> dict[str, Any]:
    """One edited copy of an opening image. Paid; the original stays."""
    proj = await web_api._load_project_or_404(project_id)
    note = body.note.strip()
    if not note:
        raise HTTPException(status_code=422, detail="请写清楚要改什么")
    if not frame_edit.editor_ready():
        raise HTTPException(status_code=400, detail="当前的图片模型不支持按原图修改，请换一个支持改图的模型")
    cost = GenerationOrchestrator.frame_options_cost(1)

    def check(review: dict[str, Any]) -> None:
        if not frame_edit.find(_clip_or_404(review, index), n):
            raise HTTPException(status_code=404, detail=f"第 {index + 1} 段没有第 {n} 张首帧")
        if body.estimated_cost_cny != cost:
            raise HTTPException(status_code=409, detail="改图报价已变化，请刷新后重新确认")

    await _paid_image(proj, index, cost, bg, check, f"@镜头{index + 1} 改第 {n} 张首帧：{note}",
                      lambda review, ratio: frame_edit.draw(review, index, n, note, ratio))
    return {"project_id": project_id, "index": index, "status": "generating", "estimated_cost_cny": cost}


async def _paid_image(
    proj: Any, index: int, cost: float, bg: BackgroundTasks, check: Callable[[dict[str, Any]], None], event: str,
    make: Callable[[dict[str, Any], str], Awaitable[dict[str, Any]]],
) -> None:
    """Reserve the price, make one image in the background and add it to the shot's opening images."""
    project_id = proj.id
    ticket = web_api._queue_ticket(project_id, proj.title or proj.theme)
    ref = uuid.uuid4().hex
    reserved = False
    store = web_api._get_state_store()
    try:
        _, review = web_api._open_review((await store.get(proj.conversation_id)).payload)
        if not review:
            raise HTTPException(status_code=400, detail="分镜出来后才能改首帧")
        check(review)
        try:
            gen_cost.check_budget(cost, spent=float(review.get("spent_cny") or 0))
        except gen_cost.BudgetExceeded as exc:
            raise HTTPException(status_code=402, detail=str(exc)) from exc
        await web_api._reserve_or_402("frame_options", ref, cost, title=proj.title or proj.theme)
        reserved = True
        await web_api.append_project_event(
            project_id, "user", {"text": event, "clip_index": index, "action": "frames"})
        await web_api.update_project_fields(project_id, status="generating", error="")
    except BaseException:
        web_api.get_generation_queue().drop(ticket)
        if reserved:
            await usage.release("frame_options", ref)
        raise

    async def work() -> None:
        charged = 0.0
        try:
            _, current = web_api._open_review((await store.get(proj.conversation_id)).payload)
            style = get_template(current.get("style_name", DEFAULT_STYLE))
            record = await make(current, style.aspect_ratio)
            charged = cost
            # Never write an old snapshot over a change made while the image was being drawn.
            key, current = web_api._open_review((await store.get(proj.conversation_id)).payload)
            frame_edit.keep(current, index, record, cost)
            await store.save(proj.conversation_id, **{key: current})
        finally:
            if charged:
                await usage.settle("frame_options", ref, charged)
            else:
                await usage.release("frame_options", ref)

    bg.add_task(web_api._run_in_background(project_id, proj, "frame_edit", proj.status, work, ticket=ticket))


@router.post(
    "/projects/{project_id}/clips/{index}/frames/compose", status_code=202, dependencies=[Depends(require_web_auth)]
)
async def compose_frame(project_id: str, index: int, body: ComposeBody, bg: BackgroundTasks) -> dict[str, Any]:
    """One opening image made from several pictures of the project. Paid; the pictures stay as they are."""
    proj = await web_api._load_project_or_404(project_id)
    offer = frame_edit.compose_offer()
    if not offer:
        raise HTTPException(status_code=400, detail="当前的图片模型不支持多图合成")
    refs = [r.model_dump(exclude_none=True) for r in body.refs]
    if len(refs) > offer["max_refs"]:
        raise HTTPException(status_code=422, detail=f"一次最多参考 {offer['max_refs']} 张图")
    if any(r in refs[:i] for i, r in enumerate(refs)):
        raise HTTPException(status_code=422, detail="同一张图只能选一次")
    note = body.note.strip()

    def check(review: dict[str, Any]) -> None:
        _clip_or_404(review, index)
        try:
            frame_edit.sources(review, refs)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if body.estimated_cost_cny != offer["cost_cny"]:
            raise HTTPException(status_code=409, detail="合成报价已变化，请刷新后重新确认")

    event = f"@镜头{index + 1} 用 {len(refs)} 张图合成首帧" + (f"：{note}" if note else "")
    await _paid_image(proj, index, offer["cost_cny"], bg, check, event,
                      lambda review, ratio: frame_edit.compose(review, index, refs, note, ratio))
    return {"project_id": project_id, "index": index, "status": "generating",
            "estimated_cost_cny": offer["cost_cny"]}


@router.post("/projects/{project_id}/clips/{index}/frames/{n}/material", status_code=201,
             dependencies=[Depends(require_web_auth)])
async def save_as_material(project_id: str, index: int, n: int, body: SaveMaterialBody) -> dict[str, Any]:
    """Keep an opening image as a place or prop. Free. It joins the canvas but no shot uses it yet."""
    async with editing(project_id) as (proj, review):
        option = frame_edit.find(_clip_or_404(review, index), n)
        if not option:
            raise HTTPException(status_code=404, detail=f"第 {index + 1} 段没有第 {n} 张首帧")
        try:
            material = await frame_edit.save_material(option, body.kind, body.title)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        items = review.get("subjects") or []
        placed = sum(materials.is_material(s["id"]) for s in items) < MAX_PER_PROJECT
        if placed:
            subjects.replace(review, [*items, *subjects.snapshots([material["id"]])])
    return {"material": material, "on_canvas": placed, "project": await web_api._build_project_detail(proj)}
