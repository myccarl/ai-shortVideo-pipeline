"""Canonical Clip status enum shared across orchestrator, persistence, and Web UI."""
from __future__ import annotations

from enum import Enum


class ClipStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    WAITING_REVIEW = "waiting_review"
    GENERATED = "generated"
    DIRTY = "dirty"
    LOCKED = "locked"
    DONE = "done"
    CANCELLED = "cancelled"
    FAILED = "failed"


CLIP_STATUS_LABELS: dict[str, str] = {
    ClipStatus.PENDING.value: "待生成",
    ClipStatus.IN_PROGRESS.value: "生成中",
    ClipStatus.WAITING_REVIEW.value: "待审核",
    ClipStatus.GENERATED.value: "待审核",
    ClipStatus.DIRTY.value: "需重审",
    ClipStatus.LOCKED.value: "已通过",
    ClipStatus.DONE.value: "已通过",
    ClipStatus.CANCELLED.value: "已取消",
    ClipStatus.FAILED.value: "失败",
}
