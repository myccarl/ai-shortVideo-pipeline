"""Resumable video tasks. Retrying a known task can only poll, never submit."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from layers.L3_visual.providers.base import ProviderPendingError, ProviderTaskFailedError

log = logging.getLogger(__name__)

RESUMABLE_PROVIDERS = (
    "openrouter", "wanyou", "imagineart", "fliq", "kling", "kling3", "kling4_flash", "atlascloud", "muapi", "uberllm",
    "loopling")


def file_sha256(path: str) -> str:
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def payload_sha256(encoded: str) -> str:
    """Digest the actual uploaded bytes, even if the file changes while polling."""
    return hashlib.sha256(base64.b64decode(encoded.split(",", 1)[-1])).hexdigest()


def read_task(path: Path, provider: str, task_id: str | None = None, *, missing_ok: bool = False) -> dict:
    try:
        row = json.loads(path.read_bytes())
    except FileNotFoundError:
        if missing_ok:
            return {}
        row = None
    except (OSError, ValueError, RecursionError) as exc:
        raise ProviderPendingError(f"{provider} 视频任务凭据无法读取，请核对任务和费用") from exc
    if (not isinstance(row, dict) or row.get("provider") != provider
            or not isinstance(row.get("task_id"), str) or not row["task_id"].strip()
            or task_id is not None and row["task_id"] != task_id
            or row.get("status") not in ("submitted", "completed", "succeeded", "downloaded", "processing", "running", "queued")):
        raise ProviderPendingError(f"{provider} 已发视频任务凭据不完整或不匹配，请核对任务和费用")
    cost = row.get("actual_cost_cny")
    if cost is not None and (type(cost) not in (int, float) or not 0 <= cost < 100_000_000):
        raise ProviderPendingError(f"{provider} 视频费用凭据异常，请核对任务和费用", row["task_id"])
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


@dataclass
class PaidTask:
    path: Path
    receipt: dict

    @property
    def id(self) -> str:
        return self.receipt.get("task_id", "")

    def accepted(self, task_id: str, images: list[str]) -> None:
        """``images``: the digests of the pictures that were sent, the first frame first."""
        self.save(task_id=task_id, status="submitted", submitted_images=images)

    def save(self, **fields: object) -> None:
        self.receipt.update(fields)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = Path(f"{self.path}.tmp")
        part.write_text(json.dumps(self.receipt, indent=2), encoding="utf-8")
        os.replace(part, self.path)


def _open_task(path: Path, provider: str, fingerprint: str) -> dict:
    # A worker may have died after acceptance but before the atomic rename.
    try:
        Path(f"{path}.tmp").stat()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ProviderPendingError(f"{provider} 无法检查临时任务凭据，请核对任务和费用") from exc
    else:
        raise ProviderPendingError(f"{provider} 视频任务凭据写入中断，请核对任务和费用")

    row = read_task(path, provider, missing_ok=True)
    if not row:
        return {}
    key = row.get("request_fingerprint")
    if (row["status"] not in ("submitted", "completed") or not isinstance(key, str)
            or not re.fullmatch(r"[a-f0-9]{64}", key)
            or (row["status"] == "completed" and not re.fullmatch(r"[a-f0-9]{64}", str(row.get("video_sha256"))))):
        raise ProviderPendingError(f"{provider} 视频任务凭据不完整，请核对任务和费用", row["task_id"])
    return row if row["status"] == "submitted" and key == fingerprint else {}


@asynccontextmanager
async def paid_task(
    provider: str, output_path: str, request: dict, existing_task: str | None = None,
) -> AsyncIterator[PaidTask]:
    """One paid video, from its submission to the saved clip.

    Submit only when the task has no ``id`` yet, and call ``accepted`` as soon as there is one: the receipt is on
    disk before the first poll. From then on every error but a failed job leaves it open, and the same request, or
    ``existing_task``, asks for that job again instead of buying another.

    ``request`` names the first frame by its file: a film that was cut off draws it again, into the same file.
    """
    path = Path(f"{output_path}.{provider}.json")
    fingerprint = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    receipt = (read_task(path, provider, existing_task) if existing_task is not None
               else _open_task(path, provider, fingerprint))
    task = PaidTask(path, receipt or {"provider": provider, "request_fingerprint": fingerprint})
    try:
        yield task
        task.save(status="completed", video_sha256=file_sha256(output_path))
    except Exception as exc:
        if not task.id:
            raise
        if isinstance(exc, ProviderTaskFailedError):
            exc.actual_cny = task.receipt.get("actual_cost_cny")
            archive_failed(str(path), task.receipt, exc)
            raise
        error = str(exc) or type(exc).__name__
        with suppress(OSError):  # a full disk must not send the shot to the next model
            task.save(last_error=error)
        raise ProviderPendingError(
            f"{provider} 任务 {task.id} 的视频还没取回：{error}", task.id,
            actual_cny=task.receipt.get("actual_cost_cny"),
        ) from exc


def find_task(output: Path) -> dict:
    matches = [row for name in RESUMABLE_PROVIDERS
               if (row := read_task(Path(f"{output}.{name}.json"), name, missing_ok=True))]
    if len(matches) > 1:
        raise ProviderPendingError("同一候选片有多个视频任务，请核对任务和费用")
    return matches[0] if matches else {}
