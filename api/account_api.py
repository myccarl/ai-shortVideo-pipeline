"""Sign-in, one's own account, and the platform administrator's customer management.

* ``POST /auth/login`` — username + password → session token (sent as ``Authorization: Bearer``)
* ``GET /auth/me`` — who is signed in, their workspace and this month's usage
* ``POST /auth/logout`` / ``POST /auth/password``
* ``/admin/*`` — workspaces (customers), accounts, monthly limits; administrators only

The shared ``WEB_ACCESS_TOKEN`` (and local access when it is unset) still works and acts as an
administrator in the default workspace, so existing deployments and scripts are not locked out.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

from api.web_api import require_admin, require_web_auth
from services.accounts import store, usage
from services.generation import cost_ledger, selection_report
from services.accounts.context import Principal

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/web", tags=["web-accounts"])


class LoginBody(BaseModel):
    username: str = Field(..., max_length=64)
    password: str = Field(..., max_length=256)


class PasswordBody(BaseModel):
    old_password: str = Field(..., max_length=256)
    new_password: str = Field(..., max_length=256)


class WorkspaceBody(BaseModel):
    name: str = Field(..., max_length=80)
    monthly_budget_cny: float | None = None


class WorkspacePatch(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    monthly_budget_cny: float | None = None
    disabled: bool | None = None


class UserBody(BaseModel):
    username: str = Field(..., max_length=64)
    password: str = Field(..., max_length=256)
    workspace_id: str = Field(..., max_length=16)
    display_name: str = Field(default="", max_length=80)
    is_admin: bool = False


class UserPatch(BaseModel):
    display_name: str | None = Field(default=None, max_length=80)
    password: str | None = Field(default=None, max_length=256)
    workspace_id: str | None = Field(default=None, max_length=16)
    is_admin: bool | None = None
    disabled: bool | None = None


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _bearer(authorization: str | None) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


async def _usage_or_none(workspace_id: str) -> dict[str, Any] | None:
    try:
        return await usage.summary(workspace_id)
    except Exception as exc:  # noqa: BLE001 - the page still works without the usage line
        log.warning("[accounts] usage summary failed: %s", exc)
        return None


# ── sign-in ──────────────────────────────────────────────────────────────────


@router.post("/auth/login")
async def login(body: LoginBody, request: Request) -> dict[str, Any]:
    try:
        token, me = await store.login(body.username, body.password, client_ip=_client_ip(request))
    except store.TooManyAttempts as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    except store.LoginRejected as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except TimeoutError:
        raise HTTPException(status_code=503, detail="暂时无法登录，请稍后再试")
    return {"token": token, "me": me, "usage": await _usage_or_none(me["workspace"]["id"])}


@router.get("/auth/me")
async def me(principal: Principal = Depends(require_web_auth)) -> dict[str, Any]:
    return {"me": store.me_dict(principal), "usage": await _usage_or_none(principal.workspace_id)}


@router.post("/auth/logout", status_code=204)
async def logout(
    principal: Principal = Depends(require_web_auth), authorization: str | None = Header(default=None)
) -> None:
    token = _bearer(authorization)
    if token.startswith(store.SESSION_PREFIX):
        await store.logout(token)


@router.post("/auth/password", status_code=204)
async def change_password(
    body: PasswordBody,
    principal: Principal = Depends(require_web_auth),
    authorization: str | None = Header(default=None),
) -> None:
    if principal.is_system:
        raise HTTPException(status_code=400, detail="用访问令牌登录时没有密码可改")
    try:
        await store.change_password(
            principal.user_id or "", body.old_password, body.new_password, keep_token=_bearer(authorization)
        )
    except store.AccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/usage")
async def my_usage(principal: Principal = Depends(require_web_auth)) -> dict[str, Any]:
    """This month's spending in the caller's workspace, with the latest charges."""
    return {
        "usage": await usage.summary(principal.workspace_id),
        "charges": await usage.recent_charges(principal.workspace_id),
    }


# ── administration ───────────────────────────────────────────────────────────


@router.get("/admin/workspaces", dependencies=[Depends(require_admin)])
async def list_workspaces() -> dict[str, Any]:
    items = await store.list_workspaces()
    spent = await usage.summaries()
    for w in items:
        w["spent_cny"] = spent.get(w["id"], 0.0)
    return {"workspaces": items, "month": usage.month_start().astimezone(usage.CHINA_TZ).strftime("%Y-%m")}


@router.post("/admin/workspaces", status_code=201, dependencies=[Depends(require_admin)])
async def create_workspace(body: WorkspaceBody) -> dict[str, Any]:
    try:
        return await store.create_workspace(body.name, body.monthly_budget_cny)
    except store.AccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/admin/workspaces/{workspace_id}", dependencies=[Depends(require_admin)])
async def update_workspace(workspace_id: str, body: WorkspacePatch) -> dict[str, Any]:
    fields = body.model_dump(exclude_unset=True)
    try:
        return await store.update_workspace(workspace_id, fields)
    except store.AccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except store.AccountNotFound:
        raise HTTPException(status_code=404, detail="工作区不存在")


@router.get("/admin/workspaces/{workspace_id}/charges", dependencies=[Depends(require_admin)])
async def workspace_charges(workspace_id: str) -> dict[str, Any]:
    if await store.get_workspace(workspace_id) is None:
        raise HTTPException(status_code=404, detail="工作区不存在")
    return {
        "usage": await usage.summary(workspace_id),
        "charges": await usage.recent_charges(workspace_id),
    }


@router.get("/admin/cost-calibration", dependencies=[Depends(require_admin)])
async def cost_calibration() -> dict[str, Any]:
    """Quoted vs. measured cost per video backend, to correct the unit prices."""
    return await cost_ledger.report()


@router.get("/admin/users", dependencies=[Depends(require_admin)])
async def list_users(workspace_id: str | None = None) -> dict[str, Any]:
    return {"users": await store.list_users(workspace_id)}


@router.post("/admin/users", status_code=201, dependencies=[Depends(require_admin)])
async def create_user(body: UserBody) -> dict[str, Any]:
    try:
        return await store.create_user(
            body.username, body.password, workspace_id=body.workspace_id,
            display_name=body.display_name, is_admin=body.is_admin,
        )
    except store.AccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/admin/users/{user_id}")
async def update_user(
    user_id: str, body: UserPatch, principal: Principal = Depends(require_admin)
) -> dict[str, Any]:
    fields = body.model_dump(exclude_unset=True)
    if user_id == principal.user_id and (fields.get("disabled") or fields.get("is_admin") is False):
        raise HTTPException(status_code=400, detail="不能停用自己或取消自己的管理员")
    try:
        return await store.update_user(user_id, fields)
    except store.AccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except store.AccountNotFound:
        raise HTTPException(status_code=404, detail="账号不存在")


@router.get("/admin/workspaces/{workspace_id}/selection-report", dependencies=[Depends(require_admin)])
async def selection_report_for_workspace(
    workspace_id: str, stage: Literal["frame", "video"] | None = None,
    category: str | None = None, model: str | None = None, rule_version: str | None = None,
    start: date | None = None, end: date | None = None, mode: Literal["blind", "visible"] | None = None,
    page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100), first_only: bool = False,
):
    if await store.get_workspace(workspace_id) is None:
        raise HTTPException(404, "工作区不存在")
    if (start and end and start > end) or end == date.max:
        raise HTTPException(422, "日期范围无效")
    return await selection_report.report(workspace_id, stage=stage, category=category, model=model,
                                         rule_version=rule_version, start=start, end=end, mode=mode,
                                         page=page, size=size, first_only=first_only)


@router.get("/admin/workspaces/{workspace_id}/selection-events/{project_id}/{round_id}",
            dependencies=[Depends(require_admin)])
async def selection_history(workspace_id: str, project_id: str, round_id: str,
                            page: int = Query(1, ge=1), size: int = Query(30, ge=1, le=100)):
    if await store.get_workspace(workspace_id) is None:
        raise HTTPException(404, "工作区不存在")
    return await selection_report.events(workspace_id, project_id, round_id, page, size)
