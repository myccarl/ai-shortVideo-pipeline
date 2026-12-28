"""Fliq（letsfliq.com）Seedance 2.5 图生视频后端（可选；默认仍是可灵）。

2026-12-13 对照官方文档核实：
- fliq 文档 https://letsfliq.com/docs 、模型页 https://letsfliq.com/models/seedance-2.5
- 字段与 BytePlus ModelArk 官方一致：https://docs.byteplus.com/docs/en/modelark/seedance-2-5.md

接口：
- POST {base}/contents/generations/tasks  → {"id": "cgt-..."}
- GET  {base}/contents/generations/tasks/{id} → status queued|running|succeeded|failed|cancelled|expired
- 图生视频（首帧模式）：content 带一张 role=first_frame 的 image_url，ratio 必须是 adaptive，
  输出画幅跟随首帧图。所以「要 9:16」只能靠首帧图本身是 9:16 —— 提交前校验，不符合就报错。
- 分辨率 480p/720p/1080p/4K；时长 4～30 秒整数。
- 结果链接 24 小时内有效、最多下载 100 次；任务 ID 7 天内可查。
- 样片（2026-12-24 对照 BytePlus 官方教程核实）：请求带 draft=true，只能 480p，按 480p 计费，任务 ID 14 天有效；
  正片：content 只放一条 {"type": "draft_task", "draft_task": {"id": ...}}，resolution 只能 1080p / 4k，
  提示词、首帧、时长、画幅、种子、音频自动沿用，再传这些字段会报错；按目标分辨率另外计费。
- 计费按 usage.completion_tokens；每秒单价只是官方给的估算。

本模块保证：
1. 规格校验在提交前完成，不支持就抛 ProviderSpecError，不静默改规格。
2. 提交前就把请求指纹和幂等键写进任务状态文件，拿到任务 ID 立刻落盘；
   查询或下载失败抛 ProviderPendingError，重新运行时接着原任务，不重复提交。
3. 下载只接受 https + 白名单域名，不带鉴权头，限大小，先写 .part 再校验 MP4 头后原子改名。
4. 记录模型、实际规格（ffprobe）、用量；费用区分「预估」和「实际」。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import mimetypes
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from config.settings import get_settings
from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError, VideoResult
from layers.L3_visual.providers import safe_download as _safe
from layers.L3_visual.providers.task_receipt import payload_sha256, read_task

log = logging.getLogger(__name__)

FLIQ_DEFAULT_BASE_URL = "https://api.letsfliq.com/api/v3"
SEEDANCE25_MODEL = "dreamina-seedance-2-5-260628"
TASKS_PATH = "/contents/generations/tasks"

MIN_DURATION, MAX_DURATION = 4, 30
DURATIONS = tuple(range(MIN_DURATION, MAX_DURATION + 1))

# 官方输出像素表（宽×高），按 分辨率 → 画幅
OUTPUT_PIXELS: dict[str, dict[str, tuple[int, int]]] = {
    "480p": {"16:9": (854, 480), "4:3": (752, 560), "1:1": (640, 640), "3:4": (560, 752), "9:16": (480, 854), "21:9": (992, 432)},
    "720p": {"16:9": (1280, 720), "4:3": (1112, 834), "1:1": (960, 960), "3:4": (834, 1112), "9:16": (720, 1280), "21:9": (1470, 630)},
    "1080p": {"16:9": (1920, 1080), "4:3": (1664, 1248), "1:1": (1440, 1440), "3:4": (1248, 1664), "9:16": (1080, 1920), "21:9": (2206, 946)},
    "4K": {"16:9": (3840, 2160), "4:3": (3326, 2494), "1:1": (2880, 2880), "3:4": (2494, 3326), "9:16": (2160, 3840), "21:9": (4398, 1886)},
}
RESOLUTIONS = tuple(OUTPUT_PIXELS)
ASPECT_RATIOS = tuple(OUTPUT_PIXELS["720p"])

# 按量付费官方价（美元/秒，无视频输入），2026-12-13 抄自模型页；只用于「预估」
USD_PER_SEC = {"480p": 0.1028, "720p": 0.2311, "1080p": 0.5686, "4K": 0.9137}

# 首帧图要求（官方）：宽高比 [0.4, 2.5]，边长 [300, 6000]px，< 30MB
IMAGE_MIN_SIDE, IMAGE_MAX_SIDE = 300, 6000
IMAGE_MAX_BYTES = 30 * 1024 * 1024
ASPECT_TOLERANCE = 0.02  # 首帧画幅与目标画幅允许的相对误差

FINAL_OK = "succeeded"
FINAL_BAD = {"failed", "cancelled", "expired"}
STATE_VERSION = 1
TASK_ID_TTL_SEC = 7 * 24 * 3600
DRAFT_TTL_SEC = 14 * 24 * 3600 - 3600  # 留 1 小时余量，不在最后一刻提交
TIER_RESOLUTION = {"draft": "480p", "final": "1080p"}


# ── 配置 ──────────────────────────────────────────────────────────────────────


def _cfg() -> Any:
    return get_settings()


def base_url() -> str:
    return (str(getattr(_cfg(), "fliq_base_url", "") or "") or FLIQ_DEFAULT_BASE_URL).rstrip("/")


def api_key() -> str:
    return str(getattr(_cfg(), "fliq_api_key", "") or "").strip()


def default_resolution() -> str:
    return str(getattr(_cfg(), "fliq_resolution", "") or "720p").strip()


def download_hosts() -> list[str]:
    raw = str(getattr(_cfg(), "fliq_download_hosts", "") or "letsfliq.com")
    return [h.strip().lower().lstrip(".") for h in raw.split(",") if h.strip()]


def estimate_cost_cny(duration_sec: int, resolution: str | None = None) -> float:
    res = resolution or default_resolution()
    usd = USD_PER_SEC.get(res, USD_PER_SEC["720p"])
    return round(usd * float(_cfg().usd_cny_rate) * int(duration_sec), 4)


def actual_cost_cny(completion_tokens: int | None) -> float | None:
    """按接口返回的 token 用量算实际费用；没配置 token 单价时返回 None（以 fliq 控制台 Usage 为准）。"""
    rate = float(getattr(_cfg(), "fliq_usd_per_million_tokens", 0) or 0)
    if not completion_tokens or rate <= 0:
        return None
    return round(completion_tokens / 1_000_000 * rate * float(_cfg().usd_cny_rate), 4)


# ── 规格校验 ──────────────────────────────────────────────────────────────────


def _image_size(path: str) -> tuple[int, int]:
    from PIL import Image

    with Image.open(path) as im:
        return im.size


def _ratio_value(aspect: str) -> float:
    w, h = aspect.split(":")
    return float(w) / float(h)


def validate_spec(
    image_path: str,
    *,
    aspect_ratio: str,
    resolution: str,
    duration_sec: float | int,
    ref_image_paths: list[str] | None = None,
) -> dict:
    """提交前校验。全部问题一次说清，任何一项不支持都抛 ProviderSpecError。返回规范化后的规格。"""
    problems: list[str] = []

    if resolution not in OUTPUT_PIXELS:
        problems.append(f"分辨率 {resolution!r} 不支持（可选：{'/'.join(RESOLUTIONS)}）")
    if aspect_ratio not in ASPECT_RATIOS:
        problems.append(f"画幅 {aspect_ratio!r} 不支持（可选：{'/'.join(ASPECT_RATIOS)}）")

    try:
        d = float(duration_sec)
    except (TypeError, ValueError):
        d = float("nan")
    if not (d == d and d.is_integer() and MIN_DURATION <= d <= MAX_DURATION):
        problems.append(f"时长 {duration_sec!r} 秒不支持（只接受 {MIN_DURATION}～{MAX_DURATION} 的整数秒）")

    if ref_image_paths:
        problems.append(
            f"首帧图生视频模式不能同时带参考图（收到 {len(ref_image_paths)} 张）；"
            "Seedance 2.5 的首帧模式和参考图模式互斥"
        )

    img_w = img_h = 0
    p = Path(image_path or "")
    if not image_path or not p.is_file():
        problems.append(f"首帧图不存在：{image_path}")
    else:
        size = p.stat().st_size
        if size >= IMAGE_MAX_BYTES:
            problems.append(f"首帧图 {size / 1024 / 1024:.1f}MB，超过 30MB 上限")
        try:
            img_w, img_h = _image_size(str(p))
        except Exception as exc:  # noqa: BLE001
            problems.append(f"首帧图无法读取：{exc}")
        if img_w and img_h:
            if not (IMAGE_MIN_SIDE <= img_w <= IMAGE_MAX_SIDE and IMAGE_MIN_SIDE <= img_h <= IMAGE_MAX_SIDE):
                problems.append(f"首帧图 {img_w}×{img_h}，边长须在 {IMAGE_MIN_SIDE}～{IMAGE_MAX_SIDE}px")
            r = img_w / img_h
            if not 0.4 <= r <= 2.5:
                problems.append(f"首帧图宽高比 {r:.2f} 超出 0.4～2.5")
            if aspect_ratio in ASPECT_RATIOS:
                want = _ratio_value(aspect_ratio)
                if abs(r - want) / want > ASPECT_TOLERANCE:
                    problems.append(
                        f"首帧图是 {img_w}×{img_h}（{r:.3f}），不是 {aspect_ratio}（{want:.3f}）。"
                        "Seedance 2.5 首帧模式的输出画幅跟随首帧图，请先把首帧图裁成目标画幅"
                    )

    if problems:
        raise ProviderSpecError("Fliq Seedance 2.5 不支持这次请求的规格：\n- " + "\n- ".join(problems))

    exp_w, exp_h = OUTPUT_PIXELS[resolution][aspect_ratio]
    return {
        "resolution": resolution,
        "aspect_ratio": aspect_ratio,
        "ratio": "adaptive",
        "duration": int(d),
        "expected_width": exp_w,
        "expected_height": exp_h,
        "image_width": img_w,
        "image_height": img_h,
    }


# ── 任务状态文件 ──────────────────────────────────────────────────────────────


def state_path(output_path: str) -> Path:
    out = Path(output_path)
    return out.with_name(out.name + ".fliq.json")


def load_state(output_path: str) -> dict | None:
    p = state_path(output_path)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def save_state(output_path: str, state: dict) -> None:
    p = state_path(output_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def request_fingerprint(*, model: str, prompt: str, image_sha256: str, spec: dict, generate_audio: bool,
                        **extra: Any) -> str:
    key = json.dumps(
        {
            "model": model,
            "prompt": prompt,
            "image": image_sha256,
            "resolution": spec["resolution"],
            "aspect_ratio": spec["aspect_ratio"],
            "duration": spec["duration"],
            "audio": bool(generate_audio),
            **extra,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _archive_state(output_path: str, state: dict, reason: str) -> None:
    tid = state.get("task_id") or "no-task"
    p = state_path(output_path)
    dest = p.with_name(f"{p.name}.{tid}.{reason}")
    try:
        os.replace(p, dest)
    except OSError:
        pass


# ── HTTP ─────────────────────────────────────────────────────────────────────


def _headers(idempotency_key: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"}
    if idempotency_key:
        h["Idempotency-Key"] = idempotency_key
    return h


def _image_data_url(path: str) -> str:
    mime = mimetypes.guess_type(path)[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(Path(path).read_bytes()).decode()}"


def build_payload(*, prompt: str, image_path: str, spec: dict, generate_audio: bool, model: str = SEEDANCE25_MODEL,
                  end_image_path: str | None = None) -> dict:
    content: list[dict] = []
    if prompt:
        content.append({"type": "text", "text": prompt})
    content.append({"type": "image_url", "image_url": {"url": _image_data_url(image_path)}, "role": "first_frame"})
    if end_image_path:
        content.append({"type": "image_url", "image_url": {"url": _image_data_url(end_image_path)}, "role": "last_frame"})
    return {
        "model": model,
        "content": content,
        "resolution": spec["resolution"],
        "ratio": "adaptive",
        "duration": spec["duration"],
        "generate_audio": bool(generate_audio),
    }


def _error_text(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error") or {}
        return f"HTTP {resp.status_code} {err.get('code', '')}: {err.get('message', '')}".strip()
    except Exception:  # noqa: BLE001
        return f"HTTP {resp.status_code}: {resp.text[:300]}"


async def _submit(client: httpx.AsyncClient, payload: dict, idem_key: str) -> str:
    resp = await client.post(base_url() + TASKS_PATH, json=payload, headers=_headers(idem_key))
    if resp.status_code >= 400:
        text = _error_text(resp)
        if resp.status_code == 400:
            # 服务端的同步参数校验：规格问题，照实上报
            raise ProviderSpecError(f"Fliq 拒绝了这次请求的参数：{text}")
        if resp.status_code == 403 and "InvalidState" in text:
            raise ProviderPendingError(
                f"同一个幂等键的任务还在进行，但本地没拿到任务 ID（{text}）。"
                "没有重复提交；请到 fliq 控制台 Usage 查看这条任务"
            )
        raise RuntimeError(f"Fliq 提交失败：{text}")
    task_id = (resp.json() or {}).get("id")
    if not task_id:
        raise RuntimeError(f"Fliq 提交成功但没返回任务 ID：{resp.text[:300]}")
    return str(task_id)


async def _get_task(client: httpx.AsyncClient, task_id: str) -> dict:
    resp = await client.get(f"{base_url()}{TASKS_PATH}/{task_id}", headers=_headers())
    if resp.status_code == 404:
        raise LookupError(_error_text(resp))
    resp.raise_for_status()
    return resp.json()


# ── 安全下载 ─────────────────────────────────────────────────────────────────


# Kept as a name in this module for callers and tests; it is the shared error type.
UnsafeDownloadError = _safe.UnsafeDownloadError


def check_download_url(url: str) -> None:
    """https only, host on the Fliq allowlist (dot-boundary match), public address."""
    _safe.check_url(url, allowed_hosts=download_hosts())


def looks_like_mp4(head: bytes) -> bool:
    return _safe.looks_like_mp4(head)


async def safe_download(url: str, output_path: str, *, max_bytes: int | None = None, max_redirects: int = 3) -> int:
    """下载到 output_path：只认白名单 https 域名（每次跳转都重新校验）、不带鉴权头、限大小、
    先写 .part，校验 MP4 文件头后原子改名。返回字节数。实现见 providers/safe_download.py。"""
    limit = max_bytes or int(float(getattr(_cfg(), "fliq_max_download_mb", 500) or 500) * 1024 * 1024)
    return await _safe.safe_download(
        url,
        output_path,
        kind="video",
        allowed_hosts=download_hosts(),
        max_bytes=limit,
        max_redirects=max_redirects,
    )


def probe_video(path: str) -> dict:
    """ffprobe 读实际规格；ffprobe 不可用时返回空字典。"""
    try:
        raw = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,width,height,r_frame_rate:format=duration",
             "-of", "json", path],
            capture_output=True, text=True, timeout=60, check=True,
        ).stdout
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        return {}
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    fps = None
    if v.get("r_frame_rate") and "/" in v["r_frame_rate"]:
        n, d = v["r_frame_rate"].split("/")
        fps = round(float(n) / float(d), 3) if float(d) else None
    return {
        "width": v.get("width"),
        "height": v.get("height"),
        "fps": fps,
        "video_codec": v.get("codec_name"),
        "duration_sec": round(float((data.get("format") or {}).get("duration") or 0), 3),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
    }


def _spec_warnings(spec: dict, actual: dict) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not actual:
        return [("SPEC_UNVERIFIED", "ffprobe 不可用，没能核对实际规格")]
    if actual.get("width") and (actual["width"], actual["height"]) != (spec["expected_width"], spec["expected_height"]):
        out.append(("SPEC_MISMATCH",
                    f"实际 {actual['width']}×{actual['height']}，期望 {spec['expected_width']}×{spec['expected_height']}"))
    if actual.get("duration_sec") and abs(actual["duration_sec"] - spec["duration"]) > 0.6:
        out.append(("SPEC_MISMATCH", f"实际时长 {actual['duration_sec']}s，请求 {spec['duration']}s"))
    return out


# ── 主入口 ───────────────────────────────────────────────────────────────────


async def seedance25_image_to_video(
    *,
    image_path: str,
    prompt: str,
    output_path: str,
    duration_sec: int = 5,
    aspect_ratio: str = "9:16",
    quality: str = "standard",  # "draft" = 480p 样片，"final" = 1080p；其余分辨率由 FLIQ_RESOLUTION 决定
    ref_image_paths: list[str] | None = None,
    camera_control: dict | None = None,  # noqa: ARG001 - Seedance 无运镜参数
    resolution: str | None = None,
    generate_audio: bool | None = None,
    timeout_sec: int | None = None,
    poll_interval_sec: float | None = None,
    end_image_path: str | None = None,
    existing_task: str | None = None,
) -> VideoResult:
    if not api_key():
        raise RuntimeError("未配置 FLIQ_API_KEY")
    cfg = _cfg()
    draft = quality == "draft"
    res = TIER_RESOLUTION.get(quality) or resolution or default_resolution()
    audio = bool(getattr(cfg, "fliq_generate_audio", False)) if generate_audio is None else bool(generate_audio)
    model = SEEDANCE25_MODEL

    spec = validate_spec(image_path, aspect_ratio=aspect_ratio, resolution=res,
                         duration_sec=duration_sec, ref_image_paths=ref_image_paths)
    frame_sha = _sha256_file(image_path)
    fp = request_fingerprint(model=model, prompt=prompt, image_sha256=frame_sha,
                             spec=spec, generate_audio=audio, **({"draft": True} if draft else {}),
                             **({"end_image": _sha256_file(end_image_path)} if end_image_path else {}))
    request = {k: spec[k] for k in ("resolution", "aspect_ratio", "ratio", "duration")} | {
        "generate_audio": audio, "prompt": prompt, "image_path": image_path, **({"draft": True} if draft else {})}

    def payload() -> dict:
        body = build_payload(prompt=prompt, image_path=image_path, spec=spec, generate_audio=audio, model=model,
                             end_image_path=end_image_path)
        first = next(item for item in body["content"] if item.get("role") == "first_frame")
        if payload_sha256(first["image_url"]["url"]) != frame_sha:
            raise ProviderSpecError("Fliq 首帧在提交前发生变化，已取消本次请求")
        return {**body, "draft": True} if draft else body

    return await _run_task(output_path, fp=fp, model=model, request=request, spec=spec, payload=payload,
                           existing_task=existing_task, frame_sha=frame_sha,
                           timeout_sec=timeout_sec, poll_interval_sec=poll_interval_sec)


async def seedance25_finish_draft(
    *,
    task_id: str,
    output_path: str,
    duration_sec: int,
    aspect_ratio: str = "9:16",
    timeout_sec: int | None = None,
    poll_interval_sec: float | None = None,
) -> VideoResult:
    """由样片任务出 1080p 正片。除分辨率外什么都不传：官方规定沿用样片的输入，重复传会报错。"""
    if not api_key():
        raise RuntimeError("未配置 FLIQ_API_KEY")
    if not task_id:
        raise ProviderSpecError("缺少样片任务 ID，不能出正片")
    res = TIER_RESOLUTION["final"]
    width, height = OUTPUT_PIXELS[res].get(aspect_ratio, OUTPUT_PIXELS[res]["9:16"])
    spec = {"resolution": res, "aspect_ratio": aspect_ratio, "duration": int(duration_sec),
            "expected_width": width, "expected_height": height}
    fp = hashlib.sha256(f"final:{SEEDANCE25_MODEL}:{task_id}:{res}".encode()).hexdigest()
    return await _run_task(
        output_path, fp=fp, model=SEEDANCE25_MODEL, spec=spec,
        request={"draft_task_id": task_id, "resolution": res, "aspect_ratio": aspect_ratio, "duration": int(duration_sec)},
        payload=lambda: {"model": SEEDANCE25_MODEL, "resolution": res,
                         "content": [{"type": "draft_task", "draft_task": {"id": task_id}}]},
        timeout_sec=timeout_sec, poll_interval_sec=poll_interval_sec)


async def _run_task(
    output_path: str, *, fp: str, model: str, request: dict, spec: dict, payload: Any,
    timeout_sec: int | None, poll_interval_sec: float | None,
    existing_task: str | None = None, frame_sha: str = "",
) -> VideoResult:
    """提交（或接着原任务）→ 轮询 → 下载 → 核对规格。普通视频、样片、正片共用。"""
    cfg = _cfg()
    timeout = int(timeout_sec or getattr(cfg, "fliq_poll_timeout_sec", 900) or 900)
    interval = float(poll_interval_sec or getattr(cfg, "fliq_poll_interval_sec", 5) or 5)
    estimate = estimate_cost_cny(spec["duration"], spec["resolution"])

    state = load_state(output_path)
    if existing_task is not None:
        state = read_task(state_path(output_path), "fliq", existing_task)
        # A modified frame must never turn a retrieval into a fresh order.
        spec = {**spec, **state["request"], "expected_width": state["expected"]["width"],
                "expected_height": state["expected"]["height"]}
    elif state and state.get("fingerprint") != fp:
        log.warning("[fliq] %s 的旧任务状态与本次请求不同，归档后按新请求提交", output_path)
        _archive_state(output_path, state, "superseded")
        state = None
    if state and state.get("status") in FINAL_BAD:
        # 上次任务真的失败了（失败不扣费）：归档后重新提交是一次新请求
        _archive_state(output_path, state, state["status"])
        state = None
    if (existing_task is None and state and state.get("task_id")
            and time.time() - float(state.get("submitted_at") or 0) > TASK_ID_TTL_SEC):
        _archive_state(output_path, state, "task-id-expired")
        state = None

    # 已经下载完：直接返回，不再访问接口
    if state and state.get("status") == "downloaded" and Path(output_path).is_file():
        return _result_from_state(state, output_path)

    if not state:
        state = {
            "version": STATE_VERSION,
            "provider": "fliq",
            "model": model,
            "fingerprint": fp,
            "idempotency_key": str(uuid.uuid4()),
            "request": request,
            "expected": {"width": spec["expected_width"], "height": spec["expected_height"]},
            "estimated_cost_cny": estimate,
            "status": "submitting",
            "submitted_images": [frame_sha] if frame_sha else [],
            "task_id": "",
        }
        save_state(output_path, state)  # 提交前落盘：提交中途崩溃也能凭幂等键避免重复扣费

    async with httpx.AsyncClient(timeout=120) as client:
        if not state.get("task_id"):
            try:
                state["task_id"] = await _submit(client, payload(), state["idempotency_key"])
            except ProviderSpecError:
                _archive_state(output_path, state, "rejected")
                raise
            state["status"] = "submitted"
            state["submitted_at"] = time.time()
            save_state(output_path, state)
            log.info("[fliq] 已提交 task=%s（%s %s %ss，预估 ¥%.2f）", state["task_id"],
                     spec["resolution"], spec["aspect_ratio"], spec["duration"], estimate)
        else:
            log.info("[fliq] 接着原任务 task=%s（状态 %s），不重复提交", state["task_id"], state.get("status"))

        task_id = state["task_id"]
        # 每次都重新查任务：下载链接 24 小时 / 100 次就失效，不能用缓存的旧链接
        task = await _poll(client, task_id, timeout, interval, output_path, state)

    # 记录用量、实际返回规格
    state["task"] = {k: task.get(k) for k in ("id", "model", "status", "resolution", "ratio", "duration",
                                               "framespersecond", "generate_audio", "draft", "seed", "usage", "created_at", "updated_at")}
    state["usage"] = task.get("usage") or {}
    state["status"] = "succeeded"
    state["video_url_obtained_at"] = state.get("video_url_obtained_at") or time.time()
    save_state(output_path, state)

    video_url = ((task.get("content") or {}).get("video_url")) or ""
    try:
        if not video_url:
            raise RuntimeError("任务成功但没有 video_url")
        nbytes = await safe_download(video_url, output_path)
    except UnsafeDownloadError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ProviderPendingError(
            f"Fliq 任务 {task_id} 已生成，但下载失败（{exc}）。任务 ID 已保存在 {state_path(output_path).name}，"
            "重新运行会重新取链接下载，不会重复提交（结果链接 24 小时内有效）"
        ) from exc

    actual = probe_video(output_path)
    tokens = int((state["usage"] or {}).get("completion_tokens") or 0)
    actual_cost = actual_cost_cny(tokens)
    state.update({
        "status": "downloaded",
        "video_sha256": _sha256_file(output_path),
        "downloaded_at": time.time(),
        "bytes": nbytes,
        "actual_spec": actual,
        "actual_cost_cny": actual_cost,
        "warnings": [list(w) for w in _spec_warnings(spec, actual)
                     + ([("DRAFT_IGNORED", "接口没有按样片处理，这一版不能直接出正片")]
                        if request.get("draft") and state["task"].get("draft") is not True else [])],
    })
    save_state(output_path, state)
    return _result_from_state(state, output_path)


async def _poll(client: httpx.AsyncClient, task_id: str, timeout: int, interval: float,
                output_path: str, state: dict) -> dict:
    deadline = time.monotonic() + timeout
    last_err = ""
    delay = interval
    while time.monotonic() < deadline:
        try:
            task = await _get_task(client, task_id)
        except LookupError as exc:
            state["status"] = "expired"
            save_state(output_path, state)
            raise RuntimeError(f"Fliq 任务 {task_id} 查不到了（{exc}），可能已超过 7 天") from exc
        except (httpx.HTTPError, ValueError) as exc:
            last_err = str(exc)[:200]
            log.warning("[fliq] 查询 task=%s 失败，稍后重试：%s", task_id, last_err)
            await asyncio.sleep(min(delay * 2, 30))
            continue
        status = str(task.get("status") or "")
        if status != state.get("status"):
            state["status"] = status
            save_state(output_path, state)
        if status == FINAL_OK:
            return task
        if status in FINAL_BAD:
            err = task.get("error") or {}
            state["error"] = err
            save_state(output_path, state)
            raise RuntimeError(f"Fliq 任务 {task_id} {status}：{err.get('code', '')} {err.get('message', '')}".strip())
        await asyncio.sleep(delay)
        delay = min(delay * 1.3, 20)
    raise ProviderPendingError(
        f"Fliq 任务 {task_id} 在 {timeout}s 内没有完成（最后状态 {state.get('status')}"
        + (f"，最近一次查询错误：{last_err}" if last_err else "")
        + f"）。任务 ID 已保存在 {state_path(output_path).name}，重新运行会接着查，不会重复提交"
    )


def _result_from_state(state: dict, output_path: str) -> VideoResult:
    actual_cost = state.get("actual_cost_cny")
    estimate = float(state.get("estimated_cost_cny") or 0)
    actual = state.get("actual_spec") or {}
    usage = dict(state.get("usage") or {})
    task = state.get("task") or {}
    # Only a task the service itself reports as a draft can be turned into a final.
    drafted = state["request"].get("draft") and task.get("draft") is True
    made = float(task.get("created_at") or state.get("submitted_at") or 0)
    return VideoResult(
        url=output_path,
        local_path=output_path,
        duration_sec=float(actual.get("duration_sec") or state["request"]["duration"]),
        task_id=state.get("task_id", ""),
        model=state.get("model", SEEDANCE25_MODEL),
        cost_cny=float(actual_cost) if actual_cost is not None else estimate,
        estimated_cost_cny=estimate,
        cost_is_estimate=actual_cost is None,
        has_audio=bool(actual.get("has_audio", state["request"].get("generate_audio"))),
        usage=usage,
        actual_spec=actual,
        provider_warnings=[tuple(w) for w in state.get("warnings") or []],
        draft_expires_at=made + DRAFT_TTL_SEC if drafted else 0.0,
    )
