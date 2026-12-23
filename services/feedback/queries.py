"""Read helpers: each import adds a snapshot, so readers must use the latest one only."""
from __future__ import annotations

from sqlalchemy import Select, func, select

from db.models import VideoMetric, VideoRecord, WebProject
from services.accounts.context import current_workspace


def scoped_videos() -> Select:
    """An unassigned or ambiguously linked legacy video stays out of imports and learning."""
    workspace = current_workspace()
    conflict = select(WebProject.id).where(
        WebProject.last_video_id == VideoRecord.id, WebProject.workspace_id != workspace
    ).correlate(VideoRecord).exists()
    return select(VideoRecord.id).where(VideoRecord.workspace_id == workspace, ~conflict).correlate(None)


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
    ranked = select(VideoMetric.id.label("metric_id"), rn).where(VideoMetric.video_id.in_(scoped_videos())).subquery()
    return select(ranked.c.metric_id).where(ranked.c.rn == 1)
