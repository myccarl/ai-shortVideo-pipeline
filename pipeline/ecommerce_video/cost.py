"""单条成片成本账本 + 预算守卫。金额为估算值，单价在 settings 中配置。"""
from __future__ import annotations

import hashlib
from dataclasses import asdict

from config.settings import get_settings
from pipeline.ecommerce_video.models import CostItem


class CostLedger:
    def __init__(self, budget: float | None = None, items: list[dict] | None = None):
        cfg = get_settings()
        self.budget = budget if budget is not None else cfg.product_budget_cny
        self.items: list[CostItem] = [CostItem(**i) for i in (items or [])]

    @property
    def total(self) -> float:
        return round(sum(i.amount for i in self.items), 4)

    def add(self, kind: str, amount: float, note: str = "") -> None:
        self.items.append(CostItem(kind=kind, amount=round(amount, 4), note=note))

    def record_video(self, provider: str, task_id: str, amount: float, note: str) -> int:
        """One charge per provider task, including across manifest reloads."""
        key = hashlib.sha256(f"{provider}\0{task_id}".encode()).hexdigest() if task_id else ""
        if key:
            for index, item in enumerate(self.items):
                if item.kind == "video" and item.task_key == key:
                    if item.amount != round(amount, 4):
                        raise ValueError("同一视频任务返回了不同费用，请核对原账单")
                    return index
        self.items.append(CostItem("video", round(amount, 4), note, key))
        return len(self.items) - 1

    def can_afford(self, amount: float, reserve: float = 0.0) -> bool:
        """在为后续镜头预留 reserve 的前提下，是否还能花 amount。"""
        return self.total + amount + reserve <= self.budget + 1e-9

    # ── 常用单价 ──
    @staticmethod
    def video_cost(duration_sec: int, provider: str | None = None) -> float:
        """电商新管线：按视频模型注册表的单价估算（时长会按模型能力修正）。"""
        from layers.L3_visual.providers import registry

        return registry.estimate_cost(provider, duration_sec)

    @staticmethod
    def image_cost() -> float:
        return get_settings().product_image_cost

    @staticmethod
    def tts_cost(chars: int) -> float:
        return chars * get_settings().product_tts_cost_per_char

    @staticmethod
    def llm_cost(calls: int = 1) -> float:
        return calls * get_settings().product_llm_cost_per_call

    def summary(self) -> dict:
        by_kind: dict[str, float] = {}
        for i in self.items:
            by_kind[i.kind] = round(by_kind.get(i.kind, 0) + i.amount, 4)
        return {"total": self.total, "budget": self.budget, "by_kind": by_kind,
                "items": [asdict(i) if i.task_key else {"kind": i.kind, "amount": i.amount, "note": i.note}
                          for i in self.items]}
