"""Internal commercial media, authorized with personal sessions on every request."""
import asyncio
import hashlib
import re
import tempfile
from pathlib import Path

import anyio
from pydantic import ValidationError
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from api.web_api import require_web_auth
from services.accounts.context import Principal
from services.merchant import canvas, canvas_files, intake, recut, refinement

_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def _private(response: Response):
    response.headers.update(_HEADERS)


router = APIRouter(prefix="/api/v1/web/commercial", tags=["merchant"], dependencies=[Depends(_private)])
_identity = Depends(require_web_auth)


@router.get("/orders/{order_id}/versions")
async def versions(order_id: str, principal: Principal = _identity):
    return await canvas.versions(principal, order_id)


@router.get("/orders/{order_id}/canvas/requests/{request_id}")
async def receipt(order_id: str, request_id: str, principal: Principal = _identity):
    return await canvas.receipt(principal, order_id, request_id)


@router.post("/orders/{order_id}/canvas/preview")
async def inspect_web(order_id: str, body: canvas.WebInput, principal: Principal = _identity):
    return await canvas.transfer(principal, order_id, body)


@router.post("/orders/{order_id}/canvas/confirm", status_code=201)
async def import_web(order_id: str, body: canvas.WebConfirm, principal: Principal = _identity):
    target = canvas.WebInput(**body.model_dump(exclude={"request_id", "preview_hash"}))
    proof = canvas.Confirm(request_id=body.request_id, preview_hash=body.preview_hash)
    return await canvas.transfer(principal, order_id, target, proof)


def _file_input(
    workspace_id: str = Query(pattern=r"^[^\s\x00]{1,16}$"),
    actor_id: str = Query(pattern=r"^[^\s\x00]{1,16}$"),
    expected_revision: int = Query(ge=1, lt=2**31-1),
    brief_version: int = Query(ge=1, lt=2**31-1),
    grant_id: str = Query(pattern=r"^[A-Za-z0-9_-]{1,16}$"),
    parent_version: int = Query(ge=0, lt=2**31-1),
):
    return canvas.FileInput(workspace_id=workspace_id, actor_id=actor_id, expected_revision=expected_revision,
                            brief_version=brief_version, grant_id=grant_id, parent_version=parent_version)


async def _upload(order_id, request, principal, target, proof=None):
    await canvas.allow_upload(principal, order_id, target)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "video/mp4":
        raise HTTPException(422, "请上传授权 MP4 成片")
    digest = hashlib.sha256()
    size = 0
    try:
        with tempfile.TemporaryDirectory(prefix="merchant-mp4-") as folder:
            path = Path(folder) / "final.mp4"
            async with await anyio.open_file(path, "xb") as stream:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > canvas_files.MAX_UPLOAD:
                        raise HTTPException(413, "授权成片不能超过 256 MiB")
                    digest.update(chunk)
                    await stream.write(chunk)
            if not size:
                raise HTTPException(422, "成片为空")
            return await canvas.transfer(principal, order_id, target, proof, path, digest.hexdigest())
    except OSError:
        raise HTTPException(503, "无法暂存成片，请保留文件及原请求号") from None


@router.post("/orders/{order_id}/media/preview")
async def inspect_file(order_id: str, request: Request, target: canvas.FileInput = Depends(_file_input),
                       principal: Principal = _identity):
    return await _upload(order_id, request, principal, target)


@router.post("/orders/{order_id}/media/confirm", status_code=201)
async def import_file(order_id: str, request: Request, request_id: str = Query(pattern=r"^[A-Za-z0-9_.-]{8,64}$"),
                      preview_hash: str = Query(pattern=r"^[a-f0-9]{64}$"),
                      target: canvas.FileInput = Depends(_file_input), principal: Principal = _identity):
    proof = canvas.Confirm(request_id=request_id, preview_hash=preview_hash)
    return await _upload(order_id, request, principal, target, proof)


@router.get("/projects/{project_id}")
async def project(project_id: str, principal: Principal = _identity):
    return await refinement.project(principal, project_id)


async def _edit_input(request: Request, principal: Principal = _identity) -> refinement.Refine:
    # Bound inline recordings and pictures before validation. Never echo audio in a validation error.
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 45 * 1024**2:
            raise HTTPException(413, "本次媒体文件过大，请分次保存")
        raw.extend(chunk)
    try:
        return refinement.Refine.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(422, "请检查精修参数和媒体格式") from None


@router.post("/orders/{order_id}/projects/{project_id}/refine", status_code=201)
async def refine(order_id: str, project_id: str, body: refinement.Refine = Depends(_edit_input), principal: Principal = _identity):
    return await refinement.save(principal, order_id, project_id, body)


@router.post("/orders/{order_id}/projects/{project_id}/audition/{shot_id}")
async def audition(order_id: str, project_id: str, shot_id: str, body: refinement.Refine = Depends(_edit_input),
                   principal: Principal = _identity):
    data = await refinement.save(principal, order_id, project_id, body, audition=shot_id)
    return Response(data, media_type="video/mp4", headers=_HEADERS)


def _window(value: str | None, size: int):
    headers = {**_HEADERS, "Accept-Ranges": "bytes"}
    if value is None:
        return 0, size, headers
    match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", value.strip())
    if match and any(match.groups()):
        first, last = match.groups()
        start = int(first) if first else max(0, size - int(last))
        end = min(size, int(last) + 1) if first and last else size
        if 0 <= start < end:
            headers["Content-Range"] = f"bytes {start}-{end-1}/{size}"
            return start, end, headers
    raise HTTPException(416, "无效媒体区间", headers={**headers, "Content-Range": f"bytes */{size}"})


@router.get("/projects/{project_id}/media/{asset_id}")
async def read_media(project_id: str, asset_id: str, request: Request, principal: Principal = _identity):
    view = await canvas.project(principal, project_id, check_bundle=False)
    for key, meta in view["assets"].items():
        if meta["id"] == asset_id:
            start, end, headers = _window(request.headers.get("range"), meta["size"])
            data = await asyncio.to_thread(canvas_files.read_asset, view["workspace_id"], view["order_id"],
                                           view["fingerprint"], key, meta, start, end)
            # A revocation can commit while a long file is being verified.
            try:
                await canvas.project(principal, project_id, require_intact=True)
            except BaseException:
                data.close()
                raise

            return _stream(data, meta, headers, start, end)
    raise intake._not_found()


def _stream(data, meta, headers, start, end):
    def chunks():
        with data:
            while block := data.read(256 * 1024):
                yield block

    headers["Content-Length"] = str(end - start)
    return StreamingResponse(chunks(), media_type=meta["mime_type"], headers=headers,
                             background=BackgroundTask(data.close),
                             status_code=206 if "Content-Range" in headers else 200)


@router.post("/orders/{order_id}/recut", status_code=201)
async def rebuild(order_id: str, body: recut.Recut, principal: Principal = _identity):
    return await recut.save(principal, order_id, body)
