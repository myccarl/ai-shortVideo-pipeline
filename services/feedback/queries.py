"""Read helpers: each import adds a snapshot, so readers must use the latest one only."""
from __future__ import annotations

from sqlalchemy import Select, func, select

from db.models import VideoMetric


def latest_metric_ids() -> Select:
    """IDs of the newest VideoMetric row per (video, platform).

    Use as ``.where(VideoMetric.id.in_(latest_metric_ids()))`` so a weekly re-import
    does not count the same video once per snapshot.
    """
    rn = (
        func.row_number()
        .over(
            partition_by=(VideoMetric.video_id, VideoMetric.platform),
            order_by=(VideoMetric.created_at.desc(), VideoMetric.id.desc()),
        )
        .label("rn")
    )
    ranked = select(VideoMetric.id.label("metric_id"), rn).subquery()
    return select(ranked.c.metric_id).where(ranked.c.rn == 1)
