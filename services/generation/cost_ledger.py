"""Cost reconciliation: what each paid generation was quoted at vs. what it really cost.

Most video backends report no usage, so their cost stays an estimate (``verified=False``).
Backends that do (e.g. Fliq's token count) give a real figure; the ratio of real to quoted
per provider says how far the unit price in ``services/generation/cost.py`` is off.
Recording never raises: the money is already spent when it runs.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from decimal import Decimal
from typing import Any, Iterable

from sqlalchemy import select

import db.connection as connection
from db.models import CostRecord, WebProject
from services.accounts.context import current_workspace
from layers.L3_visual.providers import registry
from layers.L3_visual.providers.base import VideoAttempt, VideoResult

log = logging.getLogger(__name__)

# A provider needs this many measured runs before a price change is suggested.
MIN_SAMPLES = 5
# Within this band the quote is considered right.
TOLERANCE = 0.10


def _money(value: float | Decimal | None) -> Decimal | None:
    return None if value is None else Decimal(str(round(float(value), 4)))


async def record(
    conversation_id: str,
    *,
    provider: str,
    model: str = "",
    duration_sec: int = 0,
    quoted_cny: float,
    actual_cny: float | None = None,
    kind: str = "clip",
    factory=None,
) -> None:
    try:
        async with (factory or connection.get_session_factory())() as db:
            owner = (await db.execute(
                select(WebProject).where(WebProject.conversation_id == conversation_id).limit(1)
            )).scalar_one_or_none()
            db.add(CostRecord(
                workspace_id=(owner.workspace_id if owner else None) or current_workspace(),
                project_id=owner.id if owner else None,
                conversation_id=conversation_id[:64],
                kind=kind,
                provider=(provider or "")[:32],
                model=(model or "")[:64],
                duration_sec=int(duration_sec or 0),
                quoted_cny=_money(quoted_cny) or Decimal(0),
                actual_cny=_money(actual_cny),
                verified=actual_cny is not None,
            ))
            await db.commit()
    except Exception as exc:
        log.warning("cost record failed provider=%s error=%s", provider, type(exc).__name__)


async def record_video(conversation_id: str, result: VideoResult, provider: str, duration: int) -> None:
    """Compare provider video charges only. User quotes and settlement live in usage_charges."""
    attempts = getattr(result, "video_attempts", None)
    if not attempts:
        # Without receipts, extra_attempts cannot distinguish images from videos.
        measured = not getattr(result, "cost_is_estimate", True) and not getattr(result, "extra_attempts", 0)
        attempts = [VideoAttempt(provider, getattr(result, "model", ""), duration,
                                 getattr(result, "cost_cny", None) if measured else None,
                                 getattr(result, "tier", ""))]
    groups = defaultdict(list)
    for attempt in attempts:
        groups[attempt.provider or provider, attempt.model].append(attempt)
    for (name, model), group in groups.items():
        # A fallback without a bill does not invalidate another provider's measured cost.
        complete = all(a.actual_cny is not None for a in group)
        await record(
            conversation_id, provider=name, model=model, duration_sec=duration,
            quoted_cny=sum(registry.estimate_cost(name, a.duration_sec or duration, a.tier) for a in group),
            actual_cny=sum(a.actual_cny for a in group) if complete else None,
        )


def summarize(rows: Iterable[Any]) -> list[dict[str, Any]]:
    """Per provider: how many runs, how many were measured, and real vs. quoted on those."""
    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        g = groups.setdefault(row.provider, {
            "provider": row.provider, "runs": 0, "verified": 0,
            "quoted_cny": Decimal(0), "verified_quoted_cny": Decimal(0), "actual_cny": Decimal(0),
        })
        g["runs"] += 1
        g["quoted_cny"] += Decimal(row.quoted_cny or 0)
        if row.verified and row.actual_cny is not None:
            g["verified"] += 1
            g["verified_quoted_cny"] += Decimal(row.quoted_cny or 0)
            g["actual_cny"] += Decimal(row.actual_cny)
    out = []
    for g in sorted(groups.values(), key=lambda x: x["provider"]):
        quoted, actual = g["verified_quoted_cny"], g["actual_cny"]
        ratio = float(actual / quoted) if g["verified"] and quoted > 0 else None
        if ratio is None:
            advice = "没有接口回传的实际用量，只能按报价记账"
        elif g["verified"] < MIN_SAMPLES:
            advice = f"实测 {g['verified']} 次，满 {MIN_SAMPLES} 次再下结论"
        elif abs(actual - quoted) <= quoted * Decimal(str(TOLERANCE)):
            advice = "报价准确"
        else:
            advice = f"实际是报价的 {ratio:.0%}，建议单价乘以 {ratio:.2f}"
        out.append({
            "provider": g["provider"],
            "runs": g["runs"],
            "verified": g["verified"],
            "quoted_cny": round(float(g["quoted_cny"]), 2),
            "verified_quoted_cny": round(float(quoted), 2),
            "actual_cny": round(float(actual), 2),
            "gap_cny": round(float(actual - quoted), 2),
            "ratio": round(ratio, 3) if ratio is not None else None,
            "advice": advice,
        })
    return out


async def report(*, factory=None) -> dict[str, Any]:
    async with (factory or connection.get_session_factory())() as db:
        rows = (await db.execute(select(CostRecord))).scalars().all()
    return {"providers": summarize(rows), "min_samples": MIN_SAMPLES, "tolerance": TOLERANCE}
