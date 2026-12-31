"""Kling video settlement. Never infer a refund from a task status or an empty bill."""
from __future__ import annotations

from decimal import Decimal, DecimalException
from urllib.parse import urlsplit

from config.settings import Settings
from layers.L3_visual.providers.task_receipt import PaidTask


def _number(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, float, int, Decimal)):
        raise ValueError
    number = Decimal(str(value))
    if not number.is_finite() or number < 0:
        raise ValueError
    return number


def _legacy_rows(data: dict, cfg: Settings) -> list[dict]:
    rows = []
    units = data.get("final_unit_deduction")
    if units is not None:
        rows.append({"charge_type": "unit", "amount": units})
    balance = data.get("final_balance_deduction")
    if balance is not None:
        if not isinstance(balance, dict):
            raise ValueError
        # The legacy API may omit currency. Only infer it for the known regional endpoints.
        currency = balance.get("currency")
        if currency is None:
            currency = {"api-beijing.klingai.com": "CNY", "api-singapore.klingai.com": "USD"}.get(
                urlsplit(cfg.kling_base_url).hostname)
        rows.append({"charge_type": "cash", "currency": currency, "amount": balance.get("quota")})
    return rows


def _total(rows: list[dict], cfg: Settings) -> float | None:
    if not rows:
        return None
    total = Decimal(0)
    for row in rows:
        amount = _number(row.get("amount"))
        if row.get("charge_type") == "unit" and row.get("package_type", "video") == "video":
            rate = cfg.kling_video_unit_cny
        elif row.get("charge_type") == "cash":
            rate = {"CNY": 1, "USD": cfg.usd_cny_rate}.get(row.get("currency"))
        else:
            return None
        if amount:
            if not rate:
                return None
            deduction = amount * _number(rate)
            if not deduction:
                return None
            total += deduction
    # The ledger stores four decimal places. Never turn a tiny deduction into a refund.
    rounded = total.quantize(Decimal("0.0001"))
    if (total and not rounded) or rounded >= 100_000_000:  # Numeric(12, 4)
        return None
    return float(rounded)


def record_billing(task: PaidTask, data: dict, cfg: Settings, *, legacy: bool = False) -> None:
    """Keep only billing evidence, never task inputs or expiring download URLs."""
    rows = []
    try:
        raw = _legacy_rows(data, cfg) if legacy else data.get("billing")
        if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
            raise ValueError
        fields = ("charge_type", "currency", "cash_type", "package_type", "amount")
        rows = [{key: item[key] for key in fields if key in item} for item in raw]
        if any(not isinstance(value, (str, int, float, type(None))) for row in rows for value in row.values()):
            rows = []
            raise ValueError
        cost = _total(rows, cfg)
    except (DecimalException, ValueError, TypeError, OverflowError):
        cost = None
    # A download retry can return a sparser response for the same task.
    if not rows and task.receipt.get("actual_cost_cny") is not None:
        return
    task.receipt.update(billing=rows, actual_cost_cny=cost)
