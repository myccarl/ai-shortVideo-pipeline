from __future__ import annotations

import asyncio
import logging
import math
import os
import subprocess
import tempfile
from typing import Any

import httpx

from config.settings import get_settings
from layers.L2_creative.style_engine import StyleTemplate
from core.langfuse_client import observe
from layers.L3_visual.prompt_safety import (
    TEXTLESS_NEGATIVE_PROMPT,
    TEXTLESS_VISUAL_GUARD,
    fit_visual_prompt,
    sanitize_visual_prompt,
)
from layers.L3_visual.providers.base import ProviderSpecError, VideoAttempt, VideoResult
from layers.L3_visual.providers import registry as video_registry
from layers.L3_visual.text_artifact_guard import inspect_text_artifacts
from layers.L3_visual.text_to_image import generate_image

log = logging.getLogger(__name__)

_VIDEO_ARTIFACT_MAX_ATTEMPTS = 2
_VIDEO_ARTIFACT_SAMPLE_FPS = 1
_VIDEO_ARTIFACT_MAX_SEC = 8
_VIDEO_ARTIFACT_MAX_FRAMES = 6
_VIDEO_ARTIFACT_MIN_FRAME_HITS = 2
_TEXT_ARTIFACT_GUARD_BLOCKING = True
_PROMPT_MAX_LEN = 2400
_SINGLE_FRAME_BLOCK_TYPES = {"readable_text", "logo", "watermark", "subtitle"}
_SCENE_SIMILARITY_THRESHOLD = 0.35


def _text_bigrams(text: str) -> set[str]:
    cleaned = "".join(ch for ch in str(text or "").lower() if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


def _scene_similarity(scene_a: str, scene_b: str) -> float:
    ga = _text_bigrams(scene_a)
    gb = _text_bigrams(scene_b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / max(1, len(ga | gb))


def is_same_scene(prev_clip: dict | None, current_clip: dict | None) -> bool:
    """Determine whether two consecutive clips share the same scene.

    Priority:
      1. Explicit `scene_id` or `location` field when present on either clip.
      2. Bigram Jaccard similarity of `scene_summary` (>= 0.35 means same scene).
    """
    if not prev_clip or not current_clip:
        return False
    prev_id = str(prev_clip.get("scene_id") or prev_clip.get("location") or "").strip().lower()
    curr_id = str(current_clip.get("scene_id") or current_clip.get("location") or "").strip().lower()
    if prev_id or curr_id:
        return bool(prev_id and curr_id and prev_id == curr_id)
    prev_summary = str(prev_clip.get("scene_summary") or "").strip()
    curr_summary = str(current_clip.get("scene_summary") or "").strip()
    if not prev_summary or not curr_summary:
        return True
    return _scene_similarity(prev_summary, curr_summary) >= _SCENE_SIMILARITY_THRESHOLD


def decide_first_frame_source(
    strategy: str | None,
    *,
    clip_index: int,
    current_clip: dict,
    prev_clip: dict | None,
    prev_tail_frame: str | None,
) -> tuple[str, str | None]:
    """Decide whether clip uses a freshly generated first frame ('fresh') or chained tail frame ('chain')."""
    mode = (strategy or "auto").strip().lower()
    has_tail = bool(prev_tail_frame and os.path.isfile(prev_tail_frame))
    if clip_index <= 0 or not has_tail or mode == "fresh":
        return "fresh", None
    if mode == "chain":
        return "chain", prev_tail_frame
    # Default: auto — chain only when staying in the same scene; fresh T2I on scene change
    if is_same_scene(prev_clip, current_clip):
        return "chain", prev_tail_frame
    return "fresh", None


async def image_to_video(
    image_path: str,
    prompt: str,
    output_path: str,
    duration_sec: int = 5,
    aspect_ratio: str = "9:16",
    quality: str = "standard",
    character_ref_path: str | None = None,
    camera_control: dict | None = None,
    ref_image_paths: list[str] | None = None,
    provider: str | None = None,
    allow_fallback: bool = True,
    existing_task: str | None = None,
    fallback_budget_cny: float = 0.0,
    on_fallback=None,
) -> VideoResult:
    """Route image-to-video generation through the provider registry (Round 2).

    ``provider`` overrides settings.visual_video_provider; the registry clamps the
    duration, trims reference images and walks the fallback chain.
    """
    return await video_registry.generate_video(
        image_path=image_path,
        prompt=prompt,
        output_path=output_path,
        duration_sec=duration_sec,
        aspect_ratio=aspect_ratio,
        quality=quality,
        ref_image_paths=list(ref_image_paths or []),
        camera_control=camera_control,
        provider=provider,
        optional_ref_image_paths=[character_ref_path] if character_ref_path else None,
        **({} if allow_fallback else {"allow_fallback": False}),
        **({"existing_task": existing_task} if existing_task is not None else {}),
        **({"fallback_budget_cny": fallback_budget_cny} if fallback_budget_cny else {}),
        **({"on_fallback": on_fallback} if on_fallback else {}),
    )


def _fit_prompt_length(prompt: str, max_len: int = _PROMPT_MAX_LEN) -> str:
    return fit_visual_prompt(prompt, max_len=max_len)


def _stronger_textless_prompt(prompt: str) -> str:
    base = str(prompt or "").strip()
    marker = f", {TEXTLESS_VISUAL_GUARD}"
    if base.endswith(marker):
        base = base[: -len(marker)].rstrip(" ,")
    elif base == TEXTLESS_VISUAL_GUARD:
        base = ""
    return _fit_prompt_length(sanitize_visual_prompt(
        f"{base}, replace every text-like area with pure geometric light, "
        "blank glass, clean highlights, no glyph-like marks, no logo-like symbols, "
        "no product branding, no interface shapes with letters"
    ))


def _inspect_video_text_artifacts(
    video_path: str,
    *,
    fps: int = _VIDEO_ARTIFACT_SAMPLE_FPS,
    max_sec: int = _VIDEO_ARTIFACT_MAX_SEC,
    max_frames: int = _VIDEO_ARTIFACT_MAX_FRAMES,
):
    frame_dir = tempfile.mkdtemp(prefix="artifact_frames_")
    try:
        frames = extract_frames(video_path, frame_dir, fps=fps, max_sec=max_sec)
        artifact_reports = []
        for frame_path in frames[:max_frames]:
            report = inspect_text_artifacts(frame_path)
            if report.has_artifacts:
                report.frame_path = frame_path
                artifact_reports.append(report)
                artifact_type = getattr(report, "artifact_type", "")
                if artifact_type in _SINGLE_FRAME_BLOCK_TYPES:
                    return report
                if len(artifact_reports) >= _VIDEO_ARTIFACT_MIN_FRAME_HITS:
                    return report
    finally:
        for root, _dirs, files in os.walk(frame_dir, topdown=False):
            for name in files:
                try:
                    os.unlink(os.path.join(root, name))
                except OSError:
                    pass
        try:
            os.rmdir(frame_dir)
        except OSError:
            pass
    return None


async def _first_frame_from_candidates(
    n: int,
    *,
    prompt: str,
    target_path: str,
    style: StyleTemplate,
    character_ref_path: str | None,
    storyboard_id: str | None,
    clip_no: int | None,
    blocking: bool,
    product_ref_only: bool = False,
) -> list[dict]:
    """Round 2 Step 5: generate ``n`` first frames, drop text-artifact ones, keep the best.

    Losing candidates stay on disk (``*_cand{k}.png``) so the Web UI can show them.
    Scoring uses validators.pick_best_candidate (prompt consistency + face similarity to
    the character reference). Returns one record per candidate for the quality report.
    """
    from layers.L3_visual import validators

    base, _ = os.path.splitext(target_path)
    records: list[dict] = []
    for k in range(n):
        cand_path = f"{base}_cand{k + 1}.png"
        try:
            image = await generate_image(
                prompt=prompt,
                output_path=cand_path,
                negative_prompt=style.get_negative_prompt(TEXTLESS_NEGATIVE_PROMPT),
                aspect_ratio=style.aspect_ratio,
                character_ref_path=character_ref_path,
                storyboard_id=storyboard_id,
                clip_no=clip_no,
            )
        except (ProviderSpecError, TimeoutError, httpx.ReadTimeout, httpx.WriteTimeout) as exc:
            # Stop on invalid specs or uncertain submission. Keep any frames already bought.
            if not records:
                raise
            log.warning("[candidates] 停止生成其余首帧候选：%s", exc)
            break
        except Exception as exc:  # noqa: BLE001 - one failed candidate is not fatal
            log.warning("[candidates] 候选 %d 生成失败：%s", k + 1, exc)
            continue
        report = await asyncio.to_thread(inspect_text_artifacts, cand_path)
        records.append({"path": cand_path, "artifact": bool(report.has_artifacts), "score": None, "picked": False,
                        "actual_cny": getattr(image, "cost_cny", None)})
    if not records:
        raise RuntimeError("首帧候选全部生成失败")

    pool = [r for r in records if not (blocking and r["artifact"])] or records
    scored = []
    for r in pool:
        try:
            vs = await asyncio.to_thread(validators.composite_score, r["path"], prompt, None if product_ref_only else character_ref_path)
            r["score"] = round(float(vs.composite_score), 3)
        except Exception as exc:  # noqa: BLE001 - scoring is advisory
            log.warning("[candidates] 打分失败 %s：%s", r["path"], exc)
            r["score"] = 0.0
        scored.append(r)
    best = max(scored, key=lambda r: r["score"] or 0.0)
    best["picked"] = True
    import shutil as _shutil

    _shutil.copy2(best["path"], target_path)
    log.info("[candidates] %d 选 1：%s score=%s", len(records), os.path.basename(best["path"]), best["score"])
    return records


async def generate_first_frame_options(
    image_prompt: str,
    *,
    n: int,
    style: StyleTemplate,
    output_dir: str,
    clip_no: int,
    start_n: int = 1,
    review_externally: bool = False,
    product_ref_only: bool = False,
    character_ref_path: str | None = None,
    storyboard_id: str | None = None,
) -> list[dict]:
    """Generate ``n`` first-frame options for a shot so a person can pick one before
    paying for the video (images are far cheaper than video).

    Uses the same prompt treatment as :func:`generate_clip`. Nothing is dropped: every
    image is kept as ``clip_NN_frame_vK.png`` with a score and a text-artifact flag, so the
    reviewer sees them all. Returns one record per image that was generated.
    """
    from layers.L3_visual import validators

    prompt = _fit_prompt_length(sanitize_visual_prompt(style.enrich_image_prompt(image_prompt)))
    os.makedirs(output_dir, exist_ok=True)
    records: list[dict] = []
    for k in range(max(1, int(n))):
        num = int(start_n) + k
        path = os.path.join(output_dir, f"clip_{int(clip_no):02d}_frame_v{num}.png")
        try:
            image = await generate_image(
                prompt=prompt,
                output_path=path,
                negative_prompt=style.get_negative_prompt(TEXTLESS_NEGATIVE_PROMPT),
                aspect_ratio=style.aspect_ratio,
                character_ref_path=character_ref_path,
                storyboard_id=storyboard_id,
                clip_no=clip_no,
            )
        except (ProviderSpecError, TimeoutError, httpx.ReadTimeout, httpx.WriteTimeout) as exc:
            if not records:
                raise
            log.warning("[frames] 第 %s 段停止生成其余首帧：%s", clip_no, exc)
            break
        except Exception as exc:  # noqa: BLE001 - one failed image is not fatal
            log.warning("[frames] 第 %s 段首帧第 %d 张生成失败：%s", clip_no, num, exc)
            continue
        if not os.path.isfile(path):
            continue
        record = {"n": num, "path": path, "actual_cny": getattr(image, "cost_cny", None)}
        if review_externally:
            records.append(record)
            continue
        artifact = False
        try:
            report = await asyncio.to_thread(inspect_text_artifacts, path)
            artifact = bool(report.has_artifacts)
        except Exception as exc:  # noqa: BLE001 - the check is advisory
            log.warning("[frames] 文字伪影检查失败 %s：%s", path, exc)
        score: float | None = None
        try:
            vs = await asyncio.to_thread(validators.composite_score, path, prompt, None if product_ref_only else character_ref_path)
            score = round(float(vs.composite_score), 3)
        except Exception as exc:  # noqa: BLE001 - scoring is advisory
            log.warning("[frames] 打分失败 %s：%s", path, exc)
        records.append(dict(record, score=score, artifact=artifact))
    return records


def extract_frame(video_path: str, time_sec: float, out_png: str) -> float:
    """Save the picture at ``time_sec`` (the last one when past the end). Returns the time used."""
    duration = float(_probe_clip_info(video_path).get("duration") or 0)
    at = max(0.0, min(float(time_sec), duration))
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{at:.3f}", "-i", video_path, "-frames:v", "1", out_png],
            check=True, capture_output=True, timeout=30,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        log.warning("[截帧] %s @ %.2fs 失败：%s", video_path, at, exc)
    if not os.path.isfile(out_png) and duration and at >= duration - 0.5:
        extract_last_frame(video_path, out_png)  # nothing is decoded right at the end of some files
    if not os.path.isfile(out_png):
        raise RuntimeError("这一帧截不出来，换个时间点再试")
    return at


def _middle_frame(video_path: str, out_png: str) -> str | None:
    try:
        dur = _probe_clip_info(video_path).get("duration") or 2.0
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{float(dur) / 2:.2f}", "-i", video_path, "-frames:v", "1", out_png],
            check=True, capture_output=True, timeout=30,
        )
        return out_png if os.path.isfile(out_png) else None
    except Exception:  # noqa: BLE001
        return None


async def _best_of_video_candidates(
    first: VideoResult,
    n: int,
    *,
    image_path: str,
    prompt: str,
    score_prompt: str,
    output_path: str,
    duration_sec: int,
    aspect_ratio: str,
    quality: str,
    character_ref_path: str | None,
    camera_control: dict | None,
    i2v_kwargs: dict,
    product_ref_only: bool = False,
) -> VideoResult:
    """VIDEO_CANDIDATES>1: generate n videos from the same first frame, keep the best-scoring one.

    Score = validators.composite_score on the middle frame (prompt consistency + face similarity).
    Every candidate's cost is added to the kept result.
    """
    from layers.L3_visual import validators

    base, ext = os.path.splitext(output_path)
    first_copy = f"{base}_candidate_v1{ext}"
    import shutil as _shutil

    _shutil.copy2(output_path, first_copy)
    entries: list[tuple[str, VideoResult]] = [(first_copy, first)]
    failed: list[VideoAttempt] = []
    for k in range(2, n + 1):
        cand_out = f"{base}_candidate_v{k}{ext}"
        try:
            r = await image_to_video(
                image_path=image_path, prompt=prompt, output_path=cand_out, duration_sec=duration_sec,
                aspect_ratio=aspect_ratio, quality=quality, character_ref_path=character_ref_path,
                camera_control=camera_control, **i2v_kwargs,
            )
            entries.append((cand_out, r))
        except Exception as exc:  # noqa: BLE001
            log.warning("[video-candidates] 候选 %d 生成失败：%s", k, exc)
            still_running = getattr(exc, "job", None)  # nobody waits for it any more, but it may be charged
            failed += [*getattr(exc, "video_attempts", []), *([still_running] if still_running else [])]
    records = []
    for path, r in entries:
        frame = await asyncio.to_thread(_middle_frame, path, f"{os.path.splitext(path)[0]}_mid.png")
        score = 0.0
        if frame:
            try:
                vs = await asyncio.to_thread(validators.composite_score, frame, score_prompt, None if product_ref_only else character_ref_path)
                score = round(float(vs.composite_score), 3)
            except Exception as exc:  # noqa: BLE001
                log.warning("[video-candidates] 打分失败：%s", exc)
        records.append({"path": path, "score": score, "picked": False, "provider": r.provider})
    best_i = max(range(len(records)), key=lambda i: records[i]["score"])
    records[best_i]["picked"] = True
    best_path, best = entries[best_i]
    _shutil.copy2(best_path, output_path)
    best.local_path = output_path
    best.video_attempts = [a for _, r in entries for a in r.video_attempts or [VideoAttempt.from_result(r)]] + failed
    best.cost_cny = round(sum(float(r.cost_cny or 0) for _, r in entries) + video_registry.attempts_cost(failed), 4)
    best.cost_is_estimate = any(a.actual_cny is None for a in best.video_attempts)
    best.video_candidates = records
    best.first_frame_candidates = first.first_frame_candidates
    log.info("[video-candidates] %d 选 1：第 %d 条 score=%s", len(entries), best_i + 1, records[best_i]["score"])
    return best


@observe(name="image_to_video", as_type="generation")
async def generate_clip(
    image_prompt: str,
    kling_prompt: str,
    output_path: str,
    style: StyleTemplate,
    duration_sec: int = 5,
    quality: str = "standard",
    character_ref_path: str | None = None,
    first_frame_path: str | None = None,
    camera_control: dict | None = None,
    storyboard_id: str | None = None,
    clip_no: int | None = None,
    provider: str | None = None,
    ref_image_paths: list[str] | None = None,
    retry_budget_cny: float | None = None,
    product_ref_only: bool = False,
    take_run=None,
    single_video: bool = False,
    existing_task: str | None = None,
    on_fallback=None,
) -> VideoResult:
    """
    Complete pipeline: text/image prompt -> first frame -> image-to-video.

    ``existing_task``: collect this video, which ``provider`` already took from ``first_frame_path``.
    ``on_fallback``: see :func:`video_registry.generate_video`.

    Round 2: ``provider`` picks the video model (default settings.visual_video_provider),
    ``ref_image_paths`` are extra character references for models that accept them,
    settings.first_frame_candidates > 1 generates several first frames and keeps the best.
    """
    cfg = get_settings()
    blocking = bool(getattr(cfg, "text_artifact_guard_blocking", _TEXT_ARTIFACT_GUARD_BLOCKING))
    max_video_attempts = max(1, int(getattr(cfg, "text_artifact_max_retries", _VIDEO_ARTIFACT_MAX_ATTEMPTS)))
    max_consistency_retries = max(0, int(getattr(cfg, "consistency_max_auto_retries", 1)))

    work_dir = os.path.dirname(output_path) or "."
    os.makedirs(work_dir, exist_ok=True)

    base_name = os.path.splitext(os.path.basename(output_path))[0]
    generated_first_frame_path = os.path.join(work_dir, f"{base_name}_first_frame.png")
    safe_image_prompt = _fit_prompt_length(sanitize_visual_prompt(style.enrich_image_prompt(image_prompt)))
    safe_kling_prompt = _fit_prompt_length(sanitize_visual_prompt(kling_prompt))
    last_report = None
    first_frame_clip_score: float | None = None
    first_frame_clip_passed = True
    first_frame_clip_warning = ""
    extra_attempts = 0
    last_result: VideoResult | None = None
    n_candidates = max(1, int(getattr(cfg, "first_frame_candidates", 1) or 1))
    candidate_records: list[dict] = []
    if single_video:
        max_video_attempts = 1
        retry_budget_cny = 0.0
    if take_run:
        # The outer purchase owns the complete attempt count, including any retry.
        n_candidates = max_video_attempts = 1
        retry_budget_cny = 0.0
        if take_run.retry:
            safe_image_prompt = _stronger_textless_prompt(safe_image_prompt)
            safe_kling_prompt = _stronger_textless_prompt(safe_kling_prompt)

    attempts: list[VideoAttempt] = []
    frame_charges: list[float | None] = []

    def bought_frame(charge: float | None) -> None:
        nonlocal retry_budget_cny
        frame_charges.append(charge)
        if charge is not None and retry_budget_cny is not None:
            retry_budget_cny = max(0.0, retry_budget_cny - max(0.0, charge - cfg.image_cost_cny))

    def add_bought(exc: Exception) -> None:
        """What was bought before the error still has to reach the books."""
        exc.video_attempts = attempts + getattr(exc, "video_attempts", [])
        exc.generated_frame_count = len(frame_charges)
        exc.frame_charges_cny = frame_charges.copy()

    async def note_fallback(cut_off: Exception) -> None:
        add_bought(cut_off)
        await on_fallback(cut_off)

    for clip_attempt in range(max_video_attempts):
        image_prompt_for_attempt = safe_image_prompt
        kling_prompt_for_attempt = safe_kling_prompt
        chained_first_frame = first_frame_path

        if clip_attempt:
            # A video retry buys another first frame even if we started with a tail.
            if retry_budget_cny is not None:
                retry_cost = video_registry.estimate_cost(provider, duration_sec, quality) + n_candidates * cfg.image_cost_cny
                if retry_cost > retry_budget_cny:
                    break
                retry_budget_cny -= retry_cost
            extra_attempts += 1
            image_prompt_for_attempt = _stronger_textless_prompt(safe_image_prompt)
            kling_prompt_for_attempt = _stronger_textless_prompt(safe_kling_prompt)
            chained_first_frame = None
            if first_frame_path:
                log.warning("[pipeline] video artifact retry drops chained first frame reuse")

        if chained_first_frame:
            if not os.path.isfile(chained_first_frame):
                raise FileNotFoundError(f"链式首帧不存在: {chained_first_frame}")
            image_path_for_video = chained_first_frame
            log.info("[pipeline] step1 reuse chained first frame -> %s", chained_first_frame)
        else:
            log.info(
                "[pipeline] step1 generate first frame -> %s (char_ref=%s)",
                generated_first_frame_path,
                bool(character_ref_path),
            )
            max_frame_attempts = max(2, 1 + max_consistency_retries)
            if n_candidates > 1:
                candidate_records = await _first_frame_from_candidates(
                    n_candidates,
                    prompt=image_prompt_for_attempt,
                    target_path=generated_first_frame_path,
                    style=style,
                    character_ref_path=character_ref_path,
                    storyboard_id=storyboard_id,
                    clip_no=clip_no,
                    blocking=blocking,
                    product_ref_only=product_ref_only,
                )
                for candidate in candidate_records:
                    bought_frame(candidate["actual_cny"])
                extra_attempts += n_candidates - 1
                max_frame_attempts = 0  # candidates replace the single-shot retry loop
            consistency_retries_used = 0
            best_score = -1.0
            best_frame_backup = os.path.join(work_dir, f"{base_name}_first_frame_best.png")
            for frame_attempt in range(max_frame_attempts):
                attempt_prompt = image_prompt_for_attempt
                if frame_attempt:
                    attempt_prompt = _stronger_textless_prompt(image_prompt_for_attempt)
                image_result = await generate_image(
                    prompt=attempt_prompt,
                    output_path=generated_first_frame_path,
                    negative_prompt=style.get_negative_prompt(TEXTLESS_NEGATIVE_PROMPT),
                    aspect_ratio=style.aspect_ratio,
                    character_ref_path=character_ref_path,
                    storyboard_id=storyboard_id,
                    clip_no=clip_no,
                )
                charge = getattr(image_result, "cost_cny", None)
                bought_frame(charge)
                if take_run:
                    await take_run.image_ready(actual_cny=charge)
                first_frame_clip_score = image_result.clip_score
                first_frame_clip_passed = image_result.clip_passed
                first_frame_clip_warning = image_result.clip_warning

                if (
                    image_result.clip_score is not None
                    and image_result.clip_score > best_score
                    and os.path.isfile(generated_first_frame_path)
                ):
                    import shutil as _shutil

                    best_score = image_result.clip_score
                    _shutil.copy2(generated_first_frame_path, best_frame_backup)

                report = await asyncio.to_thread(inspect_text_artifacts, generated_first_frame_path)
                if take_run:
                    await take_run.checked(verified=bool(getattr(report, "raw_response", True)))
                has_art = bool(report.has_artifacts)
                if has_art:
                    log.warning(
                        "[pipeline] first frame text artifact advisory, retry=%d blocking=%s type=%s confidence=%.2f evidence=%s reason=%s",
                        frame_attempt + 1,
                        blocking,
                        getattr(report, "artifact_type", "unknown"),
                        float(getattr(report, "confidence", 1.0)),
                        getattr(report, "evidence", ""),
                        report.reason,
                    )

                needs_consistency_retry = (
                    not first_frame_clip_passed
                    and consistency_retries_used < max_consistency_retries
                )
                needs_artifact_retry = has_art and blocking and (frame_attempt + 1 < max_frame_attempts)
                if (needs_consistency_retry or needs_artifact_retry) and retry_budget_cny is not None:
                    if cfg.image_cost_cny > retry_budget_cny:
                        break
                    retry_budget_cny -= cfg.image_cost_cny
                if needs_consistency_retry:
                    consistency_retries_used += 1
                    extra_attempts += 1
                    log.warning(
                        "[pipeline] first frame CLIP consistency low (score=%s), auto-retrying (%d/%d)",
                        first_frame_clip_score,
                        consistency_retries_used,
                        max_consistency_retries,
                    )
                    continue
                if needs_artifact_retry:
                    extra_attempts += 1
                    continue
                break

            if (
                not first_frame_clip_passed
                and os.path.isfile(best_frame_backup)
                and best_score > (first_frame_clip_score if first_frame_clip_score is not None else -1.0)
            ):
                import shutil as _shutil

                _shutil.copy2(best_frame_backup, generated_first_frame_path)
                first_frame_clip_score = best_score
            if os.path.isfile(best_frame_backup):
                try:
                    os.unlink(best_frame_backup)
                except OSError:
                    pass
            image_path_for_video = generated_first_frame_path

        log.info("[pipeline] step2 image-to-video duration=%ds -> %s", duration_sec, output_path)
        i2v_kwargs: dict = {"allow_fallback": False} if take_run or single_video else {}
        if provider:
            i2v_kwargs["provider"] = provider
        if ref_image_paths:
            i2v_kwargs["ref_image_paths"] = list(ref_image_paths)
        if existing_task:
            i2v_kwargs["existing_task"] = existing_task
        # What another model may cost, should the provider take this job and then fail it.
        spare_cny = retry_budget_cny
        if spare_cny is None:  # no cap at all, or one that this caller did not pass on
            spare_cny = 0.0 if getattr(cfg, "project_budget_cny", 0) else math.inf
        try:
            result = await image_to_video(
                image_path=image_path_for_video,
                prompt=kling_prompt_for_attempt,
                output_path=output_path,
                duration_sec=duration_sec,
                aspect_ratio=style.aspect_ratio,
                quality=quality,
                character_ref_path=character_ref_path,
                camera_control=camera_control,
                fallback_budget_cny=spare_cny,
                on_fallback=note_fallback if on_fallback else None,
                **i2v_kwargs,
            )
        except Exception as exc:
            add_bought(exc)
            raise
        if retry_budget_cny is not None:
            # A model that took over after a failed job was paid on top of the quoted one.
            bought = result.video_attempts or [VideoAttempt.from_result(result)]
            first = bought[0]
            if first.actual_cny is not None:
                quoted = video_registry.estimate_cost(first.provider or provider, duration_sec, quality)
                retry_budget_cny -= max(0, first.actual_cny - quoted)
            retry_budget_cny -= video_registry.attempts_cost(bought[1:])
        if candidate_records:
            result.first_frame_candidates = candidate_records
        n_video = max(1, int(getattr(cfg, "video_candidates", 1) or 1))
        if not (take_run or single_video) and n_video > 1 and clip_attempt == 0:
            result = await _best_of_video_candidates(
                result,
                n_video,
                image_path=image_path_for_video,
                prompt=kling_prompt_for_attempt,
                score_prompt=image_prompt_for_attempt,
                output_path=output_path,
                duration_sec=duration_sec,
                aspect_ratio=style.aspect_ratio,
                quality=quality,
                character_ref_path=character_ref_path,
                camera_control=camera_control,
                i2v_kwargs=i2v_kwargs,
                product_ref_only=product_ref_only,
            )
        attempts.extend(result.video_attempts or [VideoAttempt.from_result(result)])
        result.video_attempts = attempts.copy()
        result.generated_frame_count = len(frame_charges)
        result.frame_charges_cny = frame_charges.copy()
        result.clip_score = first_frame_clip_score
        result.clip_passed = first_frame_clip_passed
        result.clip_warning = first_frame_clip_warning
        result.extra_attempts = extra_attempts
        result.first_frame_source = "fresh" if image_path_for_video == generated_first_frame_path else "chain"
        last_result = result
        if take_run:
            return result  # The quoted three-frame review checks artifacts.

        artifact_report = await asyncio.to_thread(_inspect_video_text_artifacts, output_path)
        if not artifact_report:
            return result

        last_report = artifact_report
        log.warning(
            "[pipeline] sampled video text artifact advisory, clip attempt=%d blocking=%s type=%s confidence=%.2f evidence=%s reason=%s frame=%s",
            clip_attempt + 1,
            blocking,
            getattr(artifact_report, "artifact_type", "unknown"),
            float(getattr(artifact_report, "confidence", 1.0)),
            getattr(artifact_report, "evidence", ""),
            artifact_report.reason,
            getattr(artifact_report, "frame_path", ""),
        )
        result.artifact_warning = f"检测到疑似文字/水印伪影（{getattr(artifact_report, 'artifact_type', 'unknown')}）：{artifact_report.reason}"
        if not blocking:
            return result

    if last_result is not None:
        last_result.extra_attempts = extra_attempts
        return last_result

    raise RuntimeError(
        f"video text artifact guard failed after {max_video_attempts} attempts: "
        f"{last_report.reason if last_report else 'unknown artifact'}"
    )


MAX_SHOTS_DEFAULT = 4  # 单角色连续镜数硬上限（与 characters.yaml 默认值对齐）


async def generate_clip_sequence(
    clips: list[dict],
    output_dir: str,
    style: StyleTemplate,
    character_ref_path: str | None = None,
    max_shots: int | None = None,
    chain_frames: bool = True,
) -> list[str]:
    """
    按评估结果依次生成多个视频片段。

    clips 格式:
        [
            {
                "clip_no": 1,
                "duration_sec": 5,
                "scene_summary": "...",
                "image_prompt": "...",
                "kling_prompt": "...",
                "quality": "standard"
            },
        ]

    max_shots: 单角色连续镜数上限（默认 MAX_SHOTS_DEFAULT=4）。
    超过时直接抛出 ValueError，不静默截断（修复硬伤：超限必须显式报错）。
    """
    limit = max_shots if max_shots is not None else MAX_SHOTS_DEFAULT
    if len(clips) > limit:
        raise ValueError(
            f"镜数硬限制触发：请求 {len(clips)} 镜，当前角色上限 {limit} 镜。"
            f"请减少 clips 数量或在 characters.yaml 中调整 max_consecutive_shots。"
            f"（不静默失败，必须显式处理）"
        )

    os.makedirs(output_dir, exist_ok=True)
    paths = []
    prev_tail: str | None = None

    for idx, clip in enumerate(clips):
        clip_no = clip["clip_no"]
        duration = clip.get("duration_sec", 5)
        quality = clip.get("quality", "standard")
        image_prompt = clip.get("image_prompt", clip.get("scene_summary", ""))
        kling_prompt = clip.get("kling_prompt", clip.get("scene_summary", ""))
        camera_control = clip.get("camera_control")
        out_path = os.path.join(output_dir, f"clip_{clip_no:02d}.mp4")
        first_frame_override = prev_tail if chain_frames and prev_tail else None

        log.info(
            "[sequence] clip=%d | %ds | %s | chain=%s | %s...",
            clip_no,
            duration,
            quality,
            bool(first_frame_override),
            image_prompt[:40],
        )
        await generate_clip(
            image_prompt=image_prompt,
            kling_prompt=kling_prompt,
            output_path=out_path,
            style=style,
            duration_sec=duration,
            quality=quality,
            character_ref_path=character_ref_path,
            first_frame_path=first_frame_override,
            camera_control=camera_control,
        )
        paths.append(out_path)

        if chain_frames and idx + 1 < len(clips):
            prev_tail = os.path.join(output_dir, f"tail_{clip_no:02d}.png")
            try:
                extract_last_frame(out_path, prev_tail)
                log.info("[sequence] extracted tail frame for clip %d -> %s", clip_no, os.path.basename(prev_tail))
            except Exception as exc:
                log.warning("[sequence] tail frame extraction failed, next clip falls back to text-to-image: %s", exc)
                prev_tail = None

    return paths


def extract_last_frame(video_path: str, output_path: str) -> str:
    """Extract a clip tail frame for chaining into the next image-to-video call.

    可灵 mp4 容器有 'Late SEI is not implemented' 警告，紧贴末尾 seek 抽不到 keyframe。
    采用 3 策略链式 fallback，命中任一即返回；全失败抛 RuntimeError。
    """
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)

    def _has_frame(p: str) -> bool:
        return os.path.exists(p) and os.path.getsize(p) > 0

    # 策略 1（首选）：-sseof -1.0 + -update 1
    # 反向 seek 到结尾前 1 秒，-update 1 让 ffmpeg 把每个解码帧覆盖写到同一个文件
    # 解码完成后 output_path 自然就是最后一帧。对 Late SEI 容器最鲁棒
    try:
        log.info("[抽尾帧] strategy=sseof_update path=%s", video_path)
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-sseof", "-1.0",
                "-i", video_path,
                "-update", "1",
                "-q:v", "2",
                output_path,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if _has_frame(output_path):
            return output_path
        log.warning("[抽尾帧] strategy=sseof_update 输出为空，降级到 ffprobe_seek")
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        log.warning("[抽尾帧] strategy=sseof_update 失败: %s", exc)

    # 策略 2：ffprobe duration - 0.5s + input-side -ss（旧 ffprobe 路径加大 buffer）
    try:
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                video_path,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        duration_sec = float(probe.stdout.strip())
        if duration_sec <= 0:
            raise ValueError(f"invalid duration={duration_sec}")
        # 关键修复：从 0.04s 改成 0.5s，避开 Late SEI 容器最后段 keyframe 缺失
        seek_sec = max(0.0, duration_sec - 0.5)
        log.info(
            "[抽尾帧] strategy=ffprobe_seek duration=%.2fs seek=%.2fs path=%s",
            duration_sec, seek_sec, video_path,
        )
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-ss", f"{seek_sec:.3f}",
                "-i", video_path,
                "-frames:v", "1",
                "-q:v", "2",
                output_path,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if _has_frame(output_path):
            return output_path
        log.warning("[抽尾帧] strategy=ffprobe_seek 输出为空，降级到 sseof_legacy")
    except (subprocess.CalledProcessError, ValueError, FileNotFoundError) as exc:
        log.warning("[抽尾帧] strategy=ffprobe_seek 失败: %s", exc)

    # 策略 3（最后兜底）：旧 -sseof -0.04 路径（理论上最差，但万一前两个都坏可能它能撑住）
    try:
        log.info("[抽尾帧] strategy=sseof_legacy path=%s", video_path)
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-sseof", "-0.04",
                "-i", video_path,
                "-update", "1",
                "-frames:v", "1",
                "-q:v", "2",
                output_path,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if _has_frame(output_path):
            return output_path
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        log.warning("[抽尾帧] strategy=sseof_legacy 失败: %s", exc)

    raise RuntimeError(f"抽末帧失败或文件为空: {output_path}")


SUPPORTED_XFADE_TRANSITIONS = {
    "fade",
    "fadeblack",
    "fadewhite",
    "dissolve",
    "wipeleft",
    "wiperight",
    "wipeup",
    "wipedown",
    "slideleft",
    "slideright",
    "smoothleft",
    "smoothright",
    "circleopen",
    "circleclose",
    "cut",
}


def _probe_clip_info(video_path: str) -> dict:
    """Probe duration, width, height, and audio presence via ffprobe."""
    import json as _json

    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,width,height,r_frame_rate:format=duration",
            "-of",
            "json",
            video_path,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    data = _json.loads(proc.stdout or "{}")
    duration = float((data.get("format") or {}).get("duration") or 0.0)
    width = 0
    height = 0
    fps = 0.0
    has_audio = False
    for st in data.get("streams") or []:
        if st.get("codec_type") == "video" and width == 0:
            width = int(st.get("width") or 0)
            height = int(st.get("height") or 0)
            num, _, den = str(st.get("r_frame_rate") or "0/1").partition("/")
            try:
                fps = float(num) / float(den or 1) if float(den or 1) else 0.0
            except ValueError:
                fps = 0.0
        elif st.get("codec_type") == "audio":
            has_audio = True
    if duration <= 0 or width <= 0 or height <= 0:
        raise RuntimeError(f"无法读取有效视频流参数: {video_path}")
    # Ensure even dimensions for yuv420p H.264
    width = max(2, width - (width % 2))
    height = max(2, height - (height % 2))
    return {
        "duration": duration,
        "width": width,
        "height": height,
        "has_audio": has_audio,
        "fps": fps if 10 <= fps <= 120 else 0.0,
    }


def _normalize_transition(spec: Any, default_type: str = "fade", default_dur: float = 0.3) -> tuple[str, float]:
    if isinstance(spec, str):
        t = spec.strip().lower() or default_type
        d = 0.0 if t == "cut" else default_dur
    elif isinstance(spec, dict):
        t = str(spec.get("type") or default_type).strip().lower()
        d = 0.0 if t == "cut" else float(spec.get("duration_sec", default_dur))
    else:
        t = str(getattr(spec, "type", default_type) or default_type).strip().lower()
        d = 0.0 if t == "cut" else float(getattr(spec, "duration_sec", default_dur))
    if t not in SUPPORTED_XFADE_TRANSITIONS:
        t = "fade"
    return t, max(0.0, d)


def compute_total_duration_after_transitions(
    clip_durations: list[float],
    transitions: list[Any] | None = None,
    *,
    default_type: str = "fade",
    default_dur: float = 0.3,
) -> float:
    """Calculate total duration = sum(clip_durations) - sum(effective transition overlaps)."""
    if not clip_durations:
        return 0.0
    if len(clip_durations) == 1:
        return round(float(clip_durations[0]), 3)

    total = float(clip_durations[0])
    trans_list = list(transitions or [])
    for idx in range(1, len(clip_durations)):
        raw = trans_list[idx - 1] if idx - 1 < len(trans_list) else {"type": default_type, "duration_sec": default_dur}
        t_type, t_dur = _normalize_transition(raw, default_type=default_type, default_dur=default_dur)
        if t_type == "cut" or t_dur <= 0:
            total += float(clip_durations[idx])
        else:
            clamped = min(t_dur, float(clip_durations[idx - 1]) * 0.4, float(clip_durations[idx]) * 0.4)
            total = total + float(clip_durations[idx]) - clamped
    return round(max(0.1, total), 3)


# near-lossless working copy: captions and the delivery compress re-encode it afterwards
# (same values as layers/L5_postprod/encoding.py; layers stay independent)
_CONCAT_VIDEO_ARGS: list[str] = ["-c:v", "libx264", "-preset", "medium", "-crf", "14", "-pix_fmt", "yuv420p"]


def concat_with_transitions(
    clip_paths: list[str],
    transitions: list[Any] | None,
    output_path: str,
    *,
    target_fps: float | None = None,
    default_type: str = "fade",
    default_dur: float = 0.3,
) -> tuple[str, float]:
    """Concatenate clips with unified encoding and xfade/acrossfade transitions.

    ``target_fps`` defaults to the first clip's own frame rate (no frame dropping or
    duplication); ``cut`` boundaries are real hard cuts, also between faded ones.

    Returns:
        (abs_output_path, actual_duration_sec)
    """
    if not clip_paths:
        raise ValueError("clip_paths cannot be empty")
    abs_paths = [os.path.abspath(p) for p in clip_paths]
    abs_output = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(abs_output) or ".", exist_ok=True)

    infos = [_probe_clip_info(p) for p in abs_paths]
    if len(abs_paths) == 1:
        import shutil as _shutil

        if abs_paths[0] != abs_output:
            _shutil.copy2(abs_paths[0], abs_output)
        return abs_output, round(infos[0]["duration"], 3)

    # The sharpest clip of the same shape sets the size, so one low-resolution draft at the
    # start does not shrink full-resolution shots that follow it.
    shape = infos[0]["width"] / max(1, infos[0]["height"])
    largest = max((i for i in infos if abs(i["width"] / max(1, i["height"]) - shape) <= shape * 0.03),
                  key=lambda i: i["width"] * i["height"], default=infos[0])
    target_w = largest["width"]
    target_h = largest["height"]
    fps_val = float(target_fps or infos[0].get("fps") or 24)
    fps_str = f"{fps_val:.3f}".rstrip("0").rstrip(".")
    all_have_audio = all(info["has_audio"] for info in infos)
    n = len(abs_paths)

    parsed_trans: list[tuple[str, float]] = []
    trans_list = list(transitions or [])
    for idx in range(n - 1):
        raw = trans_list[idx] if idx < len(trans_list) else {"type": default_type, "duration_sec": default_dur}
        t_type, t_dur = _normalize_transition(raw, default_type=default_type, default_dur=default_dur)
        if t_type != "cut" and t_dur > 0:
            t_dur = round(min(t_dur, infos[idx]["duration"] * 0.4, infos[idx + 1]["duration"] * 0.4), 3)
        else:
            t_dur = 0.0
        parsed_trans.append((t_type, t_dur))

    input_args: list[str] = []
    for p in abs_paths:
        input_args.extend(["-i", p])

    filter_parts: list[str] = []
    for idx in range(n):
        filter_parts.append(
            f"[{idx}:v]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
            f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:black,"
            f"fps={fps_str},format=yuv420p,setsar=1,settb=AVTB,setpts=PTS-STARTPTS[v{idx}]"
        )
        if all_have_audio:
            filter_parts.append(
                f"[{idx}:a]aformat=sample_rates=44100:channel_layouts=stereo,asetpts=PTS-STARTPTS[a{idx}]"
            )

    # clips joined by hard cuts form a group (plain concat); groups are joined by xfade
    groups: list[list[int]] = [[0]]
    for idx in range(1, n):
        t_type, t_dur = parsed_trans[idx - 1]
        if t_type == "cut" or t_dur <= 0:
            groups[-1].append(idx)
        else:
            groups.append([idx])
    group_v: list[str] = []
    group_a: list[str] = []
    group_dur: list[float] = []
    for g_idx, members in enumerate(groups):
        group_dur.append(sum(infos[i]["duration"] for i in members))
        if len(members) == 1:
            group_v.append(f"[v{members[0]}]")
            group_a.append(f"[a{members[0]}]")
            continue
        filter_parts.append("".join(f"[v{i}]" for i in members) + f"concat=n={len(members)}:v=1:a=0[gv{g_idx}]")
        group_v.append(f"[gv{g_idx}]")
        if all_have_audio:
            filter_parts.append("".join(f"[a{i}]" for i in members) + f"concat=n={len(members)}:v=0:a=1[ga{g_idx}]")
        group_a.append(f"[ga{g_idx}]")

    if len(groups) == 1:
        filter_parts.append(f"{group_v[0]}null[vout]")
        if all_have_audio:
            filter_parts.append(f"{group_a[0]}anull[aout]")
    else:
        cur_v = group_v[0]
        cur_a = group_a[0]
        cum_dur = group_dur[0]
        for g_idx in range(1, len(groups)):
            # the transition into this group is the one before its first clip
            t_type, t_dur = parsed_trans[groups[g_idx][0] - 1]
            offset = max(0.0, round(cum_dur - t_dur, 3))
            last = g_idx == len(groups) - 1
            next_v = "[vout]" if last else f"[vx{g_idx}]"
            filter_parts.append(
                f"{cur_v}{group_v[g_idx]}xfade=transition={t_type}:duration={t_dur:.3f}:offset={offset:.3f}{next_v}"
            )
            cur_v = next_v
            if all_have_audio:
                next_a = "[aout]" if last else f"[ax{g_idx}]"
                filter_parts.append(f"{cur_a}{group_a[g_idx]}acrossfade=d={t_dur:.3f}:c1=tri:c2=tri{next_a}")
                cur_a = next_a
            cum_dur = cum_dur + group_dur[g_idx] - t_dur

    cmd = [
        "ffmpeg", "-y",
        *input_args,
        "-filter_complex", ";".join(filter_parts),
        "-map", "[vout]",
    ]
    if all_have_audio:
        cmd.extend(["-map", "[aout]", "-c:a", "aac", "-b:a", "192k", "-ar", "44100"])
    else:
        cmd.append("-an")
    cmd.extend([
        *_CONCAT_VIDEO_ARGS,
        "-movflags", "+faststart",
        abs_output,
    ])
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"xfade 转场拼接失败: {(proc.stderr or '')[-400:]}")

    final_info = _probe_clip_info(abs_output)
    return abs_output, round(final_info["duration"], 3)


def concat_clips(clip_paths: list[str], output_path: str) -> str:
    abs_paths = [os.path.abspath(p) for p in clip_paths]
    abs_output = os.path.abspath(output_path)
    list_content = "\n".join(f"file '{p}'" for p in abs_paths)

    list_file = os.path.join(os.path.dirname(abs_output), "concat_list.txt")
    with open(list_file, "w") as f:
        f.write(list_content)

    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_file, "-c", "copy", abs_output],
        check=True,
    )
    os.unlink(list_file)
    return abs_output


def extract_frames(
    video_path: str,
    output_dir: str,
    fps: int = 1,
    max_sec: int = 30,
) -> list[str]:
    import glob as globmod

    os.makedirs(output_dir, exist_ok=True)
    out_pattern = os.path.join(output_dir, "frame_%03d.jpg")
    subprocess.run(
        ["ffmpeg", "-y", "-i", video_path, "-vf", f"fps={fps},scale=720:-2", "-t", str(max_sec), out_pattern],
        check=True,
    )
    return sorted(globmod.glob(os.path.join(output_dir, "frame_*.jpg")))
