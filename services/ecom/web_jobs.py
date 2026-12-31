"""E-commerce product videos from the web workbench.

The pipeline itself (``pipeline/ecommerce_video``) is unchanged: it already keeps every
step in ``output/ecommerce/<job_id>/manifest.json`` and resumes without paying twice.
This module only adds what a browser needs around it:

* ``web_job.json`` next to the manifest: the request, status and error, so a job can be
  listed, shown and resumed after a page reload or a server restart;
* a background task per job that waits for the shared generation slot (one paid
  generation at a time, same as the rest of the workbench);
* progress derived from the manifest, and the final video checked before it is called done.

Jobs made with ``scripts/make_ecom_video.py`` show up too (read-only, from their report).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import time
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from config.settings import get_settings
from core.files import replace_file
from pipeline.ecommerce_video.guidance import CART, action_text
from services.accounts import usage
from services.accounts.context import current_workspace, owned

log = logging.getLogger(__name__)

MAX_IMAGES = 6
MAX_IMAGE_BYTES = 10 * 1024 * 1024
HARD_BUDGET_CAP_CNY = 50.0
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
TARGET_SECONDS = (0, 15, 30)
GUIDED_BUDGET_CNY = 20.0
CATEGORIES = ("", "apparel", "hard_goods")
JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")

# Statuses: queued -> running -> done | failed | pending (video task submitted, not back yet)
# waiting: a guided job stopped for the person (confirm the quote, or decide about a shot)
# "interrupted" is derived: queued/running on disk but no live task in this process.
RESUMABLE = {"failed", "pending", "interrupted"}
ACTIVE = {"queued", "running"}

STAGES: tuple[tuple[str, str], ...] = (
    ("understand", "理解商品"),
    ("assets", "清理素材"),
    ("script", "写带货脚本"),
    ("claims", "卖点校验"),
    ("voiceover", "逐镜配音"),
    ("frames", "生成首帧"),
    ("clips", "生成镜头视频"),
    ("assemble", "后期合成"),
)

_TASKS: dict[str, asyncio.Task] = {}
_CARD_TASKS: dict[str, asyncio.Task] = {}  # price cards re-rendered on a finished video
_FAKES_INSTALLED = False


class EcomJobError(ValueError):
    """Bad request: nothing was started and nothing was charged."""


@dataclass
class EcomJobSpec:
    title: str
    details: str
    price: str = ""
    price_note: str = ""
    cta: str = CART
    category: str = ""
    provider: str | None = None
    budget_cny: float = 15.0
    image_names: list[str] = field(default_factory=list)
    product_id: str | None = None    # saved product the photos came from (商品库)
    brand_kit_id: str | None = None  # brand kit applied to the finished video (品牌包)
    guided: bool = False             # quote first, stop and ask instead of retrying (引导模式)
    target_sec: int = 0              # wanted length, 0 = the playbook's own range


# ── paths & files ────────────────────────────────────────────────────────────


def jobs_root() -> Path:
    return Path(get_settings().output_dir) / "ecommerce"


def job_dir(job_id: str) -> Path:
    if not JOB_ID_RE.fullmatch(job_id or "") or (jobs_root() / job_id).is_symlink():
        raise EcomJobError("非法作业 ID")
    root = jobs_root().resolve()
    path = (root / job_id).resolve()
    if path.parent != root:
        raise EcomJobError("非法作业 ID")
    return path


@contextmanager
def job_lock(job_id: str, *, write: bool = False):
    """Nonblocking, per-open interprocess lock on the stable job directory.

    web_job.json itself is atomically replaced, so locking that inode would
    allow a second writer between phases. Readers never create lock files.
    """
    try:
        base = job_dir(job_id)
    except EcomJobError:
        raise HTTPException(404, "作业不存在") from None
    if jobs_root().is_symlink() or not base.is_dir():
        raise HTTPException(404, "作业不存在")
    busy = "带货作业正在更新或导入，请稍后重试"
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        open_folder = kernel.CreateFileW
        open_folder.restype = wintypes.HANDLE
        open_folder.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        # OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS. Sharing is scoped to
        # the directory handle; children can still be opened for rendering.
        # Every lock asks for read access: readers share it (1), a writer does
        # not, so a writer excludes all other locks. Both share write access
        # (2), because Windows opens the parent folder for writing to move a
        # file into place and would otherwise refuse our own atomic replaces.
        handle = open_folder(str(base), 0x80000000, 2 if write else 3, None, 3, 0x02000000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise HTTPException(409, busy)
        try:
            yield base
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    else:
        import fcntl

        with ExitStack() as stack:
            try:
                fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                stack.callback(os.close, fd)
                mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
            except OSError:
                raise HTTPException(409, busy) from None
            yield base


def _schedule(job_id: str, lock: ExitStack, *, card: bool = False) -> None:
    """Transfer the writer lock to the worker, including its time in the queue."""
    tasks, worker, prefix = (_CARD_TASKS, _run_card, "ecom-card") if card else (_TASKS, _run, "ecom")
    task = asyncio.create_task(worker(job_id), name=f"{prefix}:{job_id}")
    release = lock.pop_all().close
    task.add_done_callback(lambda _: release())  # also when cancelled before its first instruction
    tasks[job_id] = task


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    replace_file(tmp, path)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _update_state(job_id: str, **fields: Any) -> dict:
    path = job_dir(job_id) / "web_job.json"
    state = _read_json(path)
    # Keep retired versions in the same atomic write that replaces their
    # pointers. Legacy renders may only have the file, without a digest.
    for key in ("offer_card", "branded"):
        old = state.get(key)
        if key not in fields or not old or not old.get("video"):
            continue
        if old["video"] == (fields[key] or {}).get("video"):
            continue
        from pipeline.ecommerce_video.receipt import digest

        known = set(state.get("retired_video_hashes", []))
        known.update(old[k] for k in ("video_sha256", "base_sha256") if old.get(k))
        previous = resolve_job_file(job_id, old["video"])
        if previous:
            known.add(digest(previous))
        state["retired_video_hashes"] = sorted(known)
    state.update(fields, updated_at=_now())
    _write_json(path, state)
    return state


def resolve_job_file(job_id: str, raw_path: str | None) -> Path | None:
    """A file the pipeline recorded, only if it really lies inside the job directory."""
    if not raw_path:
        return None
    base = job_dir(job_id)
    raw = Path(raw_path)
    # The pipeline records paths under settings.output_dir, which may be relative to the cwd.
    options = [raw] if raw.is_absolute() else [raw, base / raw]
    for option in options:
        path = option.resolve()
        if base in path.parents and path.is_file():
            return path
    return None


# ── validation ───────────────────────────────────────────────────────────────


def _looks_like_image(head: bytes) -> bool:
    from layers.L3_visual.providers.safe_download import looks_like_image

    return looks_like_image(head)


def _clean(text: Any, max_len: int) -> str:
    return str(text or "").strip()[:max_len]


def check_budget(value: float) -> float:
    budget = float(value)
    if not math.isfinite(budget) or budget <= 0:
        raise EcomJobError("预算必须大于 0")
    if round(budget, 4) != budget:
        raise EcomJobError("预算最多保留四位小数")
    if budget > HARD_BUDGET_CAP_CNY:
        raise EcomJobError(f"单条预算不能超过 ¥{HARD_BUDGET_CAP_CNY:g}")
    return budget


def validate_request(
    *,
    title: str,
    details: str,
    images: list[tuple[str, bytes]],
    price: str = "",
    price_note: str = "",
    cta: str = "",
    category: str = "",
    provider: str | None = None,
    budget_cny: float | None = None,
    guided: bool = False,
    target_sec: int = 0,
) -> EcomJobSpec:
    title = _clean(title, 80)
    if not title:
        raise EcomJobError("请填写商品标题")
    details = _clean(details, 2000) or title
    if not images:
        raise EcomJobError("至少上传一张商品图")
    if len(images) > MAX_IMAGES:
        raise EcomJobError(f"最多 {MAX_IMAGES} 张商品图")
    for name, data in images:
        ext = Path(name).suffix.lower()
        if ext not in IMAGE_EXTS:
            raise EcomJobError(f"{name}：只支持 jpg / png / webp")
        if len(data) > MAX_IMAGE_BYTES:
            raise EcomJobError(f"{name}：图片超过 10MB")
        if not _looks_like_image(data[:16]):
            raise EcomJobError(f"{name}：不是有效的图片文件")
    if category not in CATEGORIES:
        raise EcomJobError("品类只能是服装（apparel）、硬货（hard_goods）或自动判断")
    if target_sec not in TARGET_SECONDS:
        raise EcomJobError("片长只能选 15 秒或 30 秒")
    if provider:
        from layers.L3_visual.providers import registry

        try:
            provider = registry.get_capabilities(provider).name
        except KeyError as exc:
            raise EcomJobError(f"未知的视频模型：{provider}") from exc
        if not registry.is_available(provider):
            raise EcomJobError(f"视频模型 {provider} 未配置密钥，不可用")
    cfg = get_settings()
    default_budget = GUIDED_BUDGET_CNY if guided else cfg.product_budget_cny
    budget = check_budget(budget_cny if budget_cny is not None else default_budget)
    return EcomJobSpec(
        title=title,
        details=details,
        price=_clean(price, 20),
        price_note=_clean(price_note, 20),
        cta=action_text("commerce", _clean(cta, 20)),
        category=category,
        provider=provider or None,
        budget_cny=budget,
        image_names=[_clean(Path(n).name, 120) for n, _ in images],
        guided=guided,
        target_sec=target_sec,
    )


# ── create / run / resume ────────────────────────────────────────────────────


def new_job_id() -> str:
    return "web-" + time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def _product_evidence(product_id, images):
    """Bind the visual version to the bytes uploaded, including custom image overrides."""
    from services.ecom import library
    from services.generation import subjects

    hashes = [hashlib.sha256(data).hexdigest() for _, data in images]
    version = ""
    if product_id:
        try:
            version = subjects._version(library.get_product(product_id), hashes)
        except library.LibraryNotFound:
            pass  # Historical/unlinked product. Do not infer a version from a display name.
    return {"product_digest": version, "product_image_hashes": hashes}


def create_job(spec: EcomJobSpec, images: list[tuple[str, bytes]], *, job_id: str | None = None,
               offer_card: dict | None = None) -> str:
    job_id = job_id or new_job_id()
    base = job_dir(job_id)
    # Never claim an existing CLI directory (including its manifest).
    base.mkdir(parents=True, exist_ok=False)
    upload = base / "upload"
    upload.mkdir()
    paths = []
    for i, (name, data) in enumerate(images):
        target = upload / f"img{i}{Path(name).suffix.lower()}"
        target.write_bytes(data)
        paths.append(str(target))
    _write_json(
        base / "web_job.json",
        {
            "job_id": job_id,
            "source": "web",
            "workspace_id": current_workspace(),
            "status": "queued",
            "spec": asdict(spec),
            "image_paths": paths,
            **_product_evidence(spec.product_id, images),
            "offer_card": {"spec": offer_card, "status": "waiting"} if offer_card else None,
            "error": "",
            "resumable": False,
            "created_at": _now(),
            "updated_at": _now(),
        },
    )
    return job_id


def _ensure_fakes() -> None:
    """WEB_FAKE_PIPELINE=1 runs the e-commerce pipeline on local fakes too (no paid calls)."""
    global _FAKES_INSTALLED
    from services.generation.fakes import is_fake_pipeline_enabled

    if is_fake_pipeline_enabled() and not _FAKES_INSTALLED:
        from pipeline.ecommerce_video import fakes

        fakes.install()
        _FAKES_INSTALLED = True


def queue_key(job_id: str) -> str:
    return f"ecom:{job_id}"


def _queue_status(job_id: str) -> dict | None:
    from services.generation.gate import get_generation_queue

    return get_generation_queue().status(queue_key(job_id))


def is_running(job_id: str) -> bool:
    task = _TASKS.get(job_id)
    return task is not None and not task.done()


async def _run(job_id: str) -> None:
    from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError
    from pipeline.ecommerce_video.guided import NeedsDecision
    from pipeline.ecommerce_video.models import ProductInput
    from pipeline.ecommerce_video.runner import run_ecom_video, web_writer_job
    from services.generation.gate import get_generation_queue

    state = _read_json(job_dir(job_id) / "web_job.json")
    spec = EcomJobSpec(**state["spec"])
    product = ProductInput(
        title=spec.title,
        details=spec.details,
        image_paths=state["image_paths"],
        price=spec.price,
        price_note=spec.price_note,
        cta_text=spec.cta,
        category_hint=spec.category,
        target_sec=spec.target_sec,
    )
    try:
        # waits its turn in the shared generation queue (status stays "queued" meanwhile)
        async with get_generation_queue().slot(queue_key(job_id), state.get("workspace_id"), spec.title):
            _update_state(job_id, status="running", error="", resumable=False)
            _ensure_fakes()
            token = web_writer_job.set(job_id)
            try:
                report = await run_ecom_video(product, job_id=job_id, budget=spec.budget_cny, provider=spec.provider,
                                              **({"guided": True} if spec.guided else {}))
            finally:
                web_writer_job.reset(token)
        problems = _check_video(report.get("video"))
        if state.get("offer_card"):
            problems += await _add_offer_card(job_id)
        # A revised video keeps the brand chosen after it was first finished.
        kit = (state.get("branded") or {}).get("kit_id") if state.get("finished_at") else spec.brand_kit_id
        if kit:
            problems += await _apply_brand(job_id, kit)
        _update_state(job_id, status="done", video_problems=problems, finished_at=_now())
    except NeedsDecision as exc:
        _update_state(job_id, status="waiting", waiting_for=exc.stage, error="", resumable=False)
    except ProviderPendingError as exc:
        _update_state(job_id, status="pending", error=f"视频任务已提交，结果还没取回：{exc}", resumable=True)
    except ProviderSpecError as exc:
        _update_state(job_id, status="failed", error=f"视频模型不支持这些参数：{exc}", resumable=True)
    except asyncio.CancelledError:
        _update_state(job_id, status="failed", error="作业被中止", resumable=True)
        raise
    except Exception as exc:  # noqa: BLE001 - surface any failure to the page
        log.error("[电商网页] job=%s 失败：%s", job_id, exc, exc_info=True)
        _update_state(job_id, status="failed", error=str(exc)[:500], resumable=True)
    finally:
        # Unconfirmed submissions may still be billable. Preserve the hold
        # until the provider is reconciled or the pending task is recovered.
        manifest = _read_json(job_dir(job_id) / "manifest.json")
        shots = (manifest.get("script") or {}).get("shots") or []
        pending = any(s.get("voice_pending") or any(
            t.get("state") in ("submitting", "pending") for t in s.get("video_tasks", [])
        ) for s in shots)
        if not pending:
            await usage.settle("ecom", job_id, spent_cny(job_id))


async def reconcile_done(job_id: str) -> None:
    """Retry a lost settlement under the job lock, without dispatching work."""
    folder = job_dir(job_id)
    report = _read_json(folder / "report.json").get("cost")
    manifest = _read_json(folder / "manifest.json").get("cost")
    if not isinstance(report, dict) or report != manifest:
        return
    total = report.get("total")
    if isinstance(total, (float, int)) and math.isfinite(total) and total >= 0:
        await usage.settle("ecom", job_id, total, reserved_only=True)


def spent_cny(job_id: str) -> float:
    """What the pipeline has spent on this job so far (all runs, resumes included)."""
    cost = _read_json(job_dir(job_id) / "manifest.json").get("cost") or {}
    try:
        return float(cost.get("total") or 0)
    except (TypeError, ValueError):
        return 0.0


def _check_video(video: str | None) -> list[str]:
    from integrations.starwish.ecom_job import verify_playable_mp4

    if not video:
        return ["没有生成成片文件"]
    try:
        _spec, problems = verify_playable_mp4(video)
    except Exception as exc:  # noqa: BLE001 - ffprobe missing etc.: report, don't fail the job
        return [f"无法检查成片：{exc}"]
    return problems


def _base_video(job_id: str) -> Path | None:
    """The finished video before branding: with the price card when there is one."""
    card = _read_json(job_dir(job_id) / "web_job.json").get("offer_card") or {}
    return (resolve_job_file(job_id, card.get("video"))
            or resolve_job_file(job_id, _read_json(job_dir(job_id) / "report.json").get("video")))


def _update_card(job_id: str, **fields: Any) -> dict:
    card = dict(_read_json(job_dir(job_id) / "web_job.json").get("offer_card") or {})
    card.update(fields, updated_at=_now())
    _update_state(job_id, offer_card=card)
    return card


async def _add_offer_card(job_id: str) -> list[str]:
    """Render the price card and join it to the video. Free (local); never fails the job:
    on an error the video stays as it was and the reason is kept on the card."""
    from pipeline.ecommerce_video.receipt import digest
    from services.ecom import offer_card

    base = job_dir(job_id)
    card = _update_card(job_id, status="rendering", error="")
    state = _read_json(base / "web_job.json")
    profile = job_profile(job_id)
    out = base / f"final_card_{uuid.uuid4().hex[:8]}.mp4"  # a new name: the old one may be playing
    try:
        main = resolve_job_file(job_id, _read_json(base / "report.json").get("video"))
        clean, hero = profile.get("clean_images") or [], int(profile.get("best_hero_image") or 0)
        image = resolve_job_file(job_id, clean[hero] if 0 <= hero < len(clean) else None) or job_image_path(job_id, 0)
        if main is None or image is None:
            raise offer_card.OfferCardError("没有成片或商品图，做不了价格卡")
        name = profile.get("name") or state["spec"]["title"]
        clip = await offer_card.render_card(card["spec"], name, image, base / "offer_card")
        main_sha, card_sha = await asyncio.gather(asyncio.to_thread(digest, main), asyncio.to_thread(digest, clip))
        seconds = await asyncio.to_thread(offer_card.join, main, clip, out)
        if main_sha != await asyncio.to_thread(digest, main) or card_sha != await asyncio.to_thread(digest, clip):
            raise offer_card.OfferCardError("合成期间原片或价格卡已变化，请核对后重试")
        out_sha = await asyncio.to_thread(digest, out)
        problems = _check_video(str(out))
    except asyncio.CancelledError:
        _update_card(job_id, status="failed", error="渲染被中止，请重试")
        raise
    except Exception as exc:  # noqa: BLE001 - the video without the card is still delivered
        log.warning("[电商网页] job=%s 价格卡失败：%s", job_id, exc, exc_info=True)
        out.unlink(missing_ok=True)
        known = isinstance(exc, offer_card.OfferCardError)
        _update_card(job_id, status="failed", error=str(exc) if known else "渲染失败，请重试")
        return []
    old = resolve_job_file(job_id, card.get("video"))
    if state.get("branded"):
        _update_state(job_id, brand_pending=True)
    _update_card(job_id, status="done", error="", video=str(out), duration_sec=seconds,
                 video_sha256=out_sha, base_sha256=main_sha, card_sha256=card_sha, render_spec=card["spec"],
                 render_name=card["spec"].get("name") or name[:offer_card.NAME_MAX])
    _remove_quietly(old)
    return problems


def _remove_quietly(path: Path | None) -> None:
    try:
        if path is not None:
            path.unlink(missing_ok=True)
    except OSError:  # Windows: still being played; harmless
        pass


def is_card_busy(job_id: str) -> bool:
    task = _CARD_TASKS.get(job_id)
    return task is not None and not task.done()


async def _rebrand(job_id: str) -> None:
    """Put the brand kit back on after the video underneath changed."""
    branded = _read_json(job_dir(job_id) / "web_job.json").get("branded")
    if not isinstance(branded, dict):
        return
    problems = await _apply_brand(job_id, branded.get("kit_id"))
    if any("失败" in p for p in problems):  # the old branded copy shows the old card
        _update_state(job_id, branded=None, brand_pending=False)
    _update_state(job_id, video_problems=problems)


async def set_offer_card(job_id: str, spec: dict | None) -> None:
    """Change the card of a finished video (rendered in the background), or take it off."""
    with ExitStack() as lock:
        lock.enter_context(job_lock(job_id, write=True))
        if spec is not None:
            _update_card(job_id, spec=spec, status="rendering", error="")
            _schedule(job_id, lock, card=True)
            return
        state = _read_json(job_dir(job_id) / "web_job.json")
        card = state.get("offer_card") or {}
        _update_state(job_id, offer_card=None, brand_pending=bool(state.get("branded")))
        _remove_quietly(resolve_job_file(job_id, card.get("video")))
        await _rebrand(job_id)


async def _run_card(job_id: str) -> None:
    from services.generation.gate import get_generation_queue

    state = _read_json(job_dir(job_id) / "web_job.json")
    try:
        async with get_generation_queue().slot(f"ecom-card:{job_id}", state.get("workspace_id"), state["spec"]["title"]):
            await _add_offer_card(job_id)
            if (_read_json(job_dir(job_id) / "web_job.json").get("offer_card") or {}).get("status") == "done":
                await _rebrand(job_id)
    except asyncio.CancelledError:
        _update_card(job_id, status="failed", error="渲染被中止，请重试")
        raise


async def apply_brand(job_id: str, kit_id: str | None) -> list[str]:
    with job_lock(job_id, write=True):
        return await _apply_brand(job_id, kit_id)


async def _apply_brand(job_id: str, kit_id: str | None) -> list[str]:
    """Brand the finished video (free: local ffmpeg). Returns problems; never fails the job.

    ``kit_id=None`` removes the branding again (the original video is always kept).
    """
    from pipeline.ecommerce_video.receipt import digest
    from services.ecom import branding, library

    base = job_dir(job_id)
    report = _read_json(base / "report.json")
    video = _base_video(job_id)
    if video is None:
        return ["没有成片，无法套用品牌包"]
    if kit_id is None:
        _update_state(job_id, branded=None, brand_pending=False)
        return []
    try:
        kit = library.kit_for_render(kit_id)
        # A cancelled to_thread call may still be finishing. Render into a
        # private generation and atomically publish only its completed paths.
        folder = base / f"branded_{uuid.uuid4().hex}"
        folder.mkdir()
        # Render both outputs from one immutable input, even if the shop
        # replaces its logo while FFmpeg is running.
        from services.merchant import catalog
        logo_sha = ""
        if kit.get("logo_path"):
            raw = Path(kit["logo_path"]).read_bytes()
            frozen = folder / "logo_input.png"
            frozen.write_bytes(raw)
            kit = {**kit, "logo_path": str(frozen)}
            logo_sha = hashlib.sha256(raw).hexdigest()
        elif kit.get("logo"):
            raise ValueError("品牌标识文件缺失")
        config = {k: kit.get(k) for k in catalog.BRAND_FIELDS}
        render_digest = catalog.digest({**config, "media": [logo_sha] if logo_sha else []})
        out_video = folder / "final_branded.mp4"
        base_sha = await asyncio.to_thread(digest, video)
        await asyncio.to_thread(branding.brand_video, str(video), kit, out_video)
        if base_sha != await asyncio.to_thread(digest, video):
            raise ValueError("套用品牌期间底片已变化，请核对后重试")
        media = {"video_sha256": await asyncio.to_thread(digest, out_video), "base_sha256": base_sha}
        for key, filename in (("logo_layer", "logo_layer.png"), ("end_card", "end_card.png")):
            layer = folder / "brand" / filename
            if layer.is_file():
                media[key + "_sha256"] = await asyncio.to_thread(digest, layer)
        out_cover = ""
        cover = resolve_job_file(job_id, report.get("cover"))
        if cover is not None:
            out_cover = await asyncio.to_thread(branding.brand_cover, str(cover), kit, folder / "cover_branded.jpg")
            media["cover_sha256"] = await asyncio.to_thread(digest, out_cover)
    except Exception as exc:  # noqa: BLE001 - the unbranded video is still delivered
        log.warning("[电商网页] job=%s 套用品牌包失败：%s", job_id, exc)
        return [f"品牌包套用失败，已交付不带品牌的原片：{str(exc)[:200]}"]
    card = _read_json(base / "web_job.json").get("offer_card") or {}
    _update_state(job_id, brand_pending=False, branded={
        **media,
        "config": config, "has_logo": bool(logo_sha),
        "render_digest": render_digest, "logo_sha256": logo_sha,
        "base_variant": "card" if resolve_job_file(job_id, card.get("video")) == video else "original",
        "kit_id": kit_id, "kit_name": kit.get("name", ""),
        "video": str(out_video), "cover": out_cover, "applied_at": _now(),
    })
    return _check_video(str(out_video))


def job_profile(job_id: str) -> dict:
    """What the pipeline understood about the product (name, selling points, ...)."""
    return _read_json(job_dir(job_id) / "manifest.json").get("profile") or {}


def start_job(job_id: str) -> None:
    if is_running(job_id):
        return
    with ExitStack() as lock:
        lock.enter_context(job_lock(job_id, write=True))
        _schedule(job_id, lock)


def resume_job(job_id: str, *, lock: ExitStack | None = None) -> dict:
    if lock is None:
        with ExitStack() as owned_lock:
            owned_lock.enter_context(job_lock(job_id, write=True))
            return resume_job(job_id, lock=owned_lock)
    detail = get_job(job_id)
    if detail is None:
        raise EcomJobError("作业不存在")
    if detail["source"] != "web":
        raise EcomJobError("命令行创建的作业请用命令行续跑")
    if detail["voice_pending"]:
        raise EcomJobError(detail["error"])
    if detail["status"] not in RESUMABLE:
        raise EcomJobError(f"当前状态（{detail['status_label']}）不能续跑")
    _update_state(job_id, status="queued", error="", resumable=False)
    _schedule(job_id, lock)
    return get_job(job_id)  # type: ignore[return-value]


# ── read ─────────────────────────────────────────────────────────────────────

STATUS_LABELS = {
    "queued": "排队中",
    "running": "生成中",
    "done": "已完成",
    "failed": "失败",
    "pending": "等待模型结果",
    "interrupted": "已中断",
    "waiting": "等你决定",
}


def _progress(manifest: dict, card: dict | None = None) -> dict:
    steps = set(manifest.get("steps") or [])
    shots = (manifest.get("script") or {}).get("shots") or []
    total = len(shots)
    frames = sum(1 for s in shots if s.get("frame_path"))
    clips = sum(1 for s in shots if s.get("clip_path"))
    stages = []
    for key, label in STAGES:
        if key == "frames":
            done = bool(total) and frames >= total
            detail = f"{frames}/{total}" if total else ""
        elif key == "clips":
            done = bool(total) and clips >= total
            detail = f"{clips}/{total}" if total else ""
        else:
            done, detail = key in steps, ""
        stages.append({"key": key, "label": label, "done": done, "detail": detail})
    if card and card.get("status") != "failed":  # a failed card is a warning, not an unfinished step
        stages.append({"key": "offer_card", "label": "渲染价格卡", "done": card.get("status") == "done", "detail": ""})
    finished = sum(1 for s in stages if s["done"])
    current = next((s["label"] for s in stages if not s["done"]), "")
    return {"stages": stages, "percent": round(100 * finished / len(stages)), "current": current}


def _urls(job_id: str, report: dict, image_count: int, branded: dict | None,
          card: dict | None = None) -> dict:
    base = f"/api/v1/web/ecom/jobs/{job_id}"
    video = resolve_job_file(job_id, report.get("video"))
    cover = resolve_job_file(job_id, report.get("cover"))
    changed = any(c and resolve_job_file(job_id, c.get("video")) for c in (branded, card))
    return {
        "video_url": f"{base}/video" if video else "",
        "download_url": f"{base}/video?download=1" if video else "",
        "original_video_url": f"{base}/video?original=1" if changed else "",
        "cover_url": f"{base}/cover" if cover else "",
        "image_urls": [f"{base}/images/{i}" for i in range(image_count)],
    }


def _pending_voice_notice(manifest: dict) -> str:
    """Only an interrupted/failed job needs intervention, not a running session."""
    sessions = []
    for i, shot in enumerate((manifest.get("script") or {}).get("shots") or []):
        if pending := shot.get("voice_pending"):
            session = pending.get("session_id", "未知") if isinstance(pending, dict) else "未知"
            sessions.append(f"镜头 {i + 1} 的配音会话 {session}")
    if not sessions:
        return ""
    return "、".join(sessions) + " 结果未确认，已暂停重发，请核对供应商记录、干声和费用"


def get_job(job_id: str) -> dict | None:
    try:
        base = job_dir(job_id)
    except EcomJobError:
        return None
    if not base.is_dir():
        return None
    state = _read_json(base / "web_job.json")
    manifest = _read_json(base / "manifest.json")
    report = _read_json(base / "report.json")
    if not state and not manifest:
        return None
    if not owned(state):  # command-line jobs (no web_job.json) belong to the default workspace
        return None

    from services.ecom import guided_jobs

    source = state.get("source") or "cli"
    status = state.get("status") or ("done" if report else "interrupted")
    if status in ACTIVE and not is_running(job_id):
        status = "interrupted"
    notice = _pending_voice_notice(manifest) if status in RESUMABLE else ""
    inp = manifest.get("input") or {}
    spec = state.get("spec") or {
        "title": inp.get("title", ""),
        "details": inp.get("details", ""),
        "price": inp.get("price", ""),
        "price_note": inp.get("price_note", ""),
        "budget_cny": (manifest.get("cost") or {}).get("budget"),
        "provider": None,
    }
    image_paths = state.get("image_paths") or inp.get("image_paths") or []
    branded = state.get("branded") if isinstance(state.get("branded"), dict) else None
    card = dict(state["offer_card"]) if isinstance(state.get("offer_card"), dict) else None
    if card and card.get("status") == "rendering" and not is_card_busy(job_id) and status not in ACTIVE:
        card.update(status="failed", error="渲染被中断，请重试")  # the server restarted meanwhile
    has_card = bool(card and resolve_job_file(job_id, card.get("video")))
    # A revised job has spent more than its previous report says.
    cost = (manifest if spec.get("guided") else report).get("cost") or manifest.get("cost") or {}
    created = state.get("created_at") or datetime.fromtimestamp(base.stat().st_mtime, timezone.utc).isoformat(
        timespec="seconds"
    )
    return {
        "job_id": job_id,
        "source": source,
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "queue": _queue_status(job_id),
        "resumable": source == "web" and status in RESUMABLE and not notice,
        "voice_pending": bool(notice),
        "error": notice or state.get("error", ""),
        "title": spec.get("title", ""),
        "spec": spec,
        "created_at": created,
        "updated_at": state.get("updated_at", created),
        "progress": _progress(manifest, card),
        "cost": cost,
        "duration_sec": card.get("duration_sec") if card and has_card else report.get("duration_sec"),
        "playbook": report.get("playbook") or (manifest.get("profile") or {}).get("playbook", ""),
        "compliance_flags": report.get("compliance_flags", []),
        "claims_removed": report.get("claims_removed", manifest.get("claims_removed", [])),
        "asset_warnings": report.get("asset_warnings", (manifest.get("profile") or {}).get("asset_warnings", [])),
        "video_problems": state.get("video_problems", []),
        "shots": report.get("shots", []),
        "guided": guided_jobs.view(job_id, status, state, manifest) if spec.get("guided") else None,
        "branded": (
            {"kit_id": branded.get("kit_id"), "kit_name": branded.get("kit_name", ""),
             "applied_at": branded.get("applied_at")} if branded else None
        ),
        "offer_card": (
            {"spec": card.get("spec"), "status": card.get("status"), "error": card.get("error", ""),
             "applied": has_card, "updated_at": card.get("updated_at", "")} if card else None
        ),
        **_urls(job_id, report, len(image_paths), branded, card),
    }


def list_jobs(limit: int = 50) -> list[dict]:
    root = jobs_root()
    if not root.is_dir():
        return []
    dirs = [d for d in root.iterdir() if d.is_dir() and JOB_ID_RE.match(d.name)]
    dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
    out = []
    for d in dirs:
        detail = get_job(d.name)
        if detail is None:
            continue
        out.append({k: detail[k] for k in (
            "job_id", "source", "status", "status_label", "queue", "resumable", "title", "created_at",
            "updated_at", "cover_url", "duration_sec", "cost",
        )} | {"percent": detail["progress"]["percent"]})
        if len(out) >= limit:
            break
    return out


def job_image_path(job_id: str, index: int) -> Path | None:
    detail_state = _read_json(job_dir(job_id) / "web_job.json")
    paths = detail_state.get("image_paths") or (_read_json(job_dir(job_id) / "manifest.json").get("input") or {}).get(
        "image_paths"
    ) or []
    if not 0 <= index < len(paths):
        return None
    return resolve_job_file(job_id, paths[index])


def report_file(job_id: str, kind: str, *, original: bool = False) -> Path | None:
    """The finished video / cover; with its price card and brand when it has them, unless ``original``."""
    if not original:
        branded = _read_json(job_dir(job_id) / "web_job.json").get("branded")
        if isinstance(branded, dict):
            path = resolve_job_file(job_id, branded.get(kind))
            if path is not None:
                return path
        if kind == "video":
            return _base_video(job_id)
    report = _read_json(job_dir(job_id) / "report.json")
    return resolve_job_file(job_id, report.get(kind))
