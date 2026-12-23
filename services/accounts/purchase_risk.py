"""Attempt-level facts shared by batch recovery and workspace reservations."""
from __future__ import annotations

from sqlalchemy import select

from db.models import ExperimentBatch, ExperimentBatchAction


def billing_flags(item: dict) -> tuple[bool, bool, bool]:
    status = str(item.get("billing_status") or "").strip().lower()
    return (
        item.get("charged") is True or status == "charged",
        item.get("refunded") is True or status in ("refunded", "reversed", "voided"),
        item.get("charged") is False or status in ("not_billed", "unbilled"),
    )


def closed_without_delivery(previous: dict) -> bool:
    # Older attempts may only carry the provider status, not closed_reason.
    return (previous.get("closed_reason") == "not_submitted"
            or previous.get("provider_poll_status") in ("not_submitted", "failed", "cancelled"))


def contradicts_closure(previous: dict, item: dict) -> bool:
    """A completed task contradicts non-acceptance even without a debit flag."""
    return closed_without_delivery(previous) and (
        str(item.get("status") or "").strip().lower() in ("succeeded", "completed")
    )


def disputed_attempt(prev: dict) -> bool:
    if prev.get("billing_reversed") is True or prev.get("billing_proof") == "refunded":
        return False
    if (prev.get("billing_conflict") or prev.get("billing_proof") == "conflict"
            or prev.get("billing_confirmed_charged") is True):
        return True
    tid = prev.get("provider_task_id")
    return any(
        isinstance(item, dict) and tid and item.get("id") == tid
        and (billing_flags(item)[0] or contradicts_closure(prev, item))
        for item in prev.get("late_receipts") or ()
    )


def historical_dispute(receipt: dict | None) -> bool:
    rec = receipt or {}
    return bool(rec.get("history_billing_conflict") or any(
        disputed_attempt(prev) for prev in rec.get("attempts") or ()
    ))


def needs_projection(outcome: dict, receipt: dict) -> bool:
    # Pre-upgrade rows may lack the entire risk projection or only the
    # conflict flag for a late completion without a billing field.
    missing = outcome.get("additional_risk_cny") is None or not receipt.get("history_billing_conflict")
    return missing and historical_dispute(receipt)


async def unprojected_batches(db, workspace_id: str | None = None) -> set[str]:
    """Read committed evidence without waiting on a busy batch row."""
    b, a = ExperimentBatch, ExperimentBatchAction
    query = select(b.id, b.outcome, a.receipt).join(a, a.batch_id == b.id).where(
        a.kind == "video", a.receipt["attempts"][0].as_string().is_not(None),
        b.outcome["additional_risk_cny"].as_float().is_(None)
        | a.receipt["history_billing_conflict"].as_boolean().is_not(True),
    )
    if workspace_id is not None:
        query = query.where(b.workspace_id == workspace_id)
    return {bid for bid, outcome, rec in await db.execute(query) if needs_projection(outcome or {}, rec)}
