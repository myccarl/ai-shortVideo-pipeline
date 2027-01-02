"""One durable record per video attempt, independent of whether the editor selects it."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from layers.L3_visual.providers.base import (
    ProviderNotOrderedError,
    ProviderPendingError,
    ProviderSpecError,
    ProviderTaskFailedError,
    VideoResult,
)
from layers.L3_visual.providers.task_receipt import find_task
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.models import Shot
from pipeline.ecommerce_video.receipt import digest


def candidate(folder: Path, shot: Shot, attempt: int) -> Path:
    return folder / f"shot{shot.index:02d}_try{attempt}.mp4"


def has_task(folder: Path, shot: Shot) -> bool:
    return bool(shot.video_tasks or shot.clip_receipt or shot.clip_path
                or any(folder.glob(f"shot{shot.index:02d}_try*.mp4*")))


def _match(row: dict, saved: dict) -> None:
    if row.get("task_id") and (saved.get("task_id") != row["task_id"]
                               or saved.get("provider") != row["provider"]):
        raise ProviderPendingError("原视频任务号丢失或不匹配，请核对任务和费用，已停止重新提交")


def _receipt(row: dict, saved: dict, result: VideoResult | None) -> dict:
    """Only bind the first submission. A legacy poll supplies no proof of the inputs."""
    inputs = dict(row.get("inputs") or {})
    if saved:
        images = saved.get("submitted_images")
        if inputs.get("method") == "references":  # sent without a first frame
            return inputs if images == list(inputs["references"].values()) else {}
        if not isinstance(images, list) or not images or images[0] != inputs.get("first_frame_sha256"):
            return {}
        if images[1:] != list(inputs.get("references", {}).values()):
            inputs["references"] = {}
    elif getattr(result, "ref_images_used", None) == 0:
        inputs["references"] = {}
    return inputs


def _returned(shot: Shot, row: dict, cand: Path, saved: dict, result: VideoResult | None,
              ledger: CostLedger, save: Callable[[], None]) -> None:
    # The sidecar may have reached disk before the process died, even before
    # the adapter returned. Atomically pair the candidate with its one charge.
    returned_id = getattr(result, "task_id", "")
    if saved and returned_id and returned_id != saved["task_id"]:
        raise ProviderPendingError("视频返回的任务号与发单记录不符，请核账")
    task_id = saved.get("task_id") or returned_id
    provider = saved.get("provider") or getattr(result, "provider", "") or row["provider"]
    actual = saved.get("actual_cost_cny")
    if result is not None and not getattr(result, "cost_is_estimate", True):
        actual = result.cost_cny
    amount = row["estimate"] if actual is None else actual
    label = "预估" if actual is None else f"实际，预估 ¥{row['estimate']:.2f}"
    note = f"shot{shot.index} 图生视频 第{row['attempt']}次（{label}）"
    charge = ledger.record_video(provider, task_id, amount, note)
    row.update(state="received", provider=provider, task_id=task_id, charge_index=charge,
               amount=ledger.items[charge].amount, inputs=_receipt(row, saved, result))
    try:
        row["clip_sha256"] = saved.get("video_sha256") or digest(cand)
    finally:
        save()


async def acquire(shot: Shot, cand: Path, *, attempt: int, provider: str, inputs: dict, estimate: float,
                  reserve: float, ledger: CostLedger, save: Callable[[], None], generate: Callable) -> dict | None:
    """Return a paid candidate or None for a local pan. Never re-submit an ambiguous attempt."""
    row = shot.video_tasks[attempt - 1] if len(shot.video_tasks) >= attempt else None
    if row:
        if row["state"] == "received":
            index = row.get("charge_index")
            if (not isinstance(index, int) or not 0 <= index < len(ledger.items)
                    or ledger.items[index].kind != "video" or ledger.items[index].amount != row.get("amount")):
                raise ValueError("已取回视频的费用断点不匹配，请核对视频任务和费用")
            return row
        if row["state"] == "failed":
            return None
        if row["state"] not in ("pending", "submitting"):
            raise ValueError("视频断点状态异常，请核对原任务")
    saved = find_task(cand)
    if row:
        _match(row, saved)
        if not saved and row["state"] == "submitting":
            raise ProviderPendingError("视频提交结果未知，请核对原任务和费用，已停止重发")
    else:
        if not saved and (cand.exists() or shot.clip_path or shot.clip_receipt):
            raise ValueError(f"镜头 {shot.index + 1} 缺少可核实的视频断点，请核对原片和费用")
        if not saved and not ledger.can_afford(estimate, reserve):
            shot.fallback = shot.fallback or "budget_ken_burns"
            return None
        # An old sidecar is still retrievable, but today's frame cannot be
        # signed retroactively as the one that generated that video.
        row = {"attempt": attempt, "state": "submitting", "provider": provider,
               "inputs": {} if saved else inputs, "estimate": estimate}
        shot.video_tasks.append(row)
        shot.attempts = attempt
        save()
    if saved:
        row.update(provider=saved["provider"], task_id=saved["task_id"])
        if saved["status"] in ("completed", "downloaded") and saved.get("video_sha256"):
            _returned(shot, row, cand, saved, None, ledger, save)
            return row

    retry = bool(saved) or row["state"] == "pending"
    try:
        result = await generate(row["provider"], row.get("task_id", "") if retry else None)
    except ProviderPendingError:
        row["state"] = "pending"
        saved = find_task(cand)
        _match(row, saved)
        if saved:
            row.update(provider=saved["provider"], task_id=saved["task_id"])
        save()
        raise
    except Exception as exc:
        failed = isinstance(exc, ProviderTaskFailedError)
        if not failed and (retry or find_task(cand)):
            raise  # Never fall back or rebill a task that was already accepted.
        if isinstance(exc, ProviderSpecError):
            shot.video_tasks.pop()  # Rejected before submission.
            shot.attempts -= 1
            save()
            raise
        # The registry wraps the model's own error.
        nothing_ordered = isinstance(exc.__cause__, ProviderNotOrderedError)
        actual = exc.actual_cny if failed else 0.0 if nothing_ordered else None
        task_id = exc.task_id if failed else ""
        label = "待核实，按预估预留" if actual is None else "实际扣费"
        charge = ledger.record_video(row["provider"], task_id, row["estimate"] if actual is None else actual,
                                     f"shot{shot.index} 图生视频失败（{label}）")
        row.update(state="failed", charge_index=charge, amount=ledger.items[charge].amount,
                   **({"task_id": task_id} if task_id else {}))
        shot.fallback = "i2v_error"
        save()
        return None

    saved = find_task(cand)
    _match(row, saved)
    _returned(shot, row, cand, saved, result, ledger, save)
    return row
