"""Quick clips: one picture (two for a transition) plus an effect template make one video.

Each job is a folder ``<output_dir>/effects/<id>/`` with ``job.json``, the cropped pictures and
the video, like the product videos. It waits in the shared generation queue, and its price is
held for the month before anything is sent to a video model (see services/accounts/usage.py).

The model the user was quoted for is the only one tried: falling back to another one would
change the price after it was agreed.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from layers.L3_visual.providers import registry
from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError, ProviderTaskFailedError
from layers.L5_postprod.av_sync import probe_video_duration
from services.accounts import usage
from services.accounts.context import current_workspace, owned
from services.ecom import library, web_jobs
from services.effects import templates

log = logging.getLogger(__name__)

KIND = "effect"
ID_RE = re.compile(r"^fx_[0-9a-f]{10}$")
SIZES = {"9:16": (720, 1280), "1:1": (1080, 1080), "16:9": (1280, 720)}
MAX_SEC = 10
MIN_SIDE = 300
MAX_PIXELS = 60_000_000
MAX_NOTE = 300
RESUMABLE = {"failed", "pending", "interrupted"}
ACTIVE = {"queued", "running"}
STATUS_LABELS = web_jobs.STATUS_LABELS

_TASKS: dict[str, asyncio.Task] = {}


class EffectError(ValueError):
    """Bad request: nothing was started and nothing was charged."""


# ── what can be made, and for how much ───────────────────────────────────────


def durations(provider: str) -> list[int]:
    return [d for d in sorted(registry.get_capabilities(provider).durations) if 4 <= d <= MAX_SEC]


def prices(provider: str) -> dict[str, float]:
    return {str(d): round(registry.estimate_cost(provider, d), 2) for d in durations(provider)}


def _check(template_id: str, provider: str, duration: int, aspect: str, pictures: int) -> templates.EffectTemplate:
    template = templates.get(template_id)
    if template is None:
        raise EffectError("没有这个模板")
    try:
        caps = registry.get_capabilities(provider)
    except KeyError as exc:
        raise EffectError(f"未知的视频模型：{provider}") from exc
    if not registry.is_available(caps.name):
        raise EffectError(f"视频模型 {caps.label} 未配置密钥，不可用")
    if template.two_images and not caps.end_frame:
        raise EffectError(f"{caps.label} 不能指定结尾画面，做不了转场，请换一个模型")
    if duration not in durations(caps.name):
        raise EffectError(f"{caps.label} 不支持 {duration} 秒")
    if aspect not in SIZES:
        raise EffectError("画幅只能是 9:16、1:1 或 16:9")
    if pictures != (2 if template.two_images else 1):
        raise EffectError("这个模板要两张图：开头和结尾" if template.two_images else "请上传一张图片")
    return template


def _crop(name: str, data: bytes, aspect: str) -> bytes:
    """The picture cut to the video's shape around its center, as the page shows it."""
    if len(data) > web_jobs.MAX_IMAGE_BYTES:
        raise EffectError(f"{name}：图片超过 10MB")
    try:
        im = Image.open(io.BytesIO(data))
        if im.width * im.height > MAX_PIXELS:
            raise EffectError(f"{name}：图片尺寸太大")
        if min(im.size) < MIN_SIDE:
            raise EffectError(f"{name}：图片太小，短边至少 {MIN_SIDE} 像素")
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):  # transparent product cut-outs go on white
            im = im.convert("RGBA")
            im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im)
        out = io.BytesIO()
        ImageOps.fit(im.convert("RGB"), SIZES[aspect], Image.Resampling.LANCZOS).save(out, "JPEG", quality=93)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise EffectError(f"{name}：不是有效的图片文件") from exc
    return out.getvalue()


# ── files ────────────────────────────────────────────────────────────────────


def _folder(job_id: str) -> Path:
    return library._dir("effects", job_id, ID_RE)


def _load(job_id: str) -> dict:
    state = library._read(_folder(job_id) / "job.json")
    if not state or state.get("deleted") or not owned(state):
        raise library.LibraryNotFound(job_id)
    return state


def _save(job_id: str, **fields: Any) -> dict:
    path = _folder(job_id) / "job.json"
    state = {**library._read(path), **fields, "updated_at": library._now()}
    library._write(path, state)
    return state


def is_running(job_id: str) -> bool:
    task = _TASKS.get(job_id)
    return task is not None and not task.done()


def _status(state: dict) -> str:
    """Queued or running on disk without a live task means the server restarted meanwhile."""
    return "interrupted" if state["status"] in ACTIVE and not is_running(state["id"]) else state["status"]


def _public(state: dict) -> dict:
    status, base = _status(state), f"/api/v1/web/effects/jobs/{state['id']}"
    keys = ("id", "template_id", "title", "note", "provider", "duration_sec", "aspect_ratio", "price_cny",
            "error", "warnings", "has_audio", "created_at", "updated_at")
    done = status == "done"
    template = templates.get(state["template_id"])
    return {
        **{k: state.get(k) for k in keys},
        "status": status, "status_label": STATUS_LABELS.get(status, status),
        "cost_cny": round(float(state.get("spent_cny") or 0), 2),
        "two_images": bool(template and template.two_images),
        "retry_cny": 0.0 if status == "pending" else state["price_cny"],
        "resumable": status in RESUMABLE,
        "maybe_charged": status == "interrupted" and state["status"] == "running",
        "image_urls": [f"{base}/images/{i}" for i in range(state["pictures"])],
        "video_url": f"{base}/video" if done else "",
        "download_url": f"{base}/video?download=1" if done else "",
    }


def get(job_id: str) -> dict:
    return _public(_load(job_id))


def listing(limit: int = 60) -> list[dict]:
    items = []
    for folder in library._root("effects").iterdir():
        if folder.is_dir() and ID_RE.match(folder.name):
            state = library._read(folder / "job.json")
            if state and not state.get("deleted") and owned(state):
                items.append(state)
    items.sort(key=lambda s: s["created_at"], reverse=True)
    return [_public(s) for s in items[:limit]]


def image_path(job_id: str, index: int) -> Path | None:
    state = _load(job_id)
    path = _folder(job_id) / f"image_{index}.jpg"
    return path if 0 <= index < state["pictures"] and path.is_file() else None


def video_path(job_id: str) -> Path | None:
    state = _load(job_id)
    path = _folder(job_id) / str(state.get("video") or "none")
    return path if state["status"] == "done" and path.is_file() else None


def delete(job_id: str) -> None:
    if _status(_load(job_id)) in ACTIVE:
        raise EffectError("正在生成，完成后才能删除")
    _save(job_id, deleted=True)


# ── make ─────────────────────────────────────────────────────────────────────


async def create(*, template_id: str, provider: str, duration: int, aspect: str, note: str,
                 images: list[tuple[str, bytes]], agreed_cny: float) -> dict:
    template = _check(template_id, provider, duration, aspect, len(images))
    provider = registry.get_capabilities(provider).name
    price = prices(provider)[str(duration)]
    if price > agreed_cny + 0.005:
        raise EffectError(f"价格已变为 ¥{price:.2f}，请重新确认")
    cropped = [await asyncio.to_thread(_crop, name, data, aspect) for name, data in images]
    job_id = "fx_" + uuid.uuid4().hex[:10]
    await usage.reserve(KIND, job_id, price, title=template.title)
    try:
        folder = _folder(job_id)
        folder.mkdir(parents=True)
        for i, data in enumerate(cropped):
            (folder / f"image_{i}.jpg").write_bytes(data)
        _save(job_id, id=job_id, workspace_id=current_workspace(), template_id=template.id, title=template.title,
              note=library._clean(note, MAX_NOTE), provider=provider, duration_sec=duration, aspect_ratio=aspect,
              pictures=len(cropped), price_cny=price, spent_cny=0.0, attempt=1, status="queued", error="",
              warnings=[], has_audio=False, deleted=False, created_at=library._now())
    except Exception:
        await usage.release(KIND, job_id)
        raise
    return _start(job_id)


def _start(job_id: str) -> dict:
    _TASKS[job_id] = asyncio.create_task(_run(job_id), name=f"effect:{job_id}")
    return get(job_id)


async def retry(job_id: str, agreed_cny: float) -> dict:
    """Fetch the result of a submitted job for free, or pay for another attempt."""
    state = _load(job_id)
    status = _status(state)
    if status not in RESUMABLE:
        raise EffectError(f"当前状态（{STATUS_LABELS.get(status, status)}）不能重试")
    if status == "pending":
        _save(job_id, status="queued", error="", collecting=True)
        return _start(job_id)
    _check(state["template_id"], state["provider"], state["duration_sec"], state["aspect_ratio"], state["pictures"])
    price = prices(state["provider"])[str(state["duration_sec"])]
    if price > agreed_cny + 0.005:
        raise EffectError(f"价格已变为 ¥{price:.2f}，请重新确认")
    spent = float(state["spent_cny"])
    if status == "interrupted" and (state["status"] == "running" or state.get("collecting")):
        spent += float(state["price_cny"])  # it may have been submitted before the restart: count it
    # claim before the first await, so a double click cannot pay twice
    _save(job_id, status="queued", error="", spent_cny=spent, price_cny=price, attempt=state["attempt"] + 1,
          collecting=False)
    start = asyncio.Event()
    _TASKS[job_id] = asyncio.create_task(_run(job_id, start), name=f"effect:{job_id}")
    try:
        await usage.settle(KIND, job_id, spent)  # closes the hold of an interrupted run
        await usage.reserve(KIND, job_id, price, title=state["title"])
    except BaseException:
        _TASKS.pop(job_id).cancel()
        _save(job_id, status="failed", error=state.get("error") or "上次生成没有完成")
        raise
    start.set()
    return get(job_id)


def _prompt(template: templates.EffectTemplate, note: str) -> str:
    extra = f" Additional direction from the user: {note}" if note else ""
    return f"{template.prompt}{extra} Keep every face, product, logo and written word exactly as in the picture. No added text, no watermark."


async def _run(job_id: str, start: asyncio.Event | None = None) -> None:
    from services.generation.gate import get_generation_queue

    if start is not None:
        await start.wait()
    state = library._read(_folder(job_id) / "job.json")
    template = templates.get(state["template_id"])
    folder, spent = _folder(job_id), float(state["spent_cny"])
    collecting = bool(state.get("collecting"))  # its price is already counted: keep that if this fails too
    name = f"effect_{state['attempt']}.mp4"  # same name while collecting, so the provider finds its task
    out = folder / name
    try:
        async with get_generation_queue().slot(f"{KIND}:{job_id}", state.get("workspace_id"), state["title"]):
            _save(job_id, status="running")
            result = await registry.generate_video(
                image_path=str(folder / "image_0.jpg"),
                end_image_path=str(folder / "image_1.jpg") if state["pictures"] == 2 else None,
                prompt=_prompt(template, state["note"]),
                camera_control=template.camera,
                output_path=str(out),
                duration_sec=state["duration_sec"],
                aspect_ratio=state["aspect_ratio"],
                provider=state["provider"],
                allow_fallback=False,
            )
        spent += float(state["price_cny"] if result.cost_is_estimate and not result.cost_cny else result.cost_cny)
        if not out.is_file():
            raise RuntimeError("模型没有返回视频文件")
        plays = await asyncio.to_thread(probe_video_duration, str(out)) > 0
        _save(job_id, status="done", video=name, error="", spent_cny=spent, has_audio=bool(result.has_audio),
              warnings=[m for _, m in result.provider_warnings] + ([] if plays else ["视频文件可能不完整，请下载检查"]))
    except ProviderPendingError as exc:
        _save(job_id, status="pending", error=f"视频任务已提交，结果还没取回：{exc}")
        spent += float(state["price_cny"] if exc.actual_cny is None else exc.actual_cny)
    except ProviderSpecError as exc:
        spent += float(state["price_cny"]) if collecting else 0.0
        _save(job_id, status="failed", error=f"视频模型不支持这些参数：{exc}", spent_cny=spent)
    except asyncio.CancelledError:
        # leave "running" on disk: after a restart it shows as interrupted, and its price stays held
        raise
    except Exception as exc:  # noqa: BLE001 - shown on the page
        log.error("[特效] job=%s 失败：%s", job_id, exc, exc_info=True)
        # a job the model took and then failed may be charged too
        if isinstance(exc, ProviderTaskFailedError) and exc.actual_cny is not None:
            spent += exc.actual_cny
        elif collecting or isinstance(exc, ProviderTaskFailedError):
            spent += float(state["price_cny"])
        _save(job_id, status="failed", error=str(exc)[:500], spent_cny=spent)
    await usage.settle(KIND, job_id, spent)
