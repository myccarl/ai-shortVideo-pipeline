"""Round 2 Step 7: one place to estimate generation cost and enforce the project budget.

Every provider is priced from the registry (official unit price × clamped duration)
plus first-frame text-to-image calls, TTS characters and the VL critic.
The per-clip cost line in Feishu messages for the default provider still uses the
historical ``layers.L4_audio.cost_estimator`` (see orchestrator), so it does not change.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from config.settings import get_settings
from layers.L3_visual.providers import registry

LEGACY_PROVIDER = "kling"


class BudgetExceeded(RuntimeError):
    def __init__(self, message: str, *, estimate: float, budget: float, spent: float = 0.0):
        super().__init__(message)
        self.estimate = estimate
        self.budget = budget
        self.spent = spent


@dataclass
class ClipCost:
    clip_no: int
    provider: str
    duration_sec: int
    video: float
    first_frames: float
    tts: float
    total: float


@dataclass
class CostEstimate:
    provider: str
    clips: list[ClipCost] = field(default_factory=list)
    postprod: float = 0.0
    total: float = 0.0
    budget: float = 0.0
    price_verified: bool = False

    @property
    def over_budget(self) -> bool:
        return self.budget > 0 and self.total > self.budget

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["over_budget"] = self.over_budget
        return d


def _candidates(attr: str) -> int:
    try:
        return max(1, int(getattr(get_settings(), attr, 1) or 1))
    except (TypeError, ValueError):
        return 1


def generated_frame_cost(result) -> float:
    """A missing receipt uses the quote. An explicit zero is a free frame."""
    unit = get_settings().image_cost_cny
    charges = getattr(result, "frame_charges_cny", None)
    if not charges:
        return getattr(result, "generated_frame_count", 0) * unit
    return sum(unit if amount is None else amount for amount in charges)


def estimate_clip_cost(
    provider: str | None,
    duration_sec: float | int,
    *,
    narration_chars: int = 0,
    quality: str = "standard",
    fresh_first_frame: bool = True,
    single_video: bool = False,
    clip_no: int = 0,
) -> ClipCost:
    name = (provider or registry.default_provider_name()).strip().lower()
    cfg = get_settings()
    dur = registry.clamp_duration(name, duration_sec)
    video_n = 1 if single_video else _candidates("video_candidates")
    frame_n = _candidates("first_frame_candidates") if fresh_first_frame else 0
    video = registry.estimate_cost(name, dur, quality) * video_n
    frames = float(cfg.image_cost_cny) * frame_n
    tts = float(cfg.tts_cost_cny_per_char) * max(0, narration_chars)
    total = round(video + frames + tts, 2)
    return ClipCost(clip_no, name, dur, round(video, 2), round(frames, 2), round(tts, 4), total)


def estimate_plan_cost(clips: list[dict[str, Any]], provider: str | None = None) -> CostEstimate:
    name = (provider or registry.default_provider_name()).strip().lower()
    cfg = get_settings()
    est = CostEstimate(provider=name, budget=float(cfg.project_budget_cny or 0))
    try:
        est.price_verified = registry.get_capabilities(name).price_verified
    except KeyError:
        est.price_verified = False
    for i, c in enumerate(clips):
        est.clips.append(
            estimate_clip_cost(
                name,
                c.get("duration_sec", 5),
                narration_chars=len(str(c.get("narration_segment") or "")),
                quality=str(c.get("quality") or "standard"),
                fresh_first_frame=not c.get("frame_pick"),
                single_video=bool(c.get("single_video")),
                clip_no=int(c.get("clip_no") or i + 1),
            )
        )
    est.postprod = round(float(cfg.vl_critic_cost_cny), 2)
    est.total = round(sum(c.total for c in est.clips) + est.postprod, 2)
    return est


def check_budget(estimate_total: float, *, spent: float = 0.0) -> None:
    budget = float(get_settings().project_budget_cny or 0)
    if budget > 0 and spent + estimate_total > budget:
        raise BudgetExceeded(
            f"预估费用 ¥{spent + estimate_total:.2f} 超过项目预算 ¥{budget:.2f}",
            estimate=estimate_total,
            budget=budget,
            spent=spent,
        )
