"""When a published video counts as viral (shared by manual entry and import)."""
from __future__ import annotations

VIRAL_MIN_VIEWS = 10_000
VIRAL_MIN_COMPLETION = 0.30
VIRAL_MIN_ENGAGEMENT = 0.05


def is_viral(views: int | None, completion_rate: float | None, engagement_rate: float | None) -> bool:
    return (
        (views or 0) >= VIRAL_MIN_VIEWS
        and (completion_rate or 0) >= VIRAL_MIN_COMPLETION
        and (engagement_rate or 0) >= VIRAL_MIN_ENGAGEMENT
    )
