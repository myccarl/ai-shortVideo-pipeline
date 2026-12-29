"""Separate client and staff entry points for short-lived comment-only links."""
import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from api.commercial_canvas import _identity, _private, _stream, _window
from services.accounts.context import Principal
from services.merchant import canvas_files, delivery, reviews

router = APIRouter(tags=["review"], dependencies=[Depends(_private)])
STAFF = "/api/v1/web/commercial/orders/{order_id}/reviews"
PUBLIC = "/api/v1/review/{rid}"


def _invite_key(request):
    key = request.headers.get("x-review-invite", "")
    if len(key) != 64:
        raise HTTPException(404, "邀请不可用")
    return key


@router.post(STAFF, status_code=201)
async def invite(order_id: str, body: reviews.Invite, request: Request, principal: Principal = _identity):
    return await reviews.invite(principal, order_id, body, _invite_key(request), request.headers.get("x-final-code",""))


@router.post(STAFF + "/preview")
async def preview(order_id: str, body: delivery.Preview, principal: Principal = _identity):
    return await reviews.preview(principal, order_id, body)


@router.post(STAFF + "/{rid}/delivery")
async def delivery_action(order_id: str, rid: str, body: delivery.Action, request: Request, principal: Principal = _identity):
    return await reviews.action(principal, order_id, rid, body, request.headers.get("x-final-code",""))


@router.get(STAFF)
async def history(order_id: str, principal: Principal = _identity):
    return await reviews.manage(principal, order_id, None)


@router.post(STAFF + "/{rid}/revoke")
async def revoke(order_id: str, rid: str, principal: Principal = _identity):
    return await reviews.manage(principal, order_id, rid)


@router.post(STAFF + "/{rid}/record")
async def record(order_id: str, rid: str, body: reviews.Record, principal: Principal = _identity):
    return await reviews.manage(principal, order_id, rid, body)


@router.post(STAFF + "/{rid}/comments/{index}/status")
async def resolve(order_id: str, rid: str, index: int, body: reviews.Resolution, principal: Principal = _identity):
    return await reviews.resolve(principal, order_id, rid, index, body)


def _session(request: Request):
    origin = request.headers.get("origin")
    if origin and origin != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "请从原审片页面打开")
    if request.method == "POST" and request.headers.get("x-review") != "1":
        raise HTTPException(403, "请从原审片页面提交")
    return request.cookies.get("client_review", "")


@router.post(PUBLIC + "/open")
async def open_review(rid: str, request: Request, response: Response, _=Depends(_session)):
    info, session = await reviews.access(rid, key=_invite_key(request))
    response.set_cookie("client_review", session, path=PUBLIC.format(rid=rid),
                        max_age=int(reviews.SESSION.total_seconds()), httponly=True, samesite="strict",
                        secure=request.url.scheme == "https")
    return info


@router.get(PUBLIC)
async def current(rid: str, session: str = Depends(_session)):
    info, _ = await reviews.access(rid, session=session)
    return info


@router.post(PUBLIC + "/feedback")
async def feedback(rid: str, body: reviews.Batch, session: str = Depends(_session)):
    return await reviews.access(rid, session=session, batch=body)


@router.post(PUBLIC + "/confirm")
async def confirm_revision(rid: str, body: reviews.Confirmation, session: str = Depends(_session)):
    return await reviews.access(rid, session=session, confirmation=body)


@router.post(PUBLIC + "/approve")
async def approve(rid: str, body: delivery.Approval, session: str = Depends(_session)):
    return await reviews.access(rid, session=session, approval=body)


@router.post(PUBLIC + "/download")
async def download(rid: str, body: delivery.Download, session: str = Depends(_session)):
    data = await reviews.access(rid, session=session, download=body)
    size = data.seek(0, 2)
    data.seek(0)
    return _stream(data, {"mime_type": "application/octet-stream"},
                   {"Content-Disposition": f'attachment; filename="{body.file}"', "Cache-Control": "private, no-store"},
                   0, size)


@router.get(PUBLIC + "/media/{asset}")
async def media(rid: str, asset: str, request: Request, session: str = Depends(_session)):
    args = await reviews.access(rid, session=session, asset=asset)
    meta = args[-1]
    start, end, headers = _window(request.headers.get("range"), meta["size"])
    data = await asyncio.to_thread(canvas_files.read_asset, *args, start, end)
    try:
        # Permission can be revoked while the file is being checked.
        await reviews.access(rid, session=session, check=True)
    except BaseException:
        data.close()
        raise
    headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return _stream(data, meta, headers, start, end)
