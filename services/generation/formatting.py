"""Channel-neutral formatting adapters for generation orchestration.

Bridges existing layer formatters so orchestrator.py stays free of
channel-specific identifiers while preserving exact message text.
"""
from __future__ import annotations

from layers.L2_creative.rating_service import ScoreOutcome
from layers.L4_audio.visual_planner import ClipPlan, format_plan_for_feishu
from layers.L5_postprod.av_sync import AvSyncReport


def format_duration_plan(clip_plans: list[ClipPlan]) -> str:
    return format_plan_for_feishu(clip_plans)


def format_av_sync_summary(report: AvSyncReport) -> str:
    return report.to_feishu_line()


def format_score_summary(outcome: ScoreOutcome) -> str:
    return outcome.to_feishu_line()
