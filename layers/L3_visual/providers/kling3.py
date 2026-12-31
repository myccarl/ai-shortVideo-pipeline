"""Kling new-generation API providers: Kling 3.0 image-to-video and Kling 4.0 Flash omni.

Everything here follows the official docs as read on 2026-12-10 (Round 2 Step 1).
Nothing is assumed; see docs/round2_report.md "模型核实表".

- Auth: ``Authorization: Bearer <API Key>`` — the new endpoints do NOT accept the
  legacy AK/SK JWT (https://kling.ai/document-api/api/get-started/authentication).
- Domain: https://api-singapore.klingai.com (documented for servers outside China).
- Kling 3.0:  POST /image-to-video/kling-3.0
  contents = [prompt, first_frame, (last_frame), (element ×≤3)]
  settings = {resolution: 720p|1080p|4k, duration: 3..15, audio: native|off, multi_shot}
  (https://kling.ai/document-api/api/video/3-0-omni/image-to-video)
- Kling 4.0 Flash: POST /omni-video/kling-4.0-flash
  contents = [prompt, first_frame, refer_image ×(≤10 images total), ...]
  settings = {audio: native|original, resolution: 720p, aspect_ratio, duration: 3..20}
  audio is always generated (no "off" value).
  (https://kling.ai/document-api/api/video/4-0-flash/video-omni)
- Poll: GET /tasks?task_ids=<id>; data[0].status ∈ submitted|processing|succeeded|failed,
  data[0].outputs[] with {type: "video", url}.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import math
import os

import httpx

from config.settings import get_settings
from layers.L3_visual.providers.base import ImageResult, ProviderTaskFailedError, VideoResult, failure_text
from layers.L3_visual.providers.image_backends import ImageBackend
from layers.L3_visual.providers.kling_billing import record_billing
from layers.L3_visual.providers.task_receipt import PaidTask, paid_task, payload_sha256

log = logging.getLogger(__name__)

KLING30_PATH = "/image-to-video/kling-3.0"
KLING_IMAGE30_PATH = "/image-generation/kling-3.0"
KLING_IMAGE40_PATH = "/image-generation/kling-4.0"  # same body as 3.0; resolution 2k/4k/8k (2026-12-16 docs)
KLING40_FLASH_PATH = "/omni-video/kling-4.0-flash"
TASKS_PATH = "/tasks"

KLING30_DURATIONS = tuple(range(3, 16))
KLING40_FLASH_DURATIONS = tuple(range(3, 21))
KLING40_FLASH_MAX_IMAGES = 10  # first_frame + refer_image combined
_KLING40_RATIOS = {"21:9", "16:9", "9:16", "1:1", "4:3", "3:4"}


class KlingApiKeyMissing(RuntimeError):
    """The new Kling endpoints need KLING_API_KEY (Bearer), not AK/SK."""


def _headers(*, image: bool = False) -> dict[str, str]:
    cfg = get_settings()
    key = ((cfg.kling_image_api_key if image else "") or cfg.kling_api_key or "").strip()
    if not key:
        raise KlingApiKeyMissing("KLING_API_KEY 未配置：可灵 3.0 / 4.0 新版接口只支持 API Key 鉴权")
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def _base_url() -> str:
    cfg = get_settings()
    # 新版接口与旧版用同一地区域名：国内站 api-beijing / 国际站 api-singapore
    return (cfg.kling_api_base_url or cfg.kling_base_url or "https://api-singapore.klingai.com").rstrip("/")


def _b64(path: str) -> str:
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode()


def build_kling30_payload(
    *, image_path: str, prompt: str, duration_sec: int, resolution: str, native_audio: bool,
    end_image_path: str | None = None,
) -> dict:
    return {
        "contents": [
            {"type": "prompt", "text": prompt[:2500]},
            {"type": "first_frame", "url": _b64(image_path)},
            *([{"type": "last_frame", "url": _b64(end_image_path)}] if end_image_path else []),
        ],
        "settings": {
            "resolution": resolution or "720p",
            "duration": int(duration_sec),
            "audio": "native" if native_audio else "off",
            "multi_shot": False,
        },
        "options": {"watermark_info": {"enabled": False}},
    }


def build_kling40_flash_payload(
    *, image_path: str | None, prompt: str, duration_sec: int, aspect_ratio: str, ref_image_paths: list[str],
    ref_note: str | None = None,
) -> tuple[dict, int]:
    """image_path 为 None 时不带首帧：只用参考图 + 提示词生成（官方 Omni 示例即无首帧用法）。"""
    max_refs = KLING40_FLASH_MAX_IMAGES - (1 if image_path else 0)
    refs = [p for p in ref_image_paths if p and os.path.isfile(p)][:max_refs]
    text = prompt
    if refs:
        ids = ", ".join(f"@ref_{i + 1}" for i in range(len(refs)))
        note = ref_note or "Keep the character's face, hairstyle and outfit consistent with {ids}."
        text = f"{prompt}\n{note.format(ids=ids)}"
    contents: list[dict] = [{"type": "prompt", "text": text}]
    if image_path:
        contents.append({"type": "first_frame", "url": _b64(image_path), "id": "first"})
    for i, p in enumerate(refs):
        contents.append({"type": "refer_image", "url": _b64(p), "id": f"ref_{i + 1}"})
    payload = {
        "contents": contents,
        "settings": {
            "audio": "native",
            "resolution": "720p",
            "aspect_ratio": aspect_ratio if aspect_ratio in _KLING40_RATIOS else "adaptive",
            "duration": int(duration_sec),
        },
        "options": {"watermark_info": {"enabled": False}},
    }
    return payload, len(refs)


async def _submit(client: httpx.AsyncClient, path: str, payload: dict, headers: dict[str, str]) -> str:
    resp = await client.post(f"{_base_url()}{path}", headers=headers, json=payload)
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(f"可灵提交失败 code={data.get('code')} msg={data.get('message')}")
    task_id = str((data.get("data") or {}).get("id") or "")
    if not task_id:
        raise RuntimeError(f"可灵返回缺少任务 id: {data}")
    log.info("[KlingNext] %s task=%s 开始轮询", path, task_id)
    return task_id


async def _wait(
    client: httpx.AsyncClient, task_id: str, output_path: str, headers: dict[str, str], *,
    timeout_sec: int, poll_interval_sec: float, output_type: str, task: PaidTask | None = None,
) -> tuple[str, str, float]:
    elapsed = 0.0
    delay = poll_interval_sec
    while elapsed < timeout_sec:
        await asyncio.sleep(delay)
        elapsed += delay
        try:
            st = await client.get(f"{_base_url()}{TASKS_PATH}", params={"task_ids": task_id}, headers=headers)
            response = st.json() or {}
            items = response.get("data") or []
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("[KlingNext] 轮询异常 elapsed=%.0fs: %s", elapsed, exc)
            continue
        item = items[0] if items else {}
        status = item.get("status")
        if task and status in ("succeeded", "failed"):
            if (response.get("code", 0) != 0 or len(items) != 1
                    or str(item.get("id", task_id)) != task_id):
                raise RuntimeError("可灵查询结果与任务不匹配，请核对任务和费用")
            record_billing(task, item, get_settings())
        if status == "succeeded":
            videos = [o for o in item.get("outputs") or [] if o.get("type") == output_type and o.get("url")]
            if not videos:
                raise RuntimeError(f"可灵任务成功但没有{output_type}输出 task={task_id}")
            url = videos[0]["url"]
            raw = await client.get(url, timeout=300)
            raw.raise_for_status()
            os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
            with open(output_path, "wb") as f:
                f.write(raw.content)
            try:
                dur = float(videos[0].get("duration") or 0)
            except (TypeError, ValueError):
                dur = 0.0
            return url, task_id, dur
        if status == "failed":
            error = f"可灵生成失败 task={task_id}: {failure_text(item.get('message'), status)}"
            raise ProviderTaskFailedError(error, task_id) if output_type == "video" else RuntimeError(error)
        delay = min(delay * 1.3, 20)
    raise RuntimeError(f"可灵生成超时（{timeout_sec}s） task={task_id}")


async def _submit_and_wait(
    path: str, payload: dict, output_path: str, *, timeout_sec: int = 900, poll_interval_sec: float = 5,
    output_type: str = "video", provider: str = "", first_frame: str | None = None, existing_task: str | None = None,
) -> tuple[str, str, float, float | None]:
    """Return media URL, task ID, duration and verified video cost (if known)."""
    wait = dict(timeout_sec=timeout_sec, poll_interval_sec=poll_interval_sec, output_type=output_type)
    async with httpx.AsyncClient(timeout=120) as client:
        headers = _headers(image=output_type == "image")
        if output_type == "image":
            media = await _wait(client, await _submit(client, path, payload, headers), output_path, headers, **wait)
            return (*media, None)
        contents = [{**c, "url": first_frame} if c["type"] == "first_frame" else c for c in payload["contents"]]
        async with paid_task(provider, output_path, {**payload, "contents": contents}, existing_task) as task:
            if not task.id:
                images = [payload_sha256(c["url"]) for c in payload["contents"] if "url" in c]
                task.accepted(await _submit(client, path, payload, headers), images)
            media = await _wait(client, task.id, output_path, headers, task=task, **wait)
            return (*media, task.receipt["actual_cost_cny"])


async def kling30_image_to_video(
    image_path: str,
    prompt: str,
    output_path: str,
    duration_sec: int = 5,
    aspect_ratio: str = "9:16",
    quality: str = "standard",
    ref_image_paths: list[str] | None = None,
    camera_control: dict | None = None,
    end_image_path: str | None = None,
    existing_task: str | None = None,
) -> VideoResult:
    cfg = get_settings()
    native = bool(cfg.kling30_native_audio)
    payload = build_kling30_payload(
        image_path=image_path,
        prompt=prompt,
        duration_sec=duration_sec,
        resolution=cfg.kling30_resolution,
        native_audio=native,
        end_image_path=end_image_path,
    )
    # 官方 Kling 3.0 图生视频没有 camera_control 字段；多参考需先建 Element（本轮未接入）
    url, task_id, dur, cost = await _submit_and_wait(
        KLING30_PATH, payload, output_path, provider="kling3", first_frame=image_path,
        existing_task=existing_task)
    return VideoResult(
        url=url,
        local_path=output_path,
        duration_sec=dur or float(duration_sec),
        task_id=task_id,
        model=f"kling-3.0/{cfg.kling30_resolution}",
        cost_cny=cost or 0.0, cost_is_estimate=cost is None,
        has_audio=native,
    )


async def kling40_flash_image_to_video(
    image_path: str,
    prompt: str,
    output_path: str,
    duration_sec: int = 5,
    aspect_ratio: str = "9:16",
    quality: str = "standard",
    ref_image_paths: list[str] | None = None,
    camera_control: dict | None = None,
    existing_task: str | None = None,
) -> VideoResult:
    payload, n_refs = build_kling40_flash_payload(
        image_path=image_path,
        prompt=prompt,
        duration_sec=duration_sec,
        aspect_ratio=aspect_ratio,
        ref_image_paths=list(ref_image_paths or []),
    )
    url, task_id, dur, cost = await _submit_and_wait(
        KLING40_FLASH_PATH, payload, output_path, provider="kling4_flash", first_frame=image_path,
        existing_task=existing_task)
    return VideoResult(
        url=url,
        local_path=output_path,
        duration_sec=dur or float(duration_sec),
        task_id=task_id,
        model="kling-4.0-flash/720p",
        cost_cny=cost or 0.0, cost_is_estimate=cost is None,
        has_audio=True,
        ref_images_used=n_refs,
    )


def build_image30_payload(*, prompt: str, ref_image_path: str | None, aspect_ratio: str, resolution: str = "1k") -> dict:
    """Kling Image 3.0（新版接口，2026-12-12 国内站文档核实）：最多 1 张普通参考图，9:16 可选。"""
    contents: list[dict] = [{"type": "prompt", "text": prompt[:2500]}]
    if ref_image_path and os.path.isfile(ref_image_path):
        contents.append({"type": "refer_image", "url": _b64(ref_image_path), "id": "ref"})
    return {
        "contents": contents,
        "settings": {"result_type": "single", "n": 1, "resolution": resolution, "aspect_ratio": aspect_ratio},
        "options": {"watermark_info": {"enabled": False}},
    }


def image_version() -> str:
    """Which new-API image model to call: "4.0" (default) or "3.0". Their resource packs are not shared."""
    v = str(get_settings().kling_image_version or "4.0").strip()
    return "3.0" if v.startswith("3") else "4.0"


async def kling_image30_generate(
    prompt: str, output_path: str, *, ref_image_path: str | None = None, aspect_ratio: str = "9:16",
    resolution: str = "1k",
) -> str:
    """文生图 / 图生图（Kling Image 4.0，KLING_IMAGE_VERSION=3.0 时用 3.0），下载到 output_path。
    用 KLING_IMAGE_API_KEY，留空则用 KLING_API_KEY。"""
    payload = build_image30_payload(prompt=prompt, ref_image_path=ref_image_path, aspect_ratio=aspect_ratio,
                                    resolution=resolution)
    path = KLING_IMAGE30_PATH
    if image_version() == "4.0":
        path = KLING_IMAGE40_PATH
        payload["settings"]["resolution"] = "2k" if resolution == "1k" else resolution  # 4.0 starts at 2k
    await _submit_and_wait(path, payload, output_path, timeout_sec=300, output_type="image")
    return output_path


IMAGE40_MAX_REFS = 10


def _reference_b64(path: str) -> str:
    """The picture as Kling Image 4.0 accepts it: jpg/png, sides of 300 px or more, ratio within 2:5-5:2."""
    from PIL import Image, ImageOps

    with Image.open(path) as source:
        kind = source.format
        im = ImageOps.exif_transpose(source)
        w, h = im.size
        fits = kind in ("JPEG", "PNG") and min(w, h) >= 300 and max(w, h) <= min(2560, 2.5 * min(w, h))
        if fits and os.path.getsize(path) <= 4 * 1024 * 1024:
            return _b64(path)
        rgba = im.convert("RGBA")
    flat = Image.new("RGB", rgba.size, "white")
    flat.paste(rgba, mask=rgba.getchannel("A"))
    flat.thumbnail((2048, 2048))
    w, h = flat.size
    canvas = (max(w, math.ceil(h / 2.4)), max(h, math.ceil(w / 2.4)))
    if canvas != (w, h):
        flat = ImageOps.pad(flat, canvas, color="white")
    if min(flat.size) < 300:
        scale = 300 / min(flat.size)
        flat = flat.resize((math.ceil(flat.width * scale), math.ceil(flat.height * scale)))
    out = io.BytesIO()
    flat.save(out, "JPEG", quality=92)
    return base64.b64encode(out.getvalue()).decode()


def build_compose_payload(prompt: str, ref_image_paths: list[str], aspect_ratio: str) -> dict:
    if not 1 <= len(ref_image_paths) <= IMAGE40_MAX_REFS:
        raise ValueError(f"一次最多参考 {IMAGE40_MAX_REFS} 张图")
    images = [_reference_b64(p) for p in ref_image_paths]
    return {
        "contents": [{"type": "prompt", "text": prompt},
                     *({"type": "refer_image", "url": data, "id": f"img{i}"} for i, data in enumerate(images, 1))],
        "settings": {"result_type": "single", "n": 1, "resolution": "2k", "aspect_ratio": aspect_ratio},
        "options": {"watermark_info": {"enabled": False}},
    }


async def compose_image(
    prompt: str, output_path: str, ref_image_paths: list[str], aspect_ratio: str = "9:16",
) -> ImageResult:
    """One picture made from several (Kling Image 4.0; 2026-12-24 docs: up to 10, named with @id)."""
    payload = await asyncio.to_thread(build_compose_payload, prompt, ref_image_paths, aspect_ratio)
    await _submit_and_wait(KLING_IMAGE40_PATH, payload, output_path, timeout_sec=300, output_type="image")
    cfg = get_settings()
    rate = float(cfg.usd_cny_rate or 7.2)
    return ImageResult(url=output_path, local_path=output_path, model="kling-image-4.0/2k/compose",
                       cost_usd=float(cfg.kling_image40_cny) / rate)


async def kling40_flash_refs_to_video(
    prompt: str,
    output_path: str,
    *,
    ref_image_paths: list[str],
    duration_sec: int = 5,
    aspect_ratio: str = "9:16",
    ref_note: str | None = None,
) -> VideoResult:
    """不带首帧，只用参考图（如商品图）+ 提示词直接生成视频（Kling 4.0 Flash Omni）。"""
    payload, n_refs = build_kling40_flash_payload(
        image_path=None, prompt=prompt, duration_sec=duration_sec, aspect_ratio=aspect_ratio,
        ref_image_paths=list(ref_image_paths), ref_note=ref_note,
    )
    if not n_refs:
        raise ValueError("只带参考图生成至少需要 1 张存在的参考图")
    url, task_id, dur, cost = await _submit_and_wait(KLING40_FLASH_PATH, payload, output_path, provider="kling4_flash")
    return VideoResult(
        url=url, local_path=output_path, duration_sec=dur or float(duration_sec), task_id=task_id,
        model="kling-4.0-flash/720p/refs", has_audio=True, ref_images_used=n_refs,
        cost_cny=cost or 0.0, cost_is_estimate=cost is None,
    )


async def text_to_image(
    prompt: str,
    output_path: str,
    negative_prompt: str = "",
    aspect_ratio: str = "9:16",
    model: str = "",
    character_ref_path: str | None = None,
    positive_suffix: str = "",
) -> ImageResult:
    """Image backend ``kling_image3``: Kling Image 4.0 or 3.0 (the old ``kling-v1-5`` is offline).

    Takes one reference image (the character's photo) to keep the face consistent. The API has
    no negative prompt, so ``negative_prompt`` is not sent.
    """
    cfg = get_settings()
    full = f"{prompt}, {positive_suffix.strip()}" if positive_suffix and positive_suffix.strip() else prompt
    ref = character_ref_path if character_ref_path and os.path.isfile(character_ref_path) else None
    await kling_image30_generate(full, output_path, ref_image_path=ref, aspect_ratio=aspect_ratio or "9:16")
    rate = float(cfg.usd_cny_rate or 7.2)
    return ImageResult(
        url=output_path,
        local_path=output_path,
        model=("kling-image-4.0/2k" if image_version() == "4.0" else "kling-image-3.0/1k") + ("/ref" if ref else ""),
        cost_usd=float(cfg.kling_image40_cny if image_version() == "4.0" else cfg.kling_image_cny) / rate if rate else None,
    )


# Picked when VISUAL_IMAGE_PROVIDER=kling_image3 (the default; see providers/image_backends.py).
IMAGE_BACKEND = ImageBackend(name="kling_image3", module=__name__, aliases=("kling3_image", "kling_image30"),
                             edits=lambda cfg: True,
                             max_refs=lambda cfg: IMAGE40_MAX_REFS if image_version() == "4.0" else 0,
                             compose_cny=lambda cfg: float(cfg.kling_image40_cny))
