"""Monthly spending per workspace, and the limit check before paid generation.

Before a paid run starts, its estimate is *reserved* (a ``usage_charges`` row with status
``reserved``); the run is refused when this month's charges plus the estimate would go over
the workspace's monthly limit. Runs that know their real cost afterwards (e-commerce jobs)
*settle* the charge to that amount. Months follow China time (UTC+8).

A positive reservation must commit before paid work starts, even in the default workspace.
"""
from __future__ import annotations

import asyncio
import logging
import weakref
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select

import db.connection as db_connection
from db.models import UsageCharge, Workspace
from services.accounts.context import DEFAULT_WORKSPACE, current
from services.accounts.purchase_risk import unprojected_batches

log = logging.getLogger(__name__)

DB_TIMEOUT_SEC = 5.0
CHINA_TZ = timezone(timedelta(hours=8))
KIND_LABELS = {
    "story_write": "一键成片编剧",
    "project": "视频项目",
    "scene_mock": "场景模拟订单",
    "experiment_batch": "实验批量渲染",
    "clip_regen": "重新生成镜头",
    "clip_reshoot": "已通过镜头重拍",
    "clip_part": "片段重拍",
    "turnaround": "角色多视角",
    "ecom": "带货视频",
    "effect": "特效短片",
    "photo_story": "照片故事",
    "storyboard_preview": "分镜预览图",
    "frame_options": "首帧挑选图",
    "refresh": "批量更新",
    "recompose": "重新合成成片",
}
class _PerLoopLock:
    """Async lock keyed per running event loop so concurrent tests across loops share no stale waiters."""

    def __init__(self) -> None:
        self._locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()

    def _get(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[loop] = lock
        return lock

    async def __aenter__(self) -> asyncio.Lock:
        lock = self._get()
        await lock.acquire()
        return lock

    async def __aexit__(self, exc_type, exc, tb) -> None:
        self._get().release()


reservation_lock = _PerLoopLock()


class QuotaExceeded(Exception):
    """This month's limit would be exceeded; the API maps it to 402."""


def month_start(now: datetime | None = None) -> datetime:
    local = (now or datetime.now(timezone.utc)).astimezone(CHINA_TZ)
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def _money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.0001"))


def spendable_cents(amount: Decimal | float) -> int:
    """An integral-cent purchase must fit the *unrounded* available amount."""
    # 4c histories and other workspace charges may carry fractions of a cent.
    # Only project the final balance to whole spendable cents, never its debits.
    return int(Decimal(str(amount)) * 100)


def _yuan(value: Decimal | float | None) -> float:
    return round(float(value or 0), 2)


def _quota_amount(value: Decimal) -> str:
    """Show the actual ledger precision when rounding would hide a shortage."""
    return format(value, ".2f" if value == round(value, 2) else ".4f")


async def _with_db(fn):
    factory = db_connection.get_session_factory()

    async def run():
        async with factory() as sess:
            return await fn(sess)

    return await asyncio.wait_for(run(), timeout=DB_TIMEOUT_SEC)


async def _spent(sess, workspace_id: str) -> Decimal:
    total = (await sess.execute(
        select(func.coalesce(func.sum(UsageCharge.amount_cny), 0)).where(
            UsageCharge.workspace_id == workspace_id,
            UsageCharge.created_at >= month_start(),
        )
    )).scalar_one()
    return _money(total)


async def summary(workspace_id: str | None = None) -> dict[str, Any]:
    """This month's spending and limit for a workspace (default: the current one)."""
    ws = workspace_id or current().workspace_id

    async def fn(sess):
        w = await sess.get(Workspace, ws)
        budget = w.monthly_budget_cny if w is not None else None
        return await _spent(sess, ws), budget

    spent, budget = await _with_db(fn)
    return {
        "month": month_start().astimezone(CHINA_TZ).strftime("%Y-%m"),
        "spent_cny": _yuan(spent),
        "budget_cny": _yuan(budget) if budget is not None else None,
        "remaining_cny": spendable_cents(max(Decimal(0), budget - spent)) / 100 if budget is not None else None,
    }


async def summaries() -> dict[str, dict[str, Any]]:
    """This month's spending for every workspace that has any."""

    async def fn(sess):
        rows = (await sess.execute(
            select(UsageCharge.workspace_id, func.sum(UsageCharge.amount_cny))
            .where(UsageCharge.created_at >= month_start())
            .group_by(UsageCharge.workspace_id)
        )).all()
        return {ws: _yuan(total) for ws, total in rows}

    return await _with_db(fn)


async def require_projected_risk(sess, ws):
    """Caller holds the workspace row; recovery may have skipped busy batches."""
    try:
        pending = await unprojected_batches(sess, ws)
        if pending:
            # Only load the generation service for a legacy ledger. Keep its
            # repairs and the new hold in the caller's transaction.
            from services.generation.experiment_batch import project_legacy_risk

            await project_legacy_risk(sess, ws, pending)
    except QuotaExceeded:
        raise
    except Exception as exc:
        # Even default-workspace reservations must not fail open on this lock.
        raise QuotaExceeded("无法核实历史计费争议，请稍后再试") from exc


async def place_hold(sess, ws, kind, ref_id, amount_d, title, principal):
    """Caller commits the hold and its associated operation atomically."""
    w = (await sess.execute(select(Workspace).where(Workspace.id == ws).with_for_update())).scalar_one_or_none()
    if w is not None and w.disabled:
        raise QuotaExceeded("这个工作区已停用")
    if amount_d > 0:
        await require_projected_risk(sess, ws)
    budget = w.monthly_budget_cny if w is not None else None
    if budget is not None:
        spent = await _spent(sess, ws)
        if spent + amount_d > budget:
            left = max(Decimal(0), budget - spent)
            raise QuotaExceeded(
                f"本月额度不够，上限 ¥{_quota_amount(budget)}，已用 ¥{_quota_amount(spent)}，"
                f"剩 ¥{_quota_amount(left)}，这次预计要 ¥{_quota_amount(amount_d)}。请联系管理员提高额度"
            )
    row = (await sess.execute(
        select(UsageCharge).where(
            UsageCharge.workspace_id == ws, UsageCharge.kind == kind, UsageCharge.ref_id == ref_id,
            UsageCharge.status == "reserved", UsageCharge.created_at >= month_start(),
        ).limit(1)
    )).scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if row is None:
        sess.add(UsageCharge(
            workspace_id=ws, kind=kind, ref_id=ref_id, title=title[:200], amount_cny=amount_d,
            status="reserved", user_id=principal.user_id, created_at=now, updated_at=now,
        ))
    else:
        row.amount_cny = _money(row.amount_cny) + amount_d
        row.updated_at = now


async def reserve(kind: str, ref_id: str, amount: float, *, title: str = "", workspace_id: str | None = None) -> None:
    """Hold ``amount`` for a paid run, or raise QuotaExceeded.

    Reserving again for the same run (a resume, a regenerated shot) adds to its open charge.
    """
    principal = current()
    ws = workspace_id or principal.workspace_id
    amount_d = max(Decimal(0), _money(amount))

    async def fn(sess):
        await place_hold(sess, ws, kind, ref_id, amount_d, title, principal)
        await sess.commit()

    async with reservation_lock:  # one check-and-insert at a time in this process
        try:
            await _with_db(fn)
        except QuotaExceeded:
            raise
        except Exception as exc:
            if ws == DEFAULT_WORKSPACE and amount_d == 0:
                log.warning("[额度] 默认工作区零成本操作未记账：%s", exc)
                return
            log.error("[额度] 无法核对额度，拒绝本次生成：%s", exc)
            raise QuotaExceeded("暂时无法核对本月额度，请稍后再试") from exc


async def reserve_ecom_resume(ref_id: str, budget: float, spent: float, *, title: str) -> None:
    """Top up a single locked Web job, including an interrupted settlement.

    The manifest is cumulative. Previous periods pay only for work already
    completed, never for a new retry. The caller holds the job directory lock.
    """
    principal = current()
    ws = principal.workspace_id

    async def fn(sess):
        limit, actual = _money(budget), _money(spent)
        if not limit.is_finite() or limit <= 0 or not actual.is_finite() or actual < 0:
            raise QuotaExceeded("作业预算或费用无效，请先核对")
        await sess.execute(select(Workspace.id).where(Workspace.id == ws).with_for_update())
        rows = (await sess.execute(
            select(UsageCharge).filter_by(workspace_id=ws, kind="ecom", ref_id=ref_id)
            .order_by(UsageCharge.id).with_for_update()
        )).scalars().all()
        paid = sum((_money(r.amount_cny) for r in rows if r.status == "settled"), Decimal(0))
        if actual < paid or any(r.status not in ("reserved", "settled", "released") for r in rows):
            raise QuotaExceeded("作业费用与结算记录不一致，请先核对")
        outstanding = actual - paid
        held = Decimal(0)
        now = datetime.now(timezone.utc)
        start = month_start(now)
        for row in rows:
            if row.status != "reserved":
                continue
            amount = _money(row.amount_cny)
            # SQLite omits tzinfo on read. DB timestamps are UTC.
            created = row.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if created >= start:
                held += amount
                continue
            row.amount_cny = min(outstanding, amount)
            outstanding -= row.amount_cny
            row.status = "settled"
            row.updated_at = now
        if outstanding > held:
            raise QuotaExceeded("作业断点缺少对应预占，请先核对费用")
        await sess.flush()
        # place_hold includes existing holds in the workspace total.
        extra = max(Decimal(0), limit - actual + outstanding - held)
        if held and not extra:
            await require_projected_risk(sess, ws)
        await place_hold(sess, ws, "ecom", ref_id, extra, title, principal)
        await sess.commit()

    async with reservation_lock:
        try:
            await _with_db(fn)
        except QuotaExceeded:
            raise
        except Exception as exc:
            raise QuotaExceeded("暂时无法核对续跑费用，请稍后再试") from exc


async def settle(kind: str, ref_id: str, actual_total: float, *, reserved_only: bool = False) -> bool:
    """Record the real cumulative cost of a run; open charges absorb the difference.

    Never raises (runs in background jobs after the money is already spent). False: the ledger could not be written.
    """
    actual = max(Decimal(0), _money(actual_total))

    async def fn(sess):
        query = select(UsageCharge).where(UsageCharge.kind == kind, UsageCharge.ref_id == ref_id)
        if kind == "ecom":
            query = query.where(UsageCharge.workspace_id == current().workspace_id)
        rows = (await sess.execute(query.order_by(UsageCharge.id).with_for_update())).scalars().all()
        if not rows:
            return
        settled = sum((_money(r.amount_cny) for r in rows if r.status != "reserved"), Decimal(0))
        open_rows = [r for r in rows if r.status == "reserved"]
        if reserved_only and (not open_rows or actual < settled):
            return  # A replay must never rewrite a previously settled month.
        target = open_rows or rows[-1:]
        if not open_rows:
            settled -= _money(target[0].amount_cny)
        remaining = max(Decimal(0), actual - settled)
        now = datetime.now(timezone.utc)
        for i, r in enumerate(target):
            r.amount_cny = remaining if i == 0 else Decimal(0)
            r.status = "settled"
            r.updated_at = now
        await sess.commit()

    try:
        await _with_db(fn)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("[额度] 结算 %s/%s 失败：%s", kind, ref_id, exc)
        return False


async def release(kind: str, ref_id: str) -> None:
    """A reserved run did not start after all: give its open hold back. Never raises."""

    async def fn(sess):
        rows = (await sess.execute(
            select(UsageCharge).where(
                UsageCharge.kind == kind, UsageCharge.ref_id == ref_id, UsageCharge.status == "reserved"
            )
        )).scalars().all()
        for r in rows:
            r.amount_cny = Decimal(0)
            r.status = "released"
            r.updated_at = datetime.now(timezone.utc)
        await sess.commit()

    try:
        await _with_db(fn)
    except Exception as exc:  # noqa: BLE001
        log.warning("[额度] 释放 %s/%s 失败：%s", kind, ref_id, exc)


async def recent_charges(workspace_id: str, limit: int = 50) -> list[dict[str, Any]]:
    async def fn(sess):
        rows = (await sess.execute(
            select(UsageCharge).where(UsageCharge.workspace_id == workspace_id)
            # Unverified ones first: they wait for somebody, however old they are. Then what changed last,
            # so that an old one is still in view once it is answered.
            .order_by((UsageCharge.status == "unverified").desc(), UsageCharge.updated_at.desc(), UsageCharge.id.desc())
            .limit(limit)
        )).scalars().all()
        return [
            {
                "kind": r.kind,
                "kind_label": KIND_LABELS.get(r.kind, r.kind),
                "ref_id": r.ref_id,
                "title": r.title,
                "amount_cny": float(r.amount_cny) if r.kind == "story_write" else _yuan(r.amount_cny),
                "status": r.status,
                "created_at": (r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc)).isoformat(),
            }
            for r in rows
        ]

    return await _with_db(fn)
