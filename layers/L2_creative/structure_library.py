from __future__ import annotations

import logging
from collections import Counter

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import VideoMetric, VideoRecord
from services.feedback.queries import latest_metric_ids

log = logging.getLogger(__name__)


async def experiment_preferences(session, *, category: str, style: str, platform: str,
                                 account: str, simulated: bool = False) -> list[dict]:
    """Two projections of the same live evidence. No global memory writes or blind-review votes."""
    from datetime import datetime, timezone
    from db.models import ExperimentReport
    from services.accounts import context
    from services.generation import experiments

    if not experiments.insight_enabled():
        return []
    principal = context.current()
    scope = dict(category=category, style=style, platform=platform, account=account)
    if not all(scope.values()):
        return []
    results = await session.execute(select(ExperimentReport).filter_by(
        workspace_id=principal.workspace_id, actor=principal.user_id or "system",
        approval="approved", invalidated=False,
    ).where(ExperimentReport.expires_at > datetime.now(timezone.utc))
        .order_by(ExperimentReport.created_at.desc()))
    preferences = []
    for entry in results.scalars():
        if entry.scope != scope or entry.report["simulated"] != simulated:
            continue
        outcome = entry.report["decision"]
        winner = outcome["winner"]
        delta = outcome["relative_pp"][winner]
        preferences.append(dict(
            evidence_id=entry.id, experiment_id=entry.experiment_id, simulated=simulated, scope=scope,
            structure=entry.report["rows"][winner]["explanation"], preference=entry.report["suggestion"],
            why=f"{entry.report['name']} · {winner} 相对 R 完播率 {delta:+g} 个百分点，仅为观察关联",
        ))
    return preferences


def _derive_structure_label(narration: str, title: str) -> str:
    text = f"{title} {narration}"
    if any(k in text for k in ["为什么", "真相", "你知道吗", "想不到"]):
        return "hook-question-explain"
    if any(k in text for k in ["第一", "第二", "第三", "3个", "5个"]):
        return "listicle-breakdown"
    if any(k in text for k in ["故事", "后来", "直到", "那天"]):
        return "story-reveal"
    if any(k in text for k in ["结论", "所以", "本质", "核心"]):
        return "claim-proof-conclusion"
    return "hook-fact-comment"


async def build_structure_library(session: AsyncSession, limit: int = 20) -> list[dict]:
    """Build a lightweight reusable structure library from high-performing videos."""
    stmt = (
        select(VideoRecord, VideoMetric)
        .join(VideoMetric, VideoMetric.video_id == VideoRecord.id)
        .where(VideoMetric.id.in_(latest_metric_ids()))
        .order_by(desc(VideoMetric.views), desc(VideoMetric.engagement_rate), desc(VideoMetric.completion_rate))
        .limit(limit * 3)
    )
    result = await session.execute(stmt)
    rows = result.all()
    library: list[dict] = []
    seen: set[str] = set()
    for video, metric in rows:
        if video.id in seen:  # same video on several platforms: keep its best row
            continue
        seen.add(video.id)
        if len(library) >= limit:
            break
        structure = _derive_structure_label(video.narration or "", video.title or video.theme or "")
        library.append(
            {
                "video_id": video.id,
                "style_name": video.style_name,
                "theme": video.theme,
                "title": video.title,
                "structure": structure,
                "views": metric.views,
                "completion_rate": metric.completion_rate,
                "engagement_rate": metric.engagement_rate,
            }
        )
    return library


def summarize_structure_library(items: list[dict]) -> str:
    if not items:
        return "暂无可复用的爆款结构。"
    counts = Counter(item["structure"] for item in items if item.get("structure"))
    lines = ["高表现结构统计："]
    for name, count in counts.most_common(5):
        lines.append(f"- {name}: {count}")
    return "\n".join(lines)
