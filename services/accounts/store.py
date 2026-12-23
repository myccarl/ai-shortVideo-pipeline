"""Workspaces, accounts and sign-in sessions (tables from migration 018).

Platform administrators create workspaces and accounts; there is no self sign-up. A signed-in
browser holds an opaque session token (``ws1_…``); only its SHA-256 is stored, so a database
leak does not leak usable tokens. Passwords are hashed with scrypt (``passwords.py``).
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import delete, func, select, update

import db.connection as db_connection
from db.models import AuthSession, UserAccount, Workspace
from services.accounts.context import DEFAULT_WORKSPACE, Principal
from services.accounts.passwords import (
    DUMMY_HASH,
    check_strength,
    hash_password,
    verify_password,
)

DB_TIMEOUT_SEC = 5.0
SESSION_PREFIX = "ws1_"
SESSION_DAYS = 30
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.@-]{2,63}$")
MAX_NAME = 40
MAX_BUDGET = Decimal(1000000)

# login throttling (per process): failures per username and per client address
FAIL_WINDOW_SEC = 15 * 60
MAX_FAILS_PER_USER = 5
MAX_FAILS_PER_IP = 20
_fails: dict[str, list[float]] = {}


class AccountError(ValueError):
    """Bad input; the API maps it to 400."""


class AccountNotFound(LookupError):
    pass


class BudgetConflict(AccountError):
    """A different monthly limit was saved since this edit started."""


class LoginRejected(PermissionError):
    """Wrong username/password, disabled account or workspace (one message for all)."""


class TooManyAttempts(PermissionError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:  # SQLite returns naive datetimes
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def _with_db(fn):
    factory = db_connection.get_session_factory()

    async def run():
        async with factory() as sess:
            return await fn(sess)

    return await asyncio.wait_for(run(), timeout=DB_TIMEOUT_SEC)


async def _ensure_default(sess) -> None:
    if await sess.get(Workspace, DEFAULT_WORKSPACE) is None:
        sess.add(Workspace(id=DEFAULT_WORKSPACE, name="默认工作区"))
        await sess.flush()


# ── validation ───────────────────────────────────────────────────────────────


def _clean_name(value: Any, label: str) -> str:
    name = " ".join(str(value or "").split())
    if not name:
        raise AccountError(f"请填写{label}")
    if len(name) > MAX_NAME:
        raise AccountError(f"{label}最多 {MAX_NAME} 个字")
    return name


def clean_budget(value: Any) -> Decimal | None:
    """``None`` / empty means no monthly limit."""
    if value is None or value == "":
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise AccountError("每月额度要填数字")
    if not amount.is_finite() or amount < 0 or amount > MAX_BUDGET:
        raise AccountError(f"每月额度要在 0 到 {MAX_BUDGET} 元之间")
    if amount != amount.quantize(Decimal("0.01")):
        raise AccountError("每月额度最多保留两位小数")
    return amount


def _clean_username(value: Any) -> str:
    name = str(value or "").strip().lower()
    if not USERNAME_RE.match(name):
        raise AccountError("账号名 3～64 位，只能用小写字母、数字和 _ . @ -，以字母或数字开头")
    return name


def _clean_password(value: Any) -> str:
    password = str(value or "")
    reason = check_strength(password)
    if reason:
        raise AccountError(reason)
    return password


# ── public shapes ────────────────────────────────────────────────────────────


def _workspace_dict(w: Workspace, members: int = 0) -> dict[str, Any]:
    return {
        "id": w.id,
        "name": w.name,
        "monthly_budget_cny": float(w.monthly_budget_cny) if w.monthly_budget_cny is not None else None,
        "budget_version": w.budget_version,
        "disabled": bool(w.disabled),
        "is_default": w.id == DEFAULT_WORKSPACE,
        "members": members,
        "created_at": _aware(w.created_at).isoformat() if w.created_at else None,
    }


def _user_dict(u: UserAccount, workspace_name: str = "") -> dict[str, Any]:
    return {
        "id": u.id,
        "username": u.username,
        "display_name": u.display_name or u.username,
        "workspace_id": u.workspace_id,
        "workspace_name": workspace_name,
        "is_admin": bool(u.is_admin),
        "disabled": bool(u.disabled),
        "created_at": _aware(u.created_at).isoformat() if u.created_at else None,
        "last_login_at": _aware(u.last_login_at).isoformat() if u.last_login_at else None,
    }


# ── workspaces ───────────────────────────────────────────────────────────────


async def list_workspaces() -> list[dict[str, Any]]:
    async def fn(sess):
        await _ensure_default(sess)
        await sess.commit()
        rows = (await sess.execute(select(Workspace).order_by(Workspace.created_at))).scalars().all()
        counts = dict(
            (await sess.execute(
                select(UserAccount.workspace_id, func.count()).group_by(UserAccount.workspace_id)
            )).all()
        )
        return [_workspace_dict(w, counts.get(w.id, 0)) for w in rows]

    items = await _with_db(fn)
    items.sort(key=lambda w: (not w["is_default"], w["created_at"] or ""))
    return items


async def get_workspace(workspace_id: str) -> dict[str, Any] | None:
    async def fn(sess):
        w = await sess.get(Workspace, workspace_id)
        return _workspace_dict(w) if w else None

    return await _with_db(fn)


async def create_workspace(name: Any, monthly_budget_cny: Any = None) -> dict[str, Any]:
    clean = _clean_name(name, "客户名称")
    budget = clean_budget(monthly_budget_cny)

    async def fn(sess):
        await _ensure_default(sess)
        taken = (await sess.execute(select(Workspace.id).where(Workspace.name == clean))).first()
        if taken:
            raise AccountError(f"已经有叫「{clean}」的工作区了")
        w = Workspace(id="w_" + uuid.uuid4().hex[:10], name=clean, monthly_budget_cny=budget)
        sess.add(w)
        await sess.commit()
        await sess.refresh(w)
        return _workspace_dict(w)

    return await _with_db(fn)


async def lock_workspace_availability(db, workspace_id: str, *, writing: bool = False) -> bool:
    """Serialize suspension with dispatch without waiting in reverse lock order."""
    if hasattr(db, "get_bind") and db.get_bind().dialect.name == "postgresql":
        key = (0x6B5701, func.hashtext(workspace_id))
        if writing:
            await db.execute(select(func.pg_advisory_xact_lock(*key)))
        else:
            # Dispatch holds Batch. A writer may be waiting on Workspace,
            # whose owner in turn may need Batch for a reservation.
            result = await db.execute(select(func.pg_try_advisory_xact_lock_shared(*key)))
            return result.scalar_one()
    return True


async def update_workspace(workspace_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Only budget writes (including explicit clears) require a matching version."""
    updates: dict[str, Any] = {}
    if "name" in fields:
        updates["name"] = _clean_name(fields["name"], "客户名称")
    if "monthly_budget_cny" in fields:
        updates["monthly_budget_cny"] = clean_budget(fields["monthly_budget_cny"])
        version = fields.get("budget_version")
        if type(version) is not int or not 0 <= version < 2**31 - 1:
            raise AccountError("修改月额度需要有效的预算版本，请刷新后再试")
    if "disabled" in fields:
        updates["disabled"] = bool(fields["disabled"])
        if updates["disabled"] and workspace_id == DEFAULT_WORKSPACE:
            raise AccountError("默认工作区不能停用")

    async def fn(sess):
        if "disabled" in updates:
            await lock_workspace_availability(sess, workspace_id, writing=True)
        await _ensure_default(sess)
        w = await sess.get(Workspace, workspace_id)
        if w is None:
            raise AccountNotFound(workspace_id)
        if "name" in updates and updates["name"] != w.name:
            taken = (await sess.execute(select(Workspace.id).where(Workspace.name == updates["name"]))).first()
            if taken:
                raise AccountError(f"已经有叫「{updates['name']}」的工作区了")
        if "monthly_budget_cny" in updates:
            # Compare and advance in one UPDATE, including same-value writes
            # so a delayed clear cannot succeed after an intervening edit.
            result = await sess.execute(
                update(Workspace)
                .where(Workspace.id == workspace_id, Workspace.budget_version == version)
                .values(**updates, budget_version=version + 1)
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise BudgetConflict("月额度已被其他请求修改，请刷新后核对再保存")
            await sess.refresh(w)
        else:
            for k, v in updates.items():
                setattr(w, k, v)
        # Return our own committed version, never a subsequent writer's version.
        snapshot = _workspace_dict(w)
        await sess.commit()
        return snapshot

    return await _with_db(fn)


# ── accounts ─────────────────────────────────────────────────────────────────


async def list_users(workspace_id: str | None = None) -> list[dict[str, Any]]:
    async def fn(sess):
        stmt = select(UserAccount, Workspace.name).join(Workspace, Workspace.id == UserAccount.workspace_id)
        if workspace_id:
            stmt = stmt.where(UserAccount.workspace_id == workspace_id)
        rows = (await sess.execute(stmt.order_by(UserAccount.created_at))).all()
        return [_user_dict(u, wname) for u, wname in rows]

    return await _with_db(fn)


async def create_user(
    username: Any,
    password: Any,
    *,
    workspace_id: str,
    display_name: Any = "",
    is_admin: bool = False,
) -> dict[str, Any]:
    name = _clean_username(username)
    pw_hash = hash_password(_clean_password(password))
    shown = " ".join(str(display_name or "").split())[:MAX_NAME]

    async def fn(sess):
        await _ensure_default(sess)
        w = await sess.get(Workspace, workspace_id)
        if w is None:
            raise AccountError("工作区不存在")
        taken = (await sess.execute(select(UserAccount.id).where(UserAccount.username == name))).first()
        if taken:
            raise AccountError(f"账号名「{name}」已被使用")
        u = UserAccount(
            id="u_" + uuid.uuid4().hex[:10], username=name, display_name=shown, password_hash=pw_hash,
            workspace_id=workspace_id, is_admin=bool(is_admin),
        )
        sess.add(u)
        await sess.commit()
        await sess.refresh(u)
        return _user_dict(u, w.name)

    return await _with_db(fn)


async def update_user(user_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    """display_name, password (admin reset), workspace_id, is_admin, disabled.

    A new password, a move to another workspace or disabling signs the account out everywhere.
    """
    updates: dict[str, Any] = {}
    if "display_name" in fields:
        updates["display_name"] = " ".join(str(fields["display_name"] or "").split())[:MAX_NAME]
    if fields.get("password"):
        updates["password_hash"] = hash_password(_clean_password(fields["password"]))
    for flag in ("is_admin", "disabled"):
        if flag in fields:
            updates[flag] = bool(fields[flag])
    if fields.get("workspace_id"):
        updates["workspace_id"] = str(fields["workspace_id"])
    sign_out = bool({"password_hash", "workspace_id"} & updates.keys()) or updates.get("disabled") is True

    async def fn(sess):
        u = await sess.get(UserAccount, user_id)
        if u is None:
            raise AccountNotFound(user_id)
        if "workspace_id" in updates and await sess.get(Workspace, updates["workspace_id"]) is None:
            raise AccountError("工作区不存在")
        if (updates.get("is_admin") is False or updates.get("disabled") is True) and u.is_admin:
            others = (await sess.execute(
                select(func.count()).select_from(UserAccount).where(
                    UserAccount.is_admin.is_(True), UserAccount.disabled.is_(False), UserAccount.id != u.id
                )
            )).scalar_one()
            if not others and not _token_admin_available():
                raise AccountError("这是最后一个管理员账号，不能取消管理员或停用")
        for k, v in updates.items():
            setattr(u, k, v)
        if sign_out:
            await sess.execute(delete(AuthSession).where(AuthSession.user_id == u.id))
        await sess.commit()
        await sess.refresh(u)
        w = await sess.get(Workspace, u.workspace_id)
        return _user_dict(u, w.name if w else "")

    return await _with_db(fn)


def _token_admin_available() -> bool:
    import os

    return bool(os.environ.get("WEB_ACCESS_TOKEN", "").strip())


# ── sign-in ──────────────────────────────────────────────────────────────────


def _prune(key: str) -> list[float]:
    cutoff = time.monotonic() - FAIL_WINDOW_SEC
    kept = [t for t in _fails.get(key, []) if t > cutoff]
    if kept:
        _fails[key] = kept
    else:
        _fails.pop(key, None)
    return kept


def _record_failure(*keys: str) -> None:
    now = time.monotonic()
    for key in keys:
        _fails.setdefault(key, []).append(now)


def reset_throttle() -> None:
    _fails.clear()


async def login(username: Any, password: Any, *, client_ip: str = "") -> tuple[str, dict[str, Any]]:
    """Return (session token, me). Raises LoginRejected / TooManyAttempts."""
    name = str(username or "").strip().lower()
    user_key, ip_key = f"user:{name}", f"ip:{client_ip}"
    if len(_prune(user_key)) >= MAX_FAILS_PER_USER or len(_prune(ip_key)) >= MAX_FAILS_PER_IP:
        raise TooManyAttempts("登录失败次数太多，请 15 分钟后再试")

    async def find(sess):
        row = (await sess.execute(
            select(UserAccount, Workspace).join(Workspace, Workspace.id == UserAccount.workspace_id)
            .where(UserAccount.username == name)
        )).first()
        return tuple(row) if row else (None, None)

    user, workspace = await _with_db(find)
    ok = verify_password(str(password or ""), user.password_hash if user else DUMMY_HASH)
    if not ok or user is None or user.disabled or workspace is None or workspace.disabled:
        _record_failure(user_key, ip_key)
        if ok and user is not None:
            raise LoginRejected("账号已停用，请联系管理员")
        raise LoginRejected("账号或密码不对")
    _fails.pop(user_key, None)

    token = SESSION_PREFIX + secrets.token_urlsafe(32)

    async def save(sess):
        sess.add(AuthSession(
            token_hash=_hash_token(token), user_id=user.id, expires_at=_now() + timedelta(days=SESSION_DAYS)
        ))
        u = await sess.get(UserAccount, user.id)
        u.last_login_at = _now()
        # drop this account's expired sessions while we are here
        await sess.execute(delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.expires_at < _now()))
        await sess.commit()

    await _with_db(save)
    return token, me_dict(principal_for(user, workspace))


def principal_for(user: UserAccount, workspace: Workspace) -> Principal:
    return Principal(
        workspace_id=workspace.id,
        workspace_name=workspace.name,
        user_id=user.id,
        username=user.username,
        display_name=user.display_name or user.username,
        is_admin=bool(user.is_admin),
    )


def me_dict(p: Principal) -> dict[str, Any]:
    return {
        "user_id": p.user_id,
        "username": p.username,
        "display_name": p.display_name,
        "is_admin": p.is_admin,
        "via_token": p.is_system,
        "workspace": {"id": p.workspace_id, "name": p.workspace_name},
    }


async def resolve_session(token: str) -> Principal | None:
    """The principal behind a live session token, or None (unknown, expired or disabled)."""
    if not token.startswith(SESSION_PREFIX):
        return None

    async def fn(sess):
        row = (await sess.execute(
            select(AuthSession, UserAccount, Workspace)
            .join(UserAccount, UserAccount.id == AuthSession.user_id)
            .join(Workspace, Workspace.id == UserAccount.workspace_id)
            .where(AuthSession.token_hash == _hash_token(token))
        )).first()
        if row is None:
            return None
        s, user, workspace = row
        if _aware(s.expires_at) < _now() or user.disabled or workspace.disabled:
            return None
        return principal_for(user, workspace)

    return await _with_db(fn)


async def logout(token: str) -> None:
    async def fn(sess):
        await sess.execute(delete(AuthSession).where(AuthSession.token_hash == _hash_token(token)))
        await sess.commit()

    await _with_db(fn)


async def change_password(user_id: str, old: Any, new: Any, *, keep_token: str = "") -> None:
    """Change one's own password; every other signed-in browser is signed out."""
    new_pw = _clean_password(new)

    async def fn(sess):
        u = await sess.get(UserAccount, user_id)
        if u is None:
            raise AccountNotFound(user_id)
        if not verify_password(str(old or ""), u.password_hash):
            raise AccountError("原密码不对")
        u.password_hash = hash_password(new_pw)
        await sess.execute(
            delete(AuthSession).where(AuthSession.user_id == u.id, AuthSession.token_hash != _hash_token(keep_token))
        )
        await sess.commit()

    await _with_db(fn)
