"""Round 2 Step 7: one place to estimate generation cost and enforce the project budget.

The default provider ("kling", legacy v2.5 turbo) keeps using the historical
``layers.L4_audio.cost_estimator`` numbers so existing Feishu captions do not change.
Every other provider is priced from the registry (unit price × clamped duration)
plus first-frame text-to-image calls and TTS characters.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

import layers.L4_audio.cost_estimator as legacy_cost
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


def estimate_clip_cost(
    provider: str | None,
    duration_sec: float | int,
    *,
    narration_chars: int = 0,
    quality: str = "standard",
    fresh_first_frame: bool = True,
    clip_no: int = 0,
) -> ClipCost:
    name = (provider or registry.default_provider_name()).strip().lower()
    cfg = get_settings()
    dur = registry.clamp_duration(name, duration_sec)
    video_n = _candidates("video_candidates")
    frame_n = _candidates("first_frame_candidates") if fresh_first_frame else 0
    if name == LEGACY_PROVIDER:
        base = legacy_cost.estimate_clip_cost(
            model="kling-v2-5-turbo",
            duration_sec=dur,
            quality=quality,
            narration_char_count=narration_chars,
        )
        # legacy number already contains one video + one first frame + TTS
        extra_frames = max(0, frame_n - 1) * float(cfg.image_cost_cny)
        extra_videos = max(0, video_n - 1) * float(registry.estimate_cost(name, dur))
        total = round(base + extra_frames + extra_videos, 2)
        return ClipCost(clip_no, name, dur, video=round(total - extra_frames, 2), first_frames=round(extra_frames, 2), tts=0.0, total=total)
    video = registry.estimate_cost(name, dur) * video_n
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
