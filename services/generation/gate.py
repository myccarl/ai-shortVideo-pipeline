"""Shared concurrency gate across all generation channels (Feishu & Web).

Round 0 / Round W keep the global Semaphore(1) serialization; per-user queuing
is deferred to Round 5.
"""
from __future__ import annotations

import asyncio

BUSY_MESSAGE = "有任务进行中，请稍候"

_generation_semaphore = asyncio.Semaphore(1)


def get_generation_semaphore() -> asyncio.Semaphore:
    """Return the process-wide generation concurrency gate."""
    return _generation_semaphore
