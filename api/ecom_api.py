"""Web workbench: e-commerce product videos (pipeline/ecommerce_video) from the browser."""
from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from api.web_api import (
    _provider_dict,
    _reserve_or_402,
    require_web_auth,
    require_web_auth_with_query,
    stream_file_response,
)
from config.settings import get_settings
from layers.L3_visual.providers import registry as video_registry
from services.accounts import usage
from pipeline.ecommerce_video.cost import CostLedger
from services.ecom import guided_jobs, library, offer_card, review_file, web_jobs
from services.ecom.library import LibraryNotFound
from services.ecom.web_jobs import EcomJobError

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/web/ecom", tags=["web-ecommerce"])


class EcomImage(BaseModel):
    filename: str = Field(..., min_length=1, max_length=200)
    data_base64: str = Field(..., min_length=10)


class OfferPoint(BaseModel):
    key: str = Field(default="", max_length=40)
    text: str = Field(default="", max_length=60)


class OfferCardBody(BaseModel):
    name: str = Field(default="", max_length=80)
    points: list[OfferPoint] = Field(default_factory=list, max_length=6)
    price: str = Field(default="", max_length=40)
    note: str = Field(default="", max_length=40)
    cta: str = Field(default="", max_length=40)


class SetOfferCardRequest(BaseModel):
    offer_card: OfferCardBody | None = None  # None 表示去掉价格卡


class DraftPointsRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    details: str = Field(default="", max_length=4000)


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
    # 商品库：不传图片时用这个商品存好的图
    product_id: str | None = Field(default=None, max_length=20)
    # 品牌包：成片后自动加 logo 和片尾
    brand_kit_id: str | None = Field(default=None, max_length=20)
    # 卖点价格卡：成片结尾接 5 秒动效
    offer_card: OfferCardBody | None = None
    # 引导模式：先写分镜和报价，确认后才开拍；镜头有问题停下来问
    guided: bool = False
    target_sec: int = 0


class PlanShot(BaseModel):
    index: int = Field(..., ge=0, le=99)
    source: Literal["ai", "local", "footage"] | None = None
    narration: str | None = Field(default=None, max_length=200)


class ApprovePlanRequest(BaseModel):
    shots: list[PlanShot] = Field(default_factory=list, max_length=20)
    total_cny: float = Field(..., ge=0, le=1000)  # 确认时页面上显示的总价
    budget_cny: float | None = None


class ShotDecisionRequest(BaseModel):
    action: Literal["retake", "local", "use"]
    take: int | None = Field(default=None, ge=1, le=99)
    budget_cny: float | None = None


class LineChange(BaseModel):
    index: int = Field(..., ge=0, le=99)
    narration: str = Field(..., max_length=200)


class RewriteLinesRequest(BaseModel):
    lines: list[LineChange] = Field(..., min_length=1, max_length=20)
    budget_cny: float | None = None


class ProductBody(BaseModel):
    title: str = Field(default="", max_length=200)
    details: str = Field(default="", max_length=4000)
    price: str = Field(default="", max_length=40)
    price_note: str = Field(default="", max_length=40)
    cta: str = Field(default="", max_length=40)
    category: str = Field(default="", max_length=20)
    images: list[EcomImage] = Field(default_factory=list, max_length=web_jobs.MAX_IMAGES)


class ProductPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    details: str | None = Field(default=None, max_length=4000)
    price: str | None = Field(default=None, max_length=40)
    price_note: str | None = Field(default=None, max_length=40)
    cta: str | None = Field(default=None, max_length=40)
    category: str | None = Field(default=None, max_length=20)
    images: list[EcomImage] = Field(default_factory=list, max_length=web_jobs.MAX_IMAGES)


class BrandKitBody(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    logo_position: str | None = None
    logo_scale: float | None = None
    logo_opacity: float | None = None
    color: str | None = Field(default=None, max_length=10)
    slogan: str | None = Field(default=None, max_length=60)
    end_card: bool | None = None
    end_card_sec: float | None = None
    is_default: bool | None = None


class LogoUpload(BaseModel):
    filename: str = Field(default="logo.png", max_length=200)
    data_base64: str = Field(..., min_length=10)


class ApplyBrandRequest(BaseModel):
    brand_kit_id: str | None = Field(default=None, max_length=20)


def _decode(images: list[EcomImage]) -> list[tuple[str, bytes]]:
    out = []
    for img in images:
        raw = img.data_base64.split(",", 1)[-1]
        try:
            out.append((img.filename, base64.b64decode(raw, validate=True)))
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=400, detail=f"{img.filename}：图片数据不是合法的 base64")
    return out


def _require_offer_cards(request: Request) -> None:
    if reason := getattr(request.app.state, "offer_card_disabled_reason", ""):
        raise HTTPException(status_code=400, detail=reason)


def _card_or_400(body: OfferCardBody) -> dict[str, Any]:
    if reason := offer_card.unavailable_reason():
        raise HTTPException(status_code=400, detail=reason)
    try:
        return offer_card.validate(body.model_dump())
    except offer_card.OfferCardError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _job_or_404(job_id: str) -> dict[str, Any]:
    detail = web_jobs.get_job(job_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="作业不存在")
    return detail


@router.get("/options", dependencies=[Depends(require_web_auth)])
async def ecom_options(request: Request) -> dict[str, Any]:
    from services.generation.fakes import is_fake_pipeline_enabled

    include_fake = is_fake_pipeline_enabled()
    card_disabled = getattr(request.app.state, "offer_card_disabled_reason", "")
    configured = [c.name for c in video_registry.list_providers(include_fake=include_fake)]
    return {
        "guided": {"budget_cny": web_jobs.GUIDED_BUDGET_CNY, "estimates": {
            name: {str(sec): guided_jobs.estimate(name, sec) for sec in web_jobs.TARGET_SECONDS if sec}
            for name in configured}},
        "video_providers": [_provider_dict(name) for name in configured],
        "default_video_provider": video_registry.default_provider_name(),
        "categories": [
            {"value": "", "label": "自动判断"},
            {"value": "apparel", "label": "服装"},
            {"value": "hard_goods", "label": "硬货（数码、家居、日用等）"},
        ],
        "default_budget_cny": float(get_settings().product_budget_cny),
        "max_budget_cny": web_jobs.HARD_BUDGET_CAP_CNY,
        "max_images": web_jobs.MAX_IMAGES,
        "offer_card": {"unavailable": card_disabled or offer_card.unavailable_reason(), "seconds": offer_card.CARD_SEC},
        "fake_mode": include_fake,
    }


@router.post("/jobs", status_code=201, dependencies=[Depends(require_web_auth)])
async def create_ecom_job(body: CreateEcomJobRequest, request: Request) -> dict[str, Any]:
    if body.offer_card is not None:
        _require_offer_cards(request)
    images = _decode(body.images)
    if body.product_id and not images:
        try:
            images = library.load_product_images(body.product_id)
        except LibraryNotFound:
            raise HTTPException(status_code=400, detail="商品库里没有这个商品（可能已删除）")
    if body.brand_kit_id:
        _kit_or_400(body.brand_kit_id)
    card = _card_or_400(body.offer_card) if body.offer_card else None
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
            guided=body.guided,
            target_sec=body.target_sec,
        )
    except EcomJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    spec.product_id = body.product_id or None
    spec.brand_kit_id = body.brand_kit_id or None
    job_id = web_jobs.new_job_id()
    # the whole budget is held for the month while the job runs, then settled to the real cost
    await _reserve_or_402("ecom", job_id, spec.budget_cny, title=spec.title)
    try:
        web_jobs.create_job(spec, images, job_id=job_id, offer_card=card)
    except Exception:
        await usage.release("ecom", job_id)
        raise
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
    _job_or_404(job_id)  # Do not reveal lock status across workspaces.
    with ExitStack() as lock:
        lock.enter_context(web_jobs.job_lock(job_id, write=True))
        detail = _job_or_404(job_id)
        if detail["status"] == "done" and detail["source"] == "web":
            await web_jobs.reconcile_done(job_id)
        if detail["voice_pending"]:
            raise HTTPException(status_code=409, detail=detail["error"])
        reserving = detail["resumable"]
        if reserving:
            budget = float((detail.get("spec") or {}).get("budget_cny") or 0)
            try:
                await usage.reserve_ecom_resume(job_id, budget, web_jobs.spent_cny(job_id), title=detail["title"])
            except usage.QuotaExceeded as exc:
                raise HTTPException(status_code=402, detail=str(exc)) from exc
        try:
            return web_jobs.resume_job(job_id, lock=lock)
        except EcomJobError as exc:
            if reserving:
                # A previous interrupted run can still own part of this hold.
                await usage.settle("ecom", job_id, web_jobs.spent_cny(job_id))
            raise HTTPException(status_code=409, detail=str(exc))


# ── 引导模式：报价、逐镜决定、实拍 ─────────────────────────────────────────────


async def _proceed(job_id: str) -> dict[str, Any]:
    try:
        await guided_jobs.proceed(job_id)
    except usage.QuotaExceeded as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    return _job_or_404(job_id)


@router.post("/jobs/{job_id}/plan", dependencies=[Depends(require_web_auth)])
async def approve_ecom_plan(job_id: str, body: ApprovePlanRequest) -> dict[str, Any]:
    """Confirm the quote. This is the only call that starts filming."""
    _job_or_404(job_id)
    try:
        guided_jobs.approve(job_id, [s.model_dump() for s in body.shots], body.total_cny, body.budget_cny)
    except EcomJobError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await _proceed(job_id)


@router.post("/jobs/{job_id}/shots/{index}/decision", dependencies=[Depends(require_web_auth)])
async def decide_ecom_shot(job_id: str, index: int, body: ShotDecisionRequest) -> dict[str, Any]:
    _job_or_404(job_id)
    try:
        guided_jobs.decide(job_id, index, body.action, take=body.take, budget=body.budget_cny)
    except EcomJobError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await _proceed(job_id)


@router.post("/jobs/{job_id}/lines", dependencies=[Depends(require_web_auth)])
async def rewrite_ecom_lines(job_id: str, body: RewriteLinesRequest) -> dict[str, Any]:
    """收片后改台词：只重新配音和合成，不重拍。"""
    _job_or_404(job_id)
    try:
        guided_jobs.rewrite(job_id, [x.model_dump() for x in body.lines], body.budget_cny)
    except EcomJobError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await _proceed(job_id)


@router.post("/jobs/{job_id}/shots/{index}/footage", dependencies=[Depends(require_web_auth)])
async def upload_ecom_footage(job_id: str, index: int, request: Request) -> dict[str, Any]:
    """The request body is the MP4 / MOV file itself."""
    _job_or_404(job_id)
    with tempfile.TemporaryDirectory(prefix="ecom_footage_") as folder:
        path, size = Path(folder) / "upload.mp4", 0
        with path.open("wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > guided_jobs.FOOTAGE_MAX_BYTES:
                    raise HTTPException(status_code=413, detail="实拍文件不能超过 200MB")
                out.write(chunk)
        try:
            await guided_jobs.add_footage(job_id, index, path)
        except EcomJobError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await _proceed(job_id)


@router.post("/jobs/{job_id}/continue", dependencies=[Depends(require_web_auth)])
async def continue_ecom_job(job_id: str) -> dict[str, Any]:
    _job_or_404(job_id)
    try:
        return await _proceed(job_id)
    except EcomJobError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/jobs/{job_id}/shots/{index}/{kind}", dependencies=[Depends(require_web_auth_with_query)])
async def get_ecom_shot_media(
    job_id: str, index: int, kind: Literal["clip", "frame"], request: Request, take: int | None = Query(None)
) -> StreamingResponse:
    _job_or_404(job_id)
    path = guided_jobs.media(job_id, index, kind, take)
    if path is None:
        raise HTTPException(status_code=404, detail="这个镜头还没有画面")
    return stream_file_response(path, request, media_type="video/mp4" if kind == "clip" else "image/jpeg")


@router.get("/jobs/{job_id}/video", dependencies=[Depends(require_web_auth_with_query)])
async def get_ecom_video(
    job_id: str, request: Request, download: bool = Query(False), original: bool = Query(False)
) -> StreamingResponse:
    detail = _job_or_404(job_id)
    path = web_jobs.report_file(job_id, "video", original=original)
    if path is None:
        raise HTTPException(status_code=404, detail="成片还没生成")
    name = f"{detail['title'][:40] or job_id}.mp4" if download else None
    return stream_file_response(path, request, media_type="video/mp4", download_name=name)


@router.get("/jobs/{job_id}/review-file", dependencies=[Depends(require_web_auth_with_query)])
async def get_ecom_review_file(job_id: str) -> Response:
    """给客户的审片文件：一个自带片子的 HTML，不含花费。"""
    _job_or_404(job_id)
    try:
        name, page = await asyncio.to_thread(review_file.build, job_id)
    except EcomJobError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return Response(page, media_type="text/html; charset=utf-8", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/jobs/{job_id}/cover", dependencies=[Depends(require_web_auth_with_query)])
async def get_ecom_cover(job_id: str, request: Request, original: bool = Query(False)) -> StreamingResponse:
    _job_or_404(job_id)
    path = web_jobs.report_file(job_id, "cover", original=original)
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


# ── 商品库 / 品牌包 ───────────────────────────────────────────────────────────


def _kit_or_400(kit_id: str) -> dict[str, Any]:
    try:
        return library.get_kit(kit_id)
    except LibraryNotFound:
        raise HTTPException(status_code=400, detail="品牌包不存在（可能已删除）")


def _product_or_404(product_id: str) -> dict[str, Any]:
    try:
        return library.get_product(product_id)
    except LibraryNotFound:
        raise HTTPException(status_code=404, detail="商品不存在")


def _kit_or_404(kit_id: str) -> dict[str, Any]:
    try:
        return library.get_kit(kit_id)
    except LibraryNotFound:
        raise HTTPException(status_code=404, detail="品牌包不存在")


@router.post("/jobs/{job_id}/brand", dependencies=[Depends(require_web_auth)])
async def apply_job_brand(job_id: str, body: ApplyBrandRequest) -> dict[str, Any]:
    """Re-brand a finished video with another kit, or remove the branding (local, free)."""
    detail = _job_or_404(job_id)
    if detail["status"] != "done":
        raise HTTPException(status_code=409, detail="成片完成后才能套用品牌包")
    if web_jobs.is_card_busy(job_id):
        raise HTTPException(status_code=409, detail="价格卡正在渲染，完成后再改")
    if body.brand_kit_id:
        _kit_or_400(body.brand_kit_id)
    problems = await web_jobs.apply_brand(job_id, body.brand_kit_id or None)
    if problems and any("失败" in p for p in problems):
        raise HTTPException(status_code=400, detail=problems[0])
    return _job_or_404(job_id)


@router.post("/offer-points", dependencies=[Depends(require_web_auth)])
async def draft_offer_points(body: DraftPointsRequest, request: Request) -> dict[str, Any]:
    """Draft the price card's selling points from the seller's own text (one small model call)."""
    _require_offer_cards(request)
    ref = "points-" + web_jobs.new_job_id()
    cost = CostLedger.llm_cost()
    await _reserve_or_402("ecom", ref, cost, title="起草价格卡卖点")
    try:
        draft = await offer_card.draft_points(body.title.strip(), body.details.strip())
    except offer_card.OfferCardError as exc:
        await usage.settle("ecom", ref, cost)
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 - the user can still write the points by hand
        await usage.release("ecom", ref)
        log.warning("起草价格卡卖点失败：%s", exc)
        raise HTTPException(status_code=502, detail="起草失败，请重试或自己填写")
    await usage.settle("ecom", ref, cost)
    return draft


@router.post("/jobs/{job_id}/offer-card", dependencies=[Depends(require_web_auth)])
async def set_job_offer_card(job_id: str, body: SetOfferCardRequest, request: Request) -> dict[str, Any]:
    """Add, change or remove the price card of a finished video (local, free)."""
    _require_offer_cards(request)
    detail = _job_or_404(job_id)
    if detail["source"] != "web" or detail["status"] != "done":
        raise HTTPException(status_code=409, detail="成片完成后才能改价格卡")
    if web_jobs.is_card_busy(job_id):
        raise HTTPException(status_code=409, detail="价格卡正在渲染，完成后再改")
    await web_jobs.set_offer_card(job_id, _card_or_400(body.offer_card) if body.offer_card else None)
    return _job_or_404(job_id)


@router.post("/jobs/{job_id}/save-product", status_code=201, dependencies=[Depends(require_web_auth)])
async def save_job_as_product(job_id: str) -> dict[str, Any]:
    _job_or_404(job_id)
    try:
        return library.save_job_as_product(job_id)
    except EcomJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/products", dependencies=[Depends(require_web_auth)])
async def list_products() -> dict[str, Any]:
    return {"products": library.list_products()}


@router.post("/products", status_code=201, dependencies=[Depends(require_web_auth)])
async def create_product(body: ProductBody) -> dict[str, Any]:
    try:
        return library.create_product(body.model_dump(exclude={"images"}), _decode(body.images))
    except EcomJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/products/{product_id}", dependencies=[Depends(require_web_auth)])
async def get_product(product_id: str) -> dict[str, Any]:
    return _product_or_404(product_id)


@router.patch("/products/{product_id}", dependencies=[Depends(require_web_auth)])
async def update_product(product_id: str, body: ProductPatch) -> dict[str, Any]:
    _product_or_404(product_id)
    try:
        return library.update_product(
            product_id, body.model_dump(exclude={"images"}, exclude_none=True), _decode(body.images) or None
        )
    except EcomJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/products/{product_id}", status_code=204, dependencies=[Depends(require_web_auth)])
async def delete_product(product_id: str) -> None:
    _product_or_404(product_id)
    library.delete_product(product_id)


@router.get("/products/{product_id}/images/{index}", dependencies=[Depends(require_web_auth_with_query)])
async def get_product_image(product_id: str, index: int, request: Request) -> StreamingResponse:
    try:
        path = library.product_image_path(product_id, index)
    except LibraryNotFound:
        path = None
    if path is None:
        raise HTTPException(status_code=404, detail="图片不存在")
    return stream_file_response(path, request, media_type=_IMAGE_TYPES.get(path.suffix.lower(), "image/jpeg"))


@router.get("/brand-kits", dependencies=[Depends(require_web_auth)])
async def list_brand_kits() -> dict[str, Any]:
    return {
        "brand_kits": library.list_kits(),
        "logo_positions": [{"value": k, "label": v} for k, v in library.LOGO_POSITION_LABELS.items()],
    }


@router.post("/brand-kits", status_code=201, dependencies=[Depends(require_web_auth)])
async def create_brand_kit(body: BrandKitBody) -> dict[str, Any]:
    try:
        return library.create_kit(body.model_dump(exclude_none=True))
    except EcomJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/brand-kits/{kit_id}", dependencies=[Depends(require_web_auth)])
async def update_brand_kit(kit_id: str, body: BrandKitBody) -> dict[str, Any]:
    _kit_or_404(kit_id)
    try:
        return library.update_kit(kit_id, body.model_dump(exclude_none=True))
    except EcomJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/brand-kits/{kit_id}", status_code=204, dependencies=[Depends(require_web_auth)])
async def delete_brand_kit(kit_id: str) -> None:
    _kit_or_404(kit_id)
    library.delete_kit(kit_id)


@router.post("/brand-kits/{kit_id}/logo", dependencies=[Depends(require_web_auth)])
async def upload_brand_logo(kit_id: str, body: LogoUpload) -> dict[str, Any]:
    _kit_or_404(kit_id)
    (_name, data), = _decode([EcomImage(filename=body.filename, data_base64=body.data_base64)])
    try:
        return library.save_logo(kit_id, data)
    except EcomJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/brand-kits/{kit_id}/logo", dependencies=[Depends(require_web_auth_with_query)])
async def get_brand_logo(kit_id: str, request: Request) -> StreamingResponse:
    try:
        path = library.kit_logo_path(kit_id)
    except LibraryNotFound:
        path = None
    if path is None:
        raise HTTPException(status_code=404, detail="还没有上传 logo")
    return stream_file_response(path, request, media_type="image/png")


@router.get("/brand-kits/{kit_id}/preview", dependencies=[Depends(require_web_auth_with_query)])
async def get_brand_preview(kit_id: str, request: Request) -> StreamingResponse:
    """Where the logo sits on a 9:16 frame, next to the end card (rendered on request)."""
    import asyncio

    from services.ecom import branding

    _kit_or_404(kit_id)
    kit = library.kit_for_render(kit_id)
    out = library.kit_preview_path(kit_id)
    await asyncio.to_thread(branding.render_preview, kit, out)
    return stream_file_response(out, request, media_type="image/png")
