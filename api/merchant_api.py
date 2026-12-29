"""Internal merchant intake. Personal bearer sessions only, no public media routes."""
from fastapi import APIRouter, Depends, Response

from api.web_api import require_web_auth
from services.accounts.context import Principal
from services.merchant import briefs, business, intake
from services.merchant.brief_contracts import Preview, Save
from services.merchant.contracts import AddGrant, DetachGrant, EditOrder, EditProfile, Withdraw


def _private(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/api/v1/web", tags=["merchant"], dependencies=[Depends(_private)])
_identity = Depends(require_web_auth)


@router.get("/merchant")
async def profile(principal: Principal = _identity):
    return await intake.read(principal)


@router.patch("/merchant")
async def save_profile(body: EditProfile, principal: Principal = _identity):
    return await intake.execute(principal, body)


@router.get("/commercial/orders")
async def orders(principal: Principal = _identity):
    return await intake.read(principal, orders=True)


@router.post("/commercial/orders", status_code=201)
async def create_order(body: EditOrder, principal: Principal = _identity):
    return await intake.execute(principal, body)


@router.get("/commercial/orders/{order_id}/business")
async def business_log(order_id: str, principal: Principal = _identity):
    return await business.desk(principal, order_id)


@router.post("/commercial/orders/{order_id}/business")
async def record(order_id: str, body: business.Entry, principal: Principal = _identity):
    return await business.desk(principal, order_id, body)


@router.post("/commercial/orders/{order_id}/repeat", status_code=201)
async def repeat(order_id: str, body: business.Repeat, principal: Principal = _identity):
    return await intake.execute(principal, body, order_id)


@router.get("/commercial/orders/{order_id}")
async def order(order_id: str, principal: Principal = _identity):
    return await intake.read(principal, orders=True, order_id=order_id)


@router.patch("/commercial/orders/{order_id}")
async def edit_order(order_id: str, body: EditOrder, principal: Principal = _identity):
    return await intake.execute(principal, body, order_id)


@router.post("/commercial/orders/{order_id}/grants", status_code=201)
async def grant(order_id: str, body: AddGrant, principal: Principal = _identity):
    return await intake.execute(principal, body, order_id)


@router.post("/commercial/orders/{order_id}/grants/{grant_id}/detach")
async def detach(order_id: str, grant_id: str, body: DetachGrant, principal: Principal = _identity):
    return await intake.execute(principal, body, order_id, grant_id)


@router.post("/commercial/orders/{order_id}/grants/{grant_id}/revoke")
async def withdraw(order_id: str, grant_id: str, body: Withdraw, principal: Principal = _identity):
    return await intake.execute(principal, body, order_id, grant_id)


@router.get("/merchant/requests/{request_id}")
async def receipt(request_id: str, principal: Principal = _identity):
    return await intake.lookup(principal, request_id)


@router.get("/commercial/orders/{order_id}/briefs")
async def latest_brief(order_id: str, principal: Principal = _identity):
    return await briefs.handle(principal, order_id)


@router.get("/commercial/orders/{order_id}/briefs/requests/{request_id}")
async def brief_receipt(order_id: str, request_id: str, principal: Principal = _identity):
    return await briefs.lookup(principal, order_id, request_id)


@router.get("/commercial/orders/{order_id}/briefs/{version}")
async def past_brief(order_id: str, version: int, principal: Principal = _identity):
    return await briefs.handle(principal, order_id, version=version)


@router.post("/commercial/orders/{order_id}/briefs/preview")
async def preview_brief(order_id: str, body: Preview, principal: Principal = _identity):
    return await briefs.handle(principal, order_id, body)


@router.post("/commercial/orders/{order_id}/briefs", status_code=201)
async def save_brief(order_id: str, body: Save, principal: Principal = _identity):
    return await briefs.handle(principal, order_id, body)
