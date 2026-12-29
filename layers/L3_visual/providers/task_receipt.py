"""Resumable video tasks. Retrying a known task can only poll, never submit."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
from pathlib import Path

from layers.L3_visual.providers.base import ProviderPendingError

log = logging.getLogger(__name__)

RESUMABLE_PROVIDERS = ("openrouter", "wanyou", "imagineart", "fliq")


def file_sha256(path: str) -> str:
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def payload_sha256(encoded: str) -> str:
    """Digest the actual uploaded bytes, even if the file changes while polling."""
    return hashlib.sha256(base64.b64decode(encoded.split(",", 1)[-1])).hexdigest()


def read_task(path: Path, provider: str, task_id: str | None = None) -> dict:
    try:
        row = json.loads(path.read_bytes())
    except (OSError, ValueError):
        row = None
    if (not isinstance(row, dict) or row.get("provider") != provider
            or not isinstance(row.get("task_id"), str) or not row["task_id"].strip()
            or task_id is not None and row["task_id"] != task_id
            or row.get("status") not in ("submitted", "completed", "succeeded", "downloaded", "processing", "running", "queued")):
        raise ProviderPendingError(f"{provider} 已发视频任务凭据不完整或不匹配，请核对任务和费用")
    return row


def archive_failed(receipt_path: str, receipt: dict, error: Exception) -> None:
    """The job is over but may be on the bill: keep its receipt, out of the way of the next submission."""
    task = re.sub(r"[^\w.-]", "_", receipt["task_id"])
    record = {**receipt, "status": "failed", "last_error": str(error)}
    try:
        Path(f"{receipt_path}.{task}.failed").write_text(json.dumps(record, indent=2), encoding="utf-8")
        os.remove(receipt_path)
    except OSError as exc:
        # The old receipt still stands, so a rerun asks for this job again and buys nothing.
        log.warning("[receipt] 失败任务 %s 的凭据没能归档：%s", receipt["task_id"], exc)


def find_task(output: Path) -> dict:
    matches = [(p, name) for name in RESUMABLE_PROVIDERS
               if (p := Path(f"{output}.{name}.json")).exists()]
    if len(matches) > 1:
        raise ProviderPendingError("同一候选片有多个视频任务，请核对任务和费用")
    return read_task(*matches[0]) if matches else {}
