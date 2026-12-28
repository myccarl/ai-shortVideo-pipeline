"""Internal, personal-session-only media selection for merchant briefs."""
from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from api.web_api import require_web_auth
from db import connection
from db.models import CommercialOrder
from services.accounts.context import Principal
from services.merchant import footage, intake
from services.merchant.contracts import Command

_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
router = APIRouter(prefix="/api/v1/web/commercial/orders/{order_id}/brief-media", tags=["merchant"])
_identity = Depends(require_web_auth)


class ImportClip(Command):
    grant_id: str


async def _order(db, principal, oid, command=None):
    desk = intake.Intake(db, principal)
    await desk.load(command, load_catalog=False)
    if desk.readonly:
        raise intake._not_found()
    order = await desk.read_orders(oid, recheck_sources=True)
    order["clip_bindings"] = await footage.recorded_bindings(db, await desk.order(oid))
    if command:
        grant = next((g for g in order["grants"] if g["id"] == command.grant_id), None)
        if not grant:
            raise intake._not_found()
        if grant["kind"] != "manual" or "production" not in grant["effective"]:
            raise HTTPException(422, "实拍导入须选择本单已选用、允许内部制作的手工许可")
        return order, grant
    return order


@router.get("")
async def sources(order_id: str, response: Response, principal: Principal = _identity):
    response.headers.update(_HEADERS)
    async with connection.get_session_factory()() as db:
        order = await _order(db, principal, order_id)
        items = await asyncio.to_thread(footage.items, principal.workspace_id, order, principal.user_id)
        return dict(workspace_id=principal.workspace_id, actor_id=principal.user_id,
                    order_id=order_id, revision=order["revision"], items=items)


async def _stage(request, path):
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind not in ("video/mp4", "video/quicktime", "application/octet-stream"):
        raise HTTPException(422, "请直接提交 MP4 或 MOV 文件")
    size = 0
    digest = hashlib.sha256()
    async with await anyio.open_file(path, "xb") as out:
        async for chunk in request.stream():
            size += len(chunk)
            if size > footage.MAX_BYTES:
                raise HTTPException(413, "实拍片不能超过 100 MiB")
            digest.update(chunk)
            await out.write(chunk)
    if size == 0:
        raise HTTPException(422, "实拍文件为空")
    return digest.hexdigest()


@router.post("", status_code=201)
async def upload(
    order_id: str, request: Request, response: Response,
    workspace_id: str = Query(pattern=r"^[A-Za-z0-9_-]{1,16}$"),
    actor_id: str = Query(pattern=r"^[A-Za-z0-9_-]{1,16}$"),
    expected_revision: int = Query(ge=1, lt=2**31 - 1),
    request_id: str = Query(pattern=r"^[A-Za-z0-9_.-]{8,64}$"),
    grant_id: str = Query(pattern=r"^[A-Za-z0-9_-]{1,16}$"),
    principal: Principal = _identity,
):
    response.headers.update(_HEADERS)
    cmd = ImportClip(workspace_id=workspace_id, actor_id=actor_id, expected_revision=expected_revision,
                     request_id=request_id, grant_id=grant_id)
    async with connection.get_session_factory()() as db:
        order, _ = await _order(db, principal, order_id, cmd)
        existing = footage.has_binding(workspace_id, order_id, grant_id)
        if not existing:
            intake._revision(order["revision"], expected_revision)
    # Do not keep a DB connection or the workspace lock during upload or decode.
    try:
        with footage.staging(workspace_id) as folder:
            stage = Path(folder)
            path = stage / "original"
            media_id = await _stage(request, path)
            metadata = None if existing else await asyncio.to_thread(footage.inspect_clip, path, media_id)
            async with connection.get_session_factory()() as db:
                order, grant = await _order(db, principal, order_id, cmd)
                known = order["clip_bindings"].get(grant_id)
                if known is not None and (known != media_id or not footage.has_binding(workspace_id, order_id, grant_id)):
                    raise HTTPException(409, "实拍绑定记录与原件不符，请先核对备份")
                if known is None and not footage.has_binding(workspace_id, order_id, grant_id):
                    await footage.check_new_binding(db, order, grant_id, media_id)
                clip = footage.publish(workspace_id, order, grant, cmd, stage, media_id, metadata)
                # The workspace lock serializes publication with order edits and
                # canvas imports. A retry after a lost commit can adopt only the
                # exact receipt that publish() has reverified.
                record = await db.get(CommercialOrder, order_id)
                bindings = record.fields.get(intake.CLIP_BINDINGS, {})
                if grant_id not in bindings:
                    record.fields = {**record.fields, intake.CLIP_BINDINGS: {**bindings, grant_id: media_id}}
                    await db.commit()
                return clip
    except OSError:
        raise HTTPException(503, "暂时无法保存实拍，请保留原文件并用原请求核对") from None


@router.get("/{grant_id}/{media_id}")
async def preview(order_id: str, grant_id: str, media_id: str, request: Request,
                  principal: Principal = _identity):
    async with connection.get_session_factory()() as db:
        order = await _order(db, principal, order_id)
        data, mime = await asyncio.to_thread(footage.preview, principal.workspace_id, order, grant_id, media_id)
    # Serve the same bytes we verified. Reopening a path after the check could return a newer file.
    headers = {**_HEADERS, "Accept-Ranges": "bytes"}
    requested = request.headers.get("range")
    if not requested:
        return Response(data, media_type=mime, headers=headers)
    size = len(data)
    match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", requested.strip())
    if match and any(match.groups()):
        first, last = match.groups()
        start = int(first) if first else max(0, size - int(last))
        end = min(int(last) + 1, size) if first and last else size
        if 0 <= start < end:
            headers["Content-Range"] = f"bytes {start}-{end-1}/{size}"
            return Response(data[start:end], 206, headers, mime)
    return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
