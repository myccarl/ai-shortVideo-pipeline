"""Channel-agnostic video generation orchestration service.

Coordinates the full lifecycle:
  1. Script & plan generation (`start_script` / `start_script_from_video`)
  2. Plan confirmation, visual prompt assembly, duration planning, anchor extraction (`confirm_plan`)
  3. Per-clip generation and human review loop (`generate_next_clip`, `review_clip`, `review_clip_from_text`)
  4. Post-production finalization & delivery (`finalize`)

All outbound notifications go through the injected `Notifier`.
All per-conversation state goes through `ConversationStateStore`.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import config.settings as settings_mod
import db.connection as db_connection
import layers.L2_creative.chains as chains
import layers.L2_creative.character_manager as char_mgr
import layers.L2_creative.prompt_director.anchors as anchors_mod
import layers.L2_creative.rating_service as rating_mod
import layers.L3_visual.image_to_video as i2v_mod
from layers.L3_visual import clip_splice
import services.generation.cost as gen_cost
import services.generation.shot_params as shot_params_mod
from services.generation import (
    segments,
    cost_ledger,
    finals,
    frame_batches,
    frame_edit,
    frame_review,
    graph,
    roles,
    selections,
    subjects,
    take_budget,
)
from layers.L3_visual.providers import registry as video_registry
from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError, ProviderTaskFailedError
from layers.L3_visual.providers.task_receipt import RESUMABLE_PROVIDERS, read_task
import layers.L4_audio.audio_analyzer as audio_analyzer_mod
import layers.L4_audio.bgm as bgm_mod
import layers.L4_audio.cost_estimator as cost_mod
import layers.L4_audio.mixer as mixer_mod
import layers.L4_audio.sfx as sfx_mod
import layers.L4_audio.visual_planner as visual_planner_mod
import layers.L4_audio.voiceover as voiceover_mod
import layers.L5_postprod.av_sync as av_sync_mod
import layers.L5_postprod.av_sync_rescue as av_rescue_mod
import layers.L5_postprod.captions as captions_mod
import layers.L5_postprod.cover as cover_mod
import layers.L5_postprod.editor as editor_mod
from core.guard import content_guard
from core.parsers import parse_json_array, parse_json_object
from layers.L2_creative.creative_skills import get_creative_skill
from layers.L2_creative.prompt_director.anchors import StoryAnchors
from layers.L2_creative.rating_service import ScoreOutcome
from layers.L2_creative.review_command import ReviewCommand, parse_review_command
from layers.L2_creative.schemas import get_shot_narration_char_limit
from layers.L2_creative.style_engine import StyleTemplate, get_template
from layers.L3_visual.prompt_safety import sanitize_visual_prompt
from layers.L5_postprod.av_sync import AVDriftTooLargeError, AvSyncReport
from layers.L5_postprod.captions import CaptionItem
from layers.L5_postprod.text_normalizer import to_simplified_zh
from services.generation.clip_status import ClipStatus
from services.generation.formatting import (
    format_av_sync_summary,
    format_duration_plan,
    format_score_summary,
)
from services.generation.notifier import Notifier, RoutedNotifier
from services.generation.persistence import GenerationPersistence
from services.generation.quality import QualityReport
from services.generation.state import (
    DEFAULT_STYLE,
    ConversationData,
    ConversationStateStore,
    get_state_store,
)

log = logging.getLogger(__name__)


async def _refresh_custom_characters() -> None:
    """Load user-created characters into character_manager (also needed in the ARQ worker)."""
    from services.characters.store import refresh_if_stale

    await refresh_if_stale()

_CAMERA_TYPES = {
    "push_in",
    "pull_out",
    "pan_left",
    "pan_right",
    "tilt_up",
    "tilt_down",
    "orbit",
    "static",
}


# ── Pure helpers (re-exported for compatibility) ──────────────────────────────


def split_caption_text(text: str, max_chars: int = 15) -> list[str]:
    """Split Chinese narration into short burn-in subtitle chunks."""
    text = re.sub(r"\s+", "", to_simplified_zh(str(text or "").strip()))
    if not text:
        return []

    chunks: list[str] = []
    buf = ""
    for ch in text:
        buf += ch
        if ch in "，。！？；、,.!?;" or len(buf) >= max_chars:
            piece = buf.strip("，。！？；、,.!?; ")
            if piece:
                chunks.append(piece)
            buf = ""
    tail = buf.strip("，。！？；、,.!?; ")
    if tail:
        chunks.append(tail)
    return chunks


def build_timed_captions_from_text(
    text: str,
    total_duration_sec: float,
    max_chars: int = 15,
) -> list[CaptionItem]:
    chunks = split_caption_text(text, max_chars=max_chars)
    if not chunks or total_duration_sec <= 0:
        return []

    total_chars = max(1, sum(len(c) for c in chunks))
    cursor = 0.0
    items: list[CaptionItem] = []
    min_duration = 0.85
    for idx, chunk in enumerate(chunks):
        if idx == len(chunks) - 1:
            end = total_duration_sec
        else:
            duration = max(min_duration, total_duration_sec * len(chunk) / total_chars)
            end = min(total_duration_sec, cursor + duration)
        if end - cursor >= 0.2:
            items.append(CaptionItem(text=chunk, start_sec=round(cursor, 2), end_sec=round(end, 2)))
        cursor = end
        if cursor >= total_duration_sec:
            break
    return items


def build_timed_captions_from_plan(
    clips: list[dict],
    fallback: list[str] | None = None,
) -> list[CaptionItem]:
    items: list[CaptionItem] = []
    cursor = 0.0

    for clip in clips:
        text = to_simplified_zh((clip.get("narration_segment") or clip.get("scene_summary") or "").strip())
        duration = float(clip.get("duration_sec") or 0)
        if not text or duration <= 0:
            continue
        chunks = split_caption_text(text)
        if chunks:
            per = duration / len(chunks)
            for idx, chunk in enumerate(chunks):
                items.append(
                    CaptionItem(
                        text=chunk,
                        start_sec=round(cursor + idx * per, 2),
                        end_sec=round(cursor + (idx + 1) * per, 2),
                    )
                )
        else:
            items.append(
                CaptionItem(
                    text=text,
                    start_sec=round(cursor, 2),
                    end_sec=round(cursor + duration, 2),
                )
            )
        cursor += duration

    if items:
        return items

    fallback = fallback or []
    if not fallback:
        return []

    total = max(float(cursor), float(len(fallback)))
    per = total / len(fallback)
    return [
        CaptionItem(
            text=text.strip()[:15],
            start_sec=round(i * per, 2),
            end_sec=round((i + 1) * per, 2),
        )
        for i, text in enumerate(fallback)
        if text and text.strip()
    ]


def rebuild_timed_captions_from_narration(
    clips_spec: list[dict],
    narration_text: str,
    voiceover_duration_sec: float,
) -> list[CaptionItem]:
    """统一从 narration 重建字幕，绝不用 LLM captions。"""
    items = build_timed_captions_from_plan(clips_spec)
    if items:
        return items
    if narration_text and voiceover_duration_sec > 0:
        return build_timed_captions_from_text(
            narration_text,
            total_duration_sec=voiceover_duration_sec,
        )
    return []


def safe_visual_prompt(prompt: str, *, fallback: str = "") -> str:
    return sanitize_visual_prompt(prompt, fallback=fallback)


def shot_map_from_visual(visual: dict) -> dict[int, dict]:
    shots = visual.get("shots") if isinstance(visual, dict) else None
    if not isinstance(shots, list):
        return {}
    result: dict[int, dict] = {}
    for idx, shot in enumerate(shots, start=1):
        if not isinstance(shot, dict):
            continue
        try:
            shot_no = int(shot.get("shot_no") or idx)
        except (TypeError, ValueError):
            shot_no = idx
        result[shot_no] = shot
    return result


def shot_template_map(style_name: str) -> dict[int, dict]:
    try:
        shots = chains.get_shot_template(style_name)
    except Exception as exc:
        log.warning("[端到端] 分镜模板读取失败: %s", exc)
        return {}
    result: dict[int, dict] = {}
    for idx, shot in enumerate(shots, start=1):
        if not isinstance(shot, dict):
            continue
        try:
            shot_no = int(shot.get("shot_no") or idx)
        except (TypeError, ValueError):
            shot_no = idx
        result[shot_no] = shot
    return result


def normalize_camera_control(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None

    camera_type = str(value.get("type") or "").strip()
    if camera_type not in _CAMERA_TYPES:
        return None

    raw_config = value.get("config")
    if not isinstance(raw_config, dict):
        raw_config = {}

    config: dict[str, int] = {}
    for key in ("horizontal", "vertical", "zoom"):
        try:
            num = int(float(raw_config.get(key, 0)))
        except (TypeError, ValueError):
            num = 0
        config[key] = max(-10, min(10, num))

    return {"type": camera_type, "config": config}


def classify_error(exc: Exception) -> str:
    """Map runtime errors into P9 fail_records error_code buckets."""
    msg = str(exc).lower()
    type_name = type(exc).__name__
    if "timeout" in msg and ("tts" in msg or "websocket" in msg):
        return "TTS_TIMEOUT"
    if "kling" in msg or "1201" in msg or "image2video" in msg or "可灵" in str(exc):
        return "KLING_FAILED"
    if "drift" in msg or "av_sync" in msg or "AVDriftTooLargeError" in type_name:
        return "AV_DRIFT"
    if "text" in msg and "artifact" in msg:
        return "TEXT_LIKE_DETECTED"
    if "narration" in msg and ("超过" in str(exc) or "too long" in msg):
        return "PROMPT_TOO_LONG"
    return "OTHER"


def parse_visual_review_command(text: str) -> tuple[str, str]:
    raw = str(text or "").strip()
    if raw in {"1", "1.", "1.继续", "继续", "确认", "确认片段"}:
        return "continue", ""
    if raw.startswith("2") or raw.startswith("重新生成"):
        for sep in (":", "："):
            if sep in raw:
                return "regenerate", raw.split(sep, 1)[1].strip()
        return "regenerate", ""
    if raw.startswith("3") or raw.startswith("取消"):
        for sep in (":", "："):
            if sep in raw:
                return "cancel", raw.split(sep, 1)[1].strip()
        return "cancel", ""
    return "", ""


def remember_visual_review_action(style_name: str, action: str, note: str) -> None:
    try:
        from core.dreaming_scheduler import MemoryProposal, append_approved_memory

        prompt_rule = {
            "continue": "用户人工审核通过当前视觉片段，类似画面表达可继续沿用。",
            "regenerate": f"用户要求重生成视觉片段，修改意见：{note or '未填写具体意见'}。后续生成要优先遵守这类人工改动偏好。",
            "cancel": f"用户取消了当前视频生成，原因或上下文：{note or '未填写具体原因'}。后续类似方向应谨慎生成。",
        }.get(action, note)
        append_approved_memory(
            MemoryProposal(
                id=uuid.uuid4().hex[:8].upper(),
                style_name=style_name or "global",
                insight="人工片段审核反馈",
                evidence=note or action,
                prompt_rule=prompt_rule,
                confidence=0.85,
            )
        )
    except Exception as exc:
        log.warning("[visual_review] memory write skipped: %s", exc)


async def download_video_url(
    url: str,
    dest_dir: str,
    *,
    login_hint: str = "请直接把视频上传到聊天，bot 会自动识别并改编。",
) -> str:
    """Download video to dest_dir via yt-dlp and return local path."""
    out_tmpl = os.path.join(dest_dir, "source.%(ext)s")
    dl_args = ["-o", out_tmpl, "--no-playlist", "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/mp4/best"]
    cookies_file = settings_mod.get_settings().ytdlp_cookies_file
    if cookies_file and os.path.isfile(cookies_file):
        dl_args += ["--cookies", cookies_file]
        log.info("[改编] 使用 cookies 文件: %s", cookies_file)
    dl_args.append(url)
    exe = shutil.which("yt-dlp")
    cmd = ([exe] + dl_args) if exe else ([sys.executable, "-m", "yt_dlp"] + dl_args)
    log.info("[改编] yt-dlp 下载: %s", url)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if result.returncode != 0:
        err = result.stderr
        if "412" in err or "Precondition Failed" in err:
            raise RuntimeError(
                "B站下载需要登录态（HTTP 412）。\n"
                f"{login_hint}\n"
                "或在服务器配置 YTDLP_COOKIES_FILE 路径。"
            )
        raise RuntimeError(f"yt-dlp 下载失败: {err[-300:]}")
    for fname in os.listdir(dest_dir):
        if fname.startswith("source."):
            return os.path.join(dest_dir, fname)
    raise RuntimeError("yt-dlp 下载成功但找不到输出文件")


async def record_video_output(
    *,
    conversation_id: str,
    source: str,
    style_name: str,
    theme: str,
    title: str,
    narration: str,
    tags: list[str] | None,
    video_path: str,
    cover_path: str | None,
    quality_score: float | None = None,
    plan_id: str | None = None,
) -> str:
    from db.models import VideoRecord

    video_id = uuid.uuid4().hex[:10].upper()
    async with db_connection.get_session_factory()() as session:
        session.add(
            VideoRecord(
                id=video_id,
                plan_id=plan_id,
                chat_id=conversation_id,
                source=source,
                style_name=style_name,
                theme=theme,
                title=title,
                narration=narration,
                tags=tags or [],
                video_path=video_path,
                cover_path=cover_path or "",
                quality_score=quality_score,
            )
        )
        await session.commit()
    return video_id


# ── GenerationOrchestrator ────────────────────────────────────────────────────


class GenerationOrchestrator:
    """Channel-agnostic video generation orchestrator."""

    def __init__(
        self,
        notifier: Notifier,
        state_store: ConversationStateStore | None = None,
        persistence: GenerationPersistence | None = None,
        *,
        session_chat_id: str | None = None,
    ) -> None:
        self.notifier = notifier
        self.state_store = state_store or get_state_store()
        self.persistence = persistence or GenerationPersistence()
        self._session_chat_id = session_chat_id

    # ── Conversation preference & state API ──────────────────────────────────

    async def get_state(self, conversation_id: str) -> ConversationData:
        return await self.state_store.get(conversation_id)

    async def set_style(self, conversation_id: str, style_name: str) -> StyleTemplate:
        tpl = get_template(style_name)
        await self.state_store.save(conversation_id, style_name=style_name)
        return tpl

    async def set_character(self, conversation_id: str, character_name: str):
        await _refresh_custom_characters()
        char = char_mgr.get_character(character_name)
        if char is not None and char.deleted:
            # 已删除的自建角色只给老项目续跑用，不能再选给新项目
            char = None
        if char is not None:
            await self.state_store.save(conversation_id, character_key=char.key)
        return char

    async def set_skill(self, conversation_id: str, skill_name: str) -> Any:
        skill = get_creative_skill(skill_name)
        if skill is None:
            return None
        state = await self.state_store.get(conversation_id)
        next_style = state.style_name
        try:
            get_template(skill.default_prompt_style)
            next_style = skill.default_prompt_style
        except KeyError as exc:
            log.warning("[creative_skills] default style missing for %s: %s", skill.id, exc)
        await self.state_store.save(
            conversation_id,
            skill_id=skill.id,
            style_name=next_style,
            skill_intensity=skill.default_intensity,
            skill_shot_template_key=skill.shot_template_key,
            skill_prompt_director_config_key=skill.prompt_director_config_key,
        )
        return skill

    # ── Failure & rating helpers ─────────────────────────────────────────────

    async def record_failure(
        self,
        conversation_id: str,
        *,
        stage: str,
        exc: Exception,
        session_id: str | None = None,
        error_code: str | None = None,
        metadata: dict | None = None,
    ) -> None:
        """Best-effort P9 fail_records write; never blocks video generation."""
        try:
            gs_id = session_id or (await self.state_store.get(conversation_id)).get("generation_session_id")
            await rating_mod.record_fail(
                session_id=gs_id,
                stage=stage,
                error_code=error_code or classify_error(exc),
                error_message=str(exc),
                metadata=metadata,
            )
        except Exception as fail_exc:
            log.warning("[端到端] P9 record_fail 失败（不阻断）: %s", fail_exc)

    async def submit_final_score(
        self,
        conversation_id: str,
        score: int,
    ) -> ScoreOutcome | None:
        state = await self.state_store.get(conversation_id)
        pending_sid = state.get("pending_final_score_session_id")
        if not pending_sid:
            return None
        outcome: ScoreOutcome | None = None
        try:
            outcome = await rating_mod.record_final_score(pending_sid, score)
            await self.notifier.send_text(conversation_id, format_score_summary(outcome))
        except Exception as exc:
            log.warning("[端到端] P9 record_final_score 失败: %s", exc)
            await self.notifier.send_text(conversation_id, f"评分记录失败：{exc}")
        await self.state_store.pop_keys(conversation_id, "pending_final_score_session_id")
        return outcome

    async def _send_final_score_prompt(self, conversation_id: str, gs_id: str) -> None:
        await self.state_store.save(conversation_id, pending_final_score_session_id=gs_id)
        await self.notifier.send_text(
            conversation_id,
            "视频已完成。请给本次效果打 1-10 分（10 最好）："
            "\n - 直接回数字（如 `8`）"
            "\n - 或 `评分 8`"
            "\n - >=6 分自动写入偏好库，下次类似生成会参考",
        )

    async def _notify_video_ready(self, conversation_id: str) -> None:
        from layers.L6_distribution.publisher import build_publish_card

        state = await self.state_store.get(conversation_id)
        session_data = state.payload
        if not session_data or "last_video_path" not in session_data:
            return

        msg = build_publish_card(
            title=session_data.get("last_title", ""),
            video_path=session_data["last_video_path"],
            tags=session_data.get("last_tags", []),
            cover_path=session_data.get("last_cover_path"),
        )
        await self.notifier.send_text(conversation_id, msg)

    async def _attempt_av_rescue_guarded(
        self,
        conversation_id: str,
        *,
        mixed_path: str,
        video_path: str,
        voiceover_path: str,
        narration_text: str,
        drift_err: AVDriftTooLargeError,
        output_dir: str,
        voice_key: str,
        storyboard_id: str | None = None,
    ) -> str | None:
        log.info(
            "[av_rescue] triggered drift=%+.2fs video=%.2fs audio=%.2fs",
            drift_err.report.drift_sec,
            drift_err.report.video_sec,
            drift_err.report.voiceover_sec,
        )
        rescue = await av_rescue_mod.attempt_rescue(
            mixed_path=mixed_path,
            video_path=video_path,
            voiceover_path=voiceover_path,
            narration_text=narration_text,
            drift_sec=drift_err.report.drift_sec,
            output_dir=output_dir,
            tts_voice_key=voice_key,
            storyboard_id=storyboard_id,
        )
        if rescue.success and rescue.new_mixed_path:
            await self.notifier.send_text(
                conversation_id,
                (
                    f"🛟 自动救援成功（{rescue.strategy.value}）："
                    f"漂移 {drift_err.report.drift_sec:+.2f}s → {rescue.new_drift_sec:+.2f}s，"
                    f"成本 ¥{rescue.cost_cny:.2f}"
                ),
            )
            return rescue.new_mixed_path
        await self.notifier.send_text(conversation_id, f"🔴 救援失败：{rescue.message}")
        return None

    # ── Stage 1: Script & evaluation generation ──────────────────────────────

    async def start_script(
        self,
        conversation_id: str,
        mode: str,
        user_input: str,
        *,
        style_name: str | None = None,
        vertical_key: str | None = None,
        login_hint: str = "请直接把视频上传到聊天，bot 会自动识别并改编。",
    ) -> dict[str, Any] | None:
        """Run a script-creation chain and persist evaluation plans for confirmation."""
        state = await self.state_store.get(conversation_id)
        resolved_style_name = style_name or state.style_name
        style = get_template(resolved_style_name)

        await self.notifier.emit_progress(
            conversation_id, "script", 10, f"开始创作（mode={mode}）"
        )

        if mode == "vertical":
            return await self._run_vertical(
                conversation_id,
                user_input,
                style,
                vertical_key or style.name,
            )
        if mode == "creative":
            return await self._run_creative(conversation_id, user_input, style)
        if mode == "reference":
            return await self._run_reference(conversation_id, user_input, style)
        if mode == "baogai":
            return await self._run_baogai(conversation_id, user_input, style)
        if mode == "rewrite":
            return await self._run_rewrite(conversation_id, user_input, style)
        if mode == "rewrite_vlm":
            return await self._run_rewrite_vlm(
                conversation_id,
                user_input,
                style,
                login_hint=login_hint,
            )
        raise ValueError(f"Unsupported script mode: {mode}")

    async def start_script_from_video(
        self,
        conversation_id: str,
        video_path: str,
        *,
        source_label: str = "（上传视频）",
        theme: str = "上传视频",
        style_name: str | None = None,
    ) -> dict[str, Any] | None:
        """Analyze a local video file with VLM + audio analyzer and generate rewrite plans."""
        state = await self.state_store.get(conversation_id)
        style = get_template(style_name or state.style_name)
        return await self._run_vlm_on_local_video(
            conversation_id,
            video_path=video_path,
            style=style,
            source_text=source_label,
            theme=theme,
            character_key=state.character_key,
        )

    async def _run_creative(
        self,
        conversation_id: str,
        theme: str,
        style: StyleTemplate,
    ) -> dict[str, Any] | None:
        await self.notifier.send_text(conversation_id, f"创意链启动（风格：{style.display_name}）...")
        scripts = await chains.lobster_creative(theme, style)
        ok, reason = content_guard(scripts)
        if not ok:
            await self.notifier.send_text(conversation_id, f"内容被拦截：{reason}")
            return None

        review = chains.lobster_review(scripts, style)
        await self.notifier.send_long(conversation_id, f"解说稿审核完成：\n{review}")

        evaluation = await chains.lobster_evaluate(review)
        if not evaluation.get("plans"):
            raise RuntimeError("评估链未返回可用方案")
        msg, _cost = chains.format_evaluation(evaluation)
        await self.notifier.send_text(conversation_id, msg)

        await self.state_store.save(
            conversation_id,
            scripts=review,
            evaluation=evaluation,
            style_name=style.name,
            current_theme=theme,
            source="creative",
        )
        await self.notifier.emit_progress(conversation_id, "script", 100, "脚本方案已生成")
        return evaluation

    async def _run_reference(
        self,
        conversation_id: str,
        ref_input: str,
        style: StyleTemplate,
    ) -> dict[str, Any] | None:
        await self.notifier.send_text(conversation_id, f"参考改编启动（风格：{style.display_name}）...")
        scripts = await chains.lobster_reference(ref_input, style)
        ok, reason = content_guard(scripts)
        if not ok:
            await self.notifier.send_text(conversation_id, f"内容被拦截：{reason}")
            return None

        evaluation = await chains.lobster_evaluate(scripts)
        if not evaluation.get("plans"):
            raise RuntimeError("评估链未返回可用方案")
        msg, _cost = chains.format_evaluation(evaluation)
        await self.notifier.send_text(conversation_id, msg)

        await self.state_store.save(
            conversation_id,
            scripts=scripts,
            evaluation=evaluation,
            style_name=style.name,
            current_theme=ref_input,
            source="reference",
        )
        await self.notifier.emit_progress(conversation_id, "script", 100, "脚本方案已生成")
        return evaluation

    async def _run_baogai(
        self,
        conversation_id: str,
        source: str,
        style: StyleTemplate,
    ) -> dict[str, Any] | None:
        await self.notifier.send_text(conversation_id, f"爆改链启动（风格：{style.display_name}）...")
        scripts = await chains.lobster_baogai(source, style)
        ok, reason = content_guard(scripts)
        if not ok:
            await self.notifier.send_text(conversation_id, f"爆改内容被拦截：{reason}")
            return None

        evaluation = await chains.lobster_evaluate(scripts)
        if not evaluation.get("plans"):
            raise RuntimeError("评估链未返回可用方案")
        msg, _cost = chains.format_evaluation(evaluation)
        await self.notifier.send_text(conversation_id, msg)

        await self.state_store.save(
            conversation_id,
            scripts=scripts,
            evaluation=evaluation,
            style_name=style.name,
            current_theme=source,
            source="baogai",
        )
        await self.notifier.emit_progress(conversation_id, "script", 100, "脚本方案已生成")
        return evaluation

    async def _run_vertical(
        self,
        conversation_id: str,
        theme: str,
        style: StyleTemplate,
        vertical_key: str,
    ) -> dict[str, Any] | None:
        await self.notifier.send_text(
            conversation_id,
            f"「{style.display_name}」模式启动，主题：{theme}...",
        )
        from layers.L2_creative import script_craft

        facts = await script_craft.research_topic(theme)
        if facts:
            await self.notifier.send_long(conversation_id, f"选题调研（素材卡）：\n{facts}")
        scripts = await chains.lobster_vertical(theme, style, vertical_key, **({"facts": facts} if facts else {}))
        ok, reason = content_guard(scripts)
        if not ok:
            await self.notifier.send_text(conversation_id, f"内容被拦截：{reason}")
            return None

        review = await script_craft.edit_scripts(scripts, theme, facts)
        await self.notifier.send_long(conversation_id, f"解说稿审核完成：\n{review}")

        evaluation = await chains.lobster_evaluate(review)
        if not evaluation.get("plans"):
            raise RuntimeError("评估链未返回可用方案")
        msg, _cost = chains.format_evaluation(evaluation)
        await self.notifier.send_text(conversation_id, msg)

        await self.state_store.save(
            conversation_id,
            scripts=review,
            evaluation=evaluation,
            style_name=style.name,
            current_theme=theme,
            source=vertical_key,
        )
        await self.notifier.emit_progress(conversation_id, "script", 100, "脚本方案已生成")
        return evaluation

    async def _run_rewrite(
        self,
        conversation_id: str,
        source: str,
        style: StyleTemplate,
    ) -> dict[str, Any] | None:
        await self.notifier.send_text(conversation_id, f"改写链启动（风格：{style.display_name}）...")
        scripts = await chains.lobster_rewrite(source, style)
        ok, reason = content_guard(scripts)
        if not ok:
            await self.notifier.send_text(conversation_id, f"改写内容被拦截：{reason}")
            return None

        evaluation = await chains.lobster_evaluate(scripts)
        if not evaluation.get("plans"):
            raise RuntimeError("评估链未返回可用方案")
        msg, _cost = chains.format_evaluation(evaluation)
        await self.notifier.send_text(conversation_id, msg)

        await self.state_store.save(
            conversation_id,
            scripts=scripts,
            evaluation=evaluation,
            style_name=style.name,
            current_theme=source,
            source="rewrite",
        )
        await self.notifier.emit_progress(conversation_id, "script", 100, "脚本方案已生成")
        return evaluation

    async def _run_vlm_on_local_video(
        self,
        conversation_id: str,
        *,
        video_path: str,
        style: StyleTemplate,
        source_text: str,
        theme: str,
        character_key: str,
    ) -> dict[str, Any] | None:
        await self.notifier.send_text(
            conversation_id,
            "正在用 GLM-4V 分析视频画面（6 帧） + librosa/Whisper 分析 BGM...",
        )
        understanding, audio = await asyncio.gather(
            chains.analyze_video_with_vlm(video_path, num_frames=6),
            audio_analyzer_mod.analyze_audio(video_path),
            return_exceptions=False,
        )
        audio_summary = (
            f"  BGM：{audio.bpm} BPM（{audio.tempo_label}）"
            f"{'，有人声' if audio.has_vocals else '，纯BGM'}"
            if audio.has_audio
            else "  BGM：无音轨"
        )
        await self.notifier.send_text(
            conversation_id,
            f"视频理解完成：\n"
            f"  类型：{understanding.video_type}/{understanding.sub_type or '-'}（能量{understanding.energy_level or '-'}）\n"
            f"  人物：{understanding.character_appearance[:60]}\n"
            f"  行为：{understanding.core_action[:60]}\n"
            f"  场景：{understanding.setting[:60]}\n"
            f"{audio_summary}\n"
            f"开始改写...",
        )

        char_name = ""
        if character_key:
            char_obj = char_mgr.get_character(character_key)
            char_name = char_obj.display_name if char_obj else character_key

        scripts = await chains.lobster_rewrite_vlm(
            source_text=source_text,
            style=style,
            understanding=understanding,
            audio=audio,
            character_name=char_name,
        )
        ok, reason = content_guard(scripts)
        if not ok:
            await self.notifier.send_text(conversation_id, f"内容被拦截：{reason}")
            return None

        evaluation = await chains.lobster_evaluate(scripts)
        if not evaluation.get("plans"):
            raise RuntimeError("评估链未返回可用方案")
        msg, _ = chains.format_evaluation(evaluation)
        await self.notifier.send_text(conversation_id, msg)
        await self.state_store.save(
            conversation_id,
            scripts=scripts,
            evaluation=evaluation,
            style_name=style.name,
            current_theme=theme,
            source="rewrite_vlm",
        )
        await self.notifier.emit_progress(conversation_id, "script", 100, "VLM 改编方案已生成")
        return evaluation

    async def _run_rewrite_vlm(
        self,
        conversation_id: str,
        source: str,
        style: StyleTemplate,
        *,
        login_hint: str,
    ) -> dict[str, Any] | None:
        is_url = source.startswith("http://") or source.startswith("https://")
        tmp_dir = None
        video_path = None

        try:
            if is_url:
                await self.notifier.send_text(conversation_id, f"正在下载视频（yt-dlp）...\n{source[:80]}")
                tmp_dir = tempfile.mkdtemp(prefix="rewrite_vlm_")
                video_path = await download_video_url(source, tmp_dir, login_hint=login_hint)
                await self.notifier.send_text(conversation_id, "下载完成，开始多帧分析（6 帧）...")
            elif os.path.isfile(source):
                video_path = source
                await self.notifier.send_text(
                    conversation_id,
                    f"本地视频：{os.path.basename(source)}，开始多帧分析...",
                )
            else:
                await self.notifier.send_text(conversation_id, "未识别为视频路径/链接，以文字内容改编...")
                scripts = await chains.lobster_rewrite(source, style)
                ok, reason = content_guard(scripts)
                if not ok:
                    await self.notifier.send_text(conversation_id, f"内容被拦截：{reason}")
                    return None
                evaluation = await chains.lobster_evaluate(scripts)
                if not evaluation.get("plans"):
                    raise RuntimeError("评估链未返回可用方案")
                msg, _ = chains.format_evaluation(evaluation)
                await self.notifier.send_text(conversation_id, msg)
                await self.state_store.save(
                    conversation_id,
                    scripts=scripts,
                    evaluation=evaluation,
                    style_name=style.name,
                    current_theme=source,
                    source="rewrite_text",
                )
                return evaluation

            state = await self.state_store.get(conversation_id)
            return await self._run_vlm_on_local_video(
                conversation_id,
                video_path=video_path,
                style=style,
                source_text=source if not is_url else f"视频链接：{source}",
                theme=source,
                character_key=state.character_key,
            )
        finally:
            if tmp_dir:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    # ── Stage 2: Confirm plan, prepare editable storyboard, and start generation ─

    @staticmethod
    def _resolve_video_provider(session: dict[str, Any]) -> str:
        """Project-level video model (Round 2); falls back to settings.visual_video_provider."""
        default = video_registry.default_provider_name()
        name = str((session or {}).get("video_provider") or "").strip().lower() or default
        try:
            video_registry.get_capabilities(name)
        except KeyError:
            log.warning("[端到端] 未知视频模型 %s，改用默认 %s", name, default)
            return default
        return name

    @staticmethod
    async def _character_ref_images(character: Any, video_provider: str) -> list[str]:
        """Pick multi-angle reference images for providers that accept them (Round 2 Step 4)."""
        if not character:
            return []
        max_n = video_registry.get_capabilities(video_provider).max_ref_images
        if max_n <= 0:
            return []
        from services.characters import assets as char_assets

        try:
            return await char_assets.select_ref_images(character, max_n)
        except Exception as exc:  # noqa: BLE001 - reference images are best-effort
            log.warning("[端到端] 读取角色参考图失败，只用首帧：%s", exc)
            return []

    async def prepare_storyboard(
        self,
        conversation_id: str,
        choice: int = 1,
    ) -> dict[str, Any] | None:
        """Prepare visual prompts, duration plan, anchors, and persist Storyboard/Clips without generating yet."""
        await _refresh_custom_characters()
        state = await self.state_store.get(conversation_id)
        session = state.payload
        if not session or "evaluation" not in session:
            await self.notifier.send_text(
                conversation_id,
                "没有待确认的方案。请先发「解说 <话题>」或「任务 <主题>」生成解说稿。",
            )
            return None

        choice_idx = int(choice)
        evaluation = session["evaluation"]
        plans = evaluation.get("plans", [])
        if not plans:
            await self.notifier.send_text(conversation_id, "评估数据异常，没有可用方案。请重新发创作指令。")
            return None

        if choice_idx < 1 or choice_idx > len(plans):
            await self.notifier.send_text(
                conversation_id,
                f"方案序号 {choice_idx} 不存在，共 {len(plans)} 条。发「确认 1」到「确认 {len(plans)}」",
            )
            return None

        plan = plans[choice_idx - 1]
        style_name = state.style_name
        current_skill = state.skill_id
        character_key = state.character_key
        source_name = session.get("source", "manual")
        style = get_template(style_name)
        scripts_text = session.get("scripts", "")
        operator = plan.get("angle", plan.get("operator", "解说"))
        current_theme = session.get("current_theme", operator)

        gs_id = await self.persistence.create_generation_session(
            self._session_chat_id or conversation_id,
            skill_id=current_skill or None,
            theme=str(current_theme or ""),
        )
        if gs_id:
            await self.state_store.save(conversation_id, generation_session_id=gs_id)
            log.info("[端到端] 创建 generation_session sid=%s", gs_id)

        # 步骤 0：角色 IP 解析
        character = None
        character_ref_path = None
        if character_key:
            character = char_mgr.get_character(character_key)
        if not character and bool(getattr(settings_mod.get_settings(), "auto_cast", False)):
            from services.generation import casting

            narration = " ".join(
                str(c.get("narration_segment") or "") for c in plan.get("clips") or [] if isinstance(c, dict)
            ).strip()
            decided, character = await casting.cast_for_video(
                str(current_theme or ""), narration or scripts_text, chains.get_voice_for_style(style_name)
            )
            if decided and not character:
                await self.notifier.send_text(conversation_id, "选角：这条选题用物件和场景来讲，不放固定出镜人物")
            elif character:
                await self.notifier.send_text(
                    conversation_id, f"选角：为这条视频新设计了角色「{character.display_name}」——{character.description}"
                )
        elif not character:
            character = char_mgr.resolve_operator_to_character(operator, style_name)
        if character:
            ref = character.best_ref_path()
            if ref:
                character_ref_path = str(ref)
            log.info("[端到端] 角色IP: %s (参考图=%s)", character.display_name, bool(character_ref_path))

        if gs_id and character:
            await self.persistence.lock_character(gs_id, character.key)

        char_info = f"，角色：{character.display_name}" if character else ""
        await self.notifier.send_text(
            conversation_id,
            f"确认方案{choice_idx}（{operator}{char_info}，{plan.get('total_duration_sec', '?')}秒），开始生成...",
        )
        await self.notifier.emit_progress(conversation_id, "confirm", 15, f"确认方案 {choice_idx}")

        # 步骤 P5-a：Hook 增强
        narration_text = ""
        for clip in plan.get("clips", []):
            seg = clip.get("narration_segment", "")
            if seg:
                narration_text += seg + " "
        narration_text = narration_text.strip() or scripts_text[:400]

        try:
            from layers.L2_creative.hook_engine import format_hook_variants, generate_hook_variants

            hook_result = await generate_hook_variants(narration_text, style_name, n=3)
            hook_msg = format_hook_variants(hook_result)
            await self.notifier.send_text(conversation_id, hook_msg)
        except Exception as exc:
            log.warning("[端到端] Hook生成失败，跳过: %s", exc)

        # 步骤 P5-b：注意力曲线标注
        rhythm_plan = None
        rhythm_density = 0.0
        try:
            from layers.L2_creative.rhythm_engine import annotate_rhythm

            total_sec = float(plan.get("total_duration_sec", 25))
            rhythm_plan = await annotate_rhythm(narration_text, total_sec, style_name)
            rhythm_density = rhythm_plan.density_score
            log.info("[端到端] 节奏标注完成，密度=%.1f/10s", rhythm_density)
        except Exception as exc:
            log.warning("[端到端] 节奏标注失败，跳过: %s", exc)

        # 步骤 1：生成视觉提示词（传入完整多段方案，逐段匹配，缺失仅补单段）
        clips_spec = plan.get("clips", [])
        fallback_scene = clips_spec[0].get("scene_summary", operator) if clips_spec else operator
        prepare_qr = QualityReport()

        vi: dict[str, Any] = {}
        try:
            import inspect

            log.info("[端到端] 步骤1: lobster_visual (角色=%s 段数=%d)", character.display_name if character else "无", len(clips_spec))
            selected_script = chains.format_plan_for_visual(plan, choice_idx=choice_idx)
            vis_sig = inspect.signature(chains.lobster_visual)
            if "plan_clips" in vis_sig.parameters:
                visual_raw = await chains.lobster_visual(
                    selected_script, style, character=character, plan_clips=clips_spec
                )
            else:
                visual_raw = await chains.lobster_visual(selected_script, style, character=character)
            vi = parse_json_object(visual_raw)
            log.info("[端到端] lobster_visual 解析结果 keys=%s, shots=%d", list(vi.keys()), len(vi.get("shots") or []))
            if not vi.get("shots") and not vi.get("image_prompt"):
                items = parse_json_array(visual_raw)
                if items:
                    vi = items[0]
        except Exception as exc:
            log.warning("[端到端] lobster_visual 失败，按各段场景补默认模板: %s", exc)
            prepare_qr.warn(
                "VISUAL_PROMPT_FALLBACK",
                "视觉提示词生成失败，已按各段场景描述补默认模板",
                {"error": str(exc)[:200]},
            )

        shot_map = shot_map_from_visual(vi)
        template_shot_map = shot_template_map(style.name)
        image_prompt = vi.get("image_prompt", "") or (
            f"{fallback_scene}, {style.image_prompt_suffix}" if style.image_prompt_suffix else fallback_scene
        )
        kling_prompt = vi.get("kling_prompt", "") or fallback_scene

        if clips_spec and len(shot_map) != len(clips_spec) and vi:
            prepare_qr.warn(
                "VISUAL_PROMPT_COUNT_MISMATCH",
                f"视觉链返回 {len(shot_map)} 段，与方案 {len(clips_spec)} 段不一致，仅对缺失段补默认模板",
                {"expected": len(clips_spec), "actual": len(shot_map)},
            )

        captions = vi.get("captions", [])
        if not captions:
            captions = [fallback_scene]
            log.info("[端到端] captions fallback: %s", captions)
        vi_tags = vi.get("tags", [])
        plan_duration_sec = float(plan.get("total_duration_sec", 0) or 0)
        timed_captions = rebuild_timed_captions_from_narration(
            clips_spec,
            narration_text,
            plan_duration_sec,
        )

        # 步骤 2：组装 clips（缺失提示词仅按本段 scene_summary 补模板，不整体回退）
        enriched_clips = []
        for idx_c, clip in enumerate(clips_spec, start=1):
            clip_no = int(clip.get("clip_no") or idx_c)
            shot = shot_map.get(clip_no, {})
            clip_scene = str(clip.get("scene_summary") or "").strip() or f"{operator} 第{clip_no}段"
            raw_img = str(shot.get("image_prompt") or clip.get("image_prompt") or "").strip()
            raw_kling = str(shot.get("kling_prompt") or clip.get("kling_prompt") or "").strip()
            if not raw_img:
                raw_img = f"{clip_scene}, {style.image_prompt_suffix}" if style.image_prompt_suffix else clip_scene
                if vi:
                    prepare_qr.warn(
                        "VISUAL_PROMPT_PARTIAL_FALLBACK",
                        f"第 {clip_no} 段缺少 image_prompt，已按本段场景补默认模板",
                        {"clip_no": clip_no, "field": "image_prompt"},
                    )
            if not raw_kling:
                raw_kling = clip_scene
                if vi:
                    prepare_qr.warn(
                        "VISUAL_PROMPT_PARTIAL_FALLBACK",
                        f"第 {clip_no} 段缺少 kling_prompt，已按本段场景补默认模板",
                        {"clip_no": clip_no, "field": "kling_prompt"},
                    )
            template_shot = template_shot_map.get(clip_no, {})
            clip_camera_control = normalize_camera_control(
                shot.get("camera_control")
                or clip.get("camera_control")
                or template_shot.get("camera_control")
            )
            enriched_clips.append(
                {
                    "clip_no": clip_no,
                    "duration_sec": clip.get("duration_sec", 5),
                    "narration_segment": clip.get("narration_segment", ""),
                    "scene_summary": clip_scene,
                    "scene_id": str(clip.get("scene_id") or "").strip(),
                    "location": str(clip.get("location") or "").strip(),
                    "image_prompt": safe_visual_prompt(raw_img, fallback=clip_scene),
                    "kling_prompt": safe_visual_prompt(raw_kling, fallback=clip_scene),
                    "camera_control": clip_camera_control,
                    "quality": plan.get("quality", "standard"),
                    "status": "pending",
                    "regen_count": 0,
                    "locked_at": None,
                    "dirty_reason": None,
                    "last_hints": [],
                }
            )

        if not enriched_clips:
            enriched_clips = [
                {
                    "clip_no": 1,
                    "duration_sec": 5,
                    "narration_segment": narration_text,
                    "scene_summary": fallback_scene,
                    "image_prompt": safe_visual_prompt(image_prompt, fallback=fallback_scene),
                    "kling_prompt": safe_visual_prompt(kling_prompt, fallback=fallback_scene),
                    "camera_control": None,
                    "quality": "standard",
                    "status": "pending",
                    "regen_count": 0,
                    "locked_at": None,
                    "dirty_reason": None,
                    "last_hints": [],
                }
            ]

        cfg = settings_mod.get_settings()
        video_provider = self._resolve_video_provider(session)
        provider_caps = video_registry.get_capabilities(video_provider)
        if not cfg.use_legacy_av_pipeline:
            try:
                measured = None
                overlap = 0.0
                flexible = sorted(set(provider_caps.durations or ())) not in ([], [5, 10])
                from layers.L4_audio import narration_timing

                if flexible and getattr(cfg, "measure_narration_before_planning", False):
                    # size each clip to its real spoken length instead of a character count
                    # the same voice the final voiceover uses (see voice_key below); a per-video
                    # cast character has no preset of its own and carries its narrator voice
                    planning_voice = character.key if character else chains.get_voice_for_style(style_name)
                    if character and character.key.startswith("cast_") and character.voice.tts_id:
                        planning_voice = character.voice.tts_id
                    measured = await narration_timing.measure_clip_narrations(
                        [str(c.get("narration_segment") or "") for c in enriched_clips], planning_voice
                    )
                    overlap = float(
                        getattr(style, "transition_duration_sec", None)
                        if getattr(style, "transition_duration_sec", None) is not None
                        else cfg.default_transition_duration_sec
                    )
                clip_plans = visual_planner_mod.plan_clip_durations(
                    enriched_clips,
                    allowed_durations=provider_caps.durations,
                    measured_audio_sec=measured,
                    overlap_sec=overlap,
                    # no measurement: estimate at the rate the voices were measured at, not 7.5/s
                    **({} if measured or not flexible else
                       {"chars_per_sec": narration_timing.MEASURED_CHARS_PER_SEC}),
                )
                for idx, plan_item in enumerate(clip_plans):
                    if idx < len(enriched_clips):
                        enriched_clips[idx]["duration_sec"] = plan_item.target_video_sec
                    if idx < len(clips_spec):
                        clips_spec[idx]["duration_sec"] = plan_item.target_video_sec
                await self.notifier.send_text(conversation_id, format_duration_plan(clip_plans))
                log.info(
                    "[端到端] P3 时长规划: %d clips, fallback=%d",
                    len(clip_plans),
                    sum(1 for p in clip_plans if p.is_fallback),
                )
            except Exception as exc:
                log.warning("[端到端] P3 时长规划失败，走旧路径: %s", exc)
        else:
            log.info("[端到端] use_legacy_av_pipeline=True，跳过 P3 时长规划")
        for clip in enriched_clips:
            allowed = video_registry.clamp_duration(video_provider, clip.get("duration_sec", 5))
            if int(clip.get("duration_sec") or 0) != allowed:
                clip["duration_sec"] = allowed

        anchors = StoryAnchors()
        try:
            first_clip = enriched_clips[0] if enriched_clips else {}
            anchors = await anchors_mod.extract_anchors_from_first_clip(
                clip_prompt=str(first_clip.get("image_prompt", "")),
                clip_narration=str(first_clip.get("narration_segment", "")),
                skill_name=str(current_skill or style_name or ""),
                storyboard_id=plan.get("plan_id"),
            )
            if anchors.characters or anchors.scenes:
                for idx, clip in enumerate(enriched_clips):
                    if idx == 0:
                        continue
                    clip["image_prompt"] = anchors_mod.inject_anchors_into_prompt(clip.get("image_prompt", ""), anchors)
                    clip["kling_prompt"] = anchors_mod.inject_anchors_into_prompt(clip.get("kling_prompt", ""), anchors)
                log.info(
                    "[anchors] injected anchors into %d clips (skip clip 1 as source; characters=%d scenes=%d)",
                    max(0, len(enriched_clips) - 1),
                    len(anchors.characters),
                    len(anchors.scenes),
                )
            else:
                log.info("[anchors] empty anchors; skip prompt injection")
        except Exception as exc:
            anchors = StoryAnchors()
            log.warning("[anchors] extraction/injection failed, continue without blocking: %s", exc)

        # 持久化 Storyboard 与初始 Clips（失败只记日志，不阻断生成）
        storyboard_id, clip_id_map = await self.persistence.create_storyboard(
            conversation_id=conversation_id,
            title=operator,
            theme=str(current_theme or operator),
            style_name=style_name,
            clips=enriched_clips,
            plan_id=plan.get("plan_id"),
            generation_session_id=gs_id,
            anchors=anchors,
            metadata={
                "choice_idx": choice_idx,
                "source": source_name,
                "skill_id": current_skill,
                "operator": operator,
            },
        )
        for clip in enriched_clips:
            if clip["clip_no"] in clip_id_map:
                clip["clip_id"] = clip_id_map[clip["clip_no"]]
        if storyboard_id:
            await self.state_store.save(conversation_id, storyboard_id=storyboard_id)
        elif plan.get("plan_id") and (anchors.characters or anchors.scenes):
            await self.persistence.update_storyboard_anchors(plan.get("plan_id"), anchors)

        if gs_id:
            await self.persistence.lock_storyboard(
                gs_id,
                storyboard_id=storyboard_id or plan.get("plan_id") or f"plan_{uuid.uuid4().hex[:8]}",
                plan_id=plan.get("plan_id"),
            )
            await self.persistence.update_generation_session(gs_id, status="in_progress")

        # unique per run: several projects can generate at once (see services/generation/gate.py)
        ts = int(time.time())
        output_dir = str(cfg.output_dir / f"job_{ts}_{uuid.uuid4().hex[:8]}")
        os.makedirs(output_dir, exist_ok=True)

        total_clips = len(enriched_clips)
        voice_key = character.key if character else chains.get_voice_for_style(style_name)
        if character and character.key.startswith("cast_") and character.voice.tts_id:
            voice_key = character.voice.tts_id  # a per-video character has no voice preset of its own
        ref_image_paths = await self._character_ref_images(character, video_provider)
        products = session.get("subjects") or []
        for clip in enriched_clips:
            clip["subject_refs"] = subjects.default_refs(products, str(clip.get("scene_summary") or ""))
            if conversation_id.startswith("web:") and settings_mod.get_settings().take_budget_enabled:
                clip["single_video"] = True
        review_state = {
            "subjects": products,
            "choice_idx": choice_idx,
            "generation_session_id": gs_id,
            "storyboard_id": storyboard_id,
            "operator": operator,
            "style_name": style_name,
            "current_skill": current_skill,
            "source_name": source_name,
            "current_theme": current_theme,
            "scripts_text": scripts_text,
            "plan": plan,
            "narration_text": narration_text,
            "fallback_scene": fallback_scene,
            "captions": captions,
            "timed_captions": timed_captions,
            "plan_duration_sec": plan_duration_sec,
            "image_prompt": image_prompt,
            "vi_tags": vi_tags,
            "output_dir": output_dir,
            "enriched_clips": enriched_clips,
            "clip_paths": [],
            "total_clips": total_clips,
            "rhythm_plan": rhythm_plan,
            "rhythm_density": rhythm_density,
            "anchors": anchors.model_dump(mode="json"),
            "voice_key": voice_key,
            "character_ref_path": character_ref_path,
            "ref_image_paths": ref_image_paths,
            "character_key": character.key if character else None,
            "character_name": character.display_name if character else "",
            "character_description": (character.description or "").strip() if character else "",
            "video_provider": video_provider,
            "cost_estimate": gen_cost.estimate_plan_cost(enriched_clips, video_provider).to_dict(),
            "prev_tail_frame": None,
            "quality_report": prepare_qr.to_dict(),
        }
        await self.state_store.pop_keys(conversation_id, "completed_review")
        await self.state_store.save(conversation_id, prepared_storyboard=review_state)
        await self.notifier.emit_progress(
            conversation_id,
            "storyboard_ready",
            20,
            "分镜已就绪",
            {"storyboard_id": storyboard_id, "total_clips": total_clips},
        )
        return review_state

    async def update_shot(
        self,
        conversation_id: str,
        index: int,
        *,
        narration: str | None = None,
        visual_prompt: str | None = None,
        duration_sec: int | None = None,
        shot_params: dict[str, Any] | None = None,
        subject_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        """Edit an ungenerated shot (0-based index) and sync changes to ConversationState and Clip table.

        ``shot_params`` (size / angle / move, see shot_params.py) replaces the shot's camera
        settings; ``{}`` clears them, ``None`` leaves them as they are.
        """
        state = await self.state_store.get(conversation_id)
        review_key = "pending_visual_clip_review"
        review = state.payload.get("pending_visual_clip_review")
        if not review:
            review_key = "prepared_storyboard"
            review = state.payload.get("prepared_storyboard")
        if not review:
            raise ValueError("当前没有可编辑的分镜，请先选择方案")

        enriched_clips = review.get("enriched_clips") or []
        if index < 0 or index >= len(enriched_clips):
            raise ValueError(f"镜头索引 {index} 超出范围（共 {len(enriched_clips)} 镜）")

        clip = enriched_clips[index]
        current_index = review.get("current_index")
        if clip.get("status") != "pending" or (
            review_key == "pending_visual_clip_review"
            and current_index is not None
            and index <= int(current_index)
        ):
            raise ValueError(f"第 {index + 1} 镜已开始生成或已锁定，无法直接修改分镜")

        target_duration = int(duration_sec) if duration_sec is not None else int(clip.get("duration_sec", 5))
        video_provider = review.get("video_provider") or video_registry.default_provider_name()
        allowed_durations = video_registry.get_capabilities(video_provider).durations
        if duration_sec is not None and target_duration not in allowed_durations:
            lo, hi = min(allowed_durations), max(allowed_durations)
            if tuple(sorted(allowed_durations)) == (5, 10):
                raise ValueError("镜头时长仅支持 5 秒或 10 秒")
            raise ValueError(f"当前视频模型的镜头时长范围是 {lo}–{hi} 秒")

        target_narration = (
            narration.strip()
            if narration is not None
            else str(clip.get("narration_segment") or "").strip()
        )
        char_limit = get_shot_narration_char_limit(
            float(target_duration), settings_mod.get_settings().narration_chars_per_sec
        )
        if len(target_narration) > char_limit:
            raise ValueError(
                f"旁白字数（{len(target_narration)} 字）超过 {target_duration}s 片段上限 {char_limit} 字，请精简后再保存"
            )

        cleaned_params = shot_params_mod.validate(shot_params) if shot_params is not None else None

        refs = subjects.resolve_refs(review.get("subjects") or [], subject_refs, visual_prompt,
                                     clip.get("subject_refs"))
        if refs is not None and refs != clip.get("subject_refs", []):
            clip.pop("frame_pick", None)
            clip["subject_refs"] = refs
        clip["duration_sec"] = target_duration
        clip["narration_segment"] = target_narration
        if cleaned_params is not None:
            if cleaned_params:
                clip["shot_params"] = cleaned_params
            else:
                clip.pop("shot_params", None)

        if visual_prompt is not None:
            cleaned_visual = visual_prompt.strip()
            clip["scene_summary"] = cleaned_visual
            sanitized = safe_visual_prompt(cleaned_visual, fallback=cleaned_visual)
            clip["image_prompt"] = sanitized
            clip["kling_prompt"] = sanitized

        plan = review.get("plan")
        if isinstance(plan, dict) and isinstance(plan.get("clips"), list) and index < len(plan["clips"]):
            plan_clip = plan["clips"][index]
            plan_clip["duration_sec"] = target_duration
            plan_clip["narration_segment"] = target_narration
            if visual_prompt is not None:
                plan_clip["scene_summary"] = visual_prompt.strip()

        full_narration = " ".join(
            (c.get("narration_segment") or "").strip()
            for c in enriched_clips
            if (c.get("narration_segment") or "").strip()
        ).strip()
        total_duration = float(sum(int(c.get("duration_sec") or 5) for c in enriched_clips))
        review["narration_text"] = full_narration or review.get("narration_text", "")
        review["plan_duration_sec"] = total_duration
        review["timed_captions"] = rebuild_timed_captions_from_narration(
            enriched_clips,
            review["narration_text"],
            total_duration,
        )
        review["cost_estimate"] = gen_cost.estimate_plan_cost(enriched_clips, video_provider).to_dict()

        await self.state_store.save(conversation_id, **{review_key: review})
        await self.persistence.update_clip_state(
            review.get("storyboard_id"),
            clip_no=int(clip["clip_no"]),
            clip_id=clip.get("clip_id"),
            narration_segment=target_narration,
            duration_sec=target_duration,
            prompt=clip.get("image_prompt"),
            kling_prompt=clip.get("kling_prompt"),
        )
        return dict(clip)

    async def start_generation(
        self,
        conversation_id: str,
        review: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Start clip-by-clip video generation from clip 1 for a prepared storyboard."""
        if review is None:
            state = await self.state_store.get(conversation_id)
            review = state.payload.get("prepared_storyboard")
        if not review:
            raise ValueError("没有待生成的分镜，请先选择方案")

        total_clips = int(review.get("total_clips", len(review.get("enriched_clips") or [])))
        estimate = self.start_estimate(conversation_id, review)
        review["cost_estimate"] = estimate.to_dict()
        try:
            gen_cost.check_budget(estimate.total)
        except gen_cost.BudgetExceeded as exc:
            await self.notifier.send_text(
                conversation_id,
                f"⛔ {exc}，已停止生成。请减少镜头、缩短时长、换更便宜的模型，或调高 PROJECT_BUDGET_CNY。",
            )
            raise
        await self.notifier.send_text(
            conversation_id, f"开始生成视频（{total_clips} 段，预计 3-10 分钟）..."
        )
        await self.notifier.emit_progress(
            conversation_id, "generating", 22, f"开始生成第 1/{total_clips} 段"
        )
        await self.state_store.pop_keys(conversation_id, "prepared_storyboard")
        await self.generate_next_clip(conversation_id, review, start_index=0)
        return review

    async def confirm_plan(
        self,
        conversation_id: str,
        choice: int = 1,
    ) -> dict[str, Any] | None:
        review_state = await self.prepare_storyboard(conversation_id, choice=choice)
        if review_state is None:
            return None
        return await self.start_generation(conversation_id, review=review_state)

    # ── Stage 3: Per-clip generation & review ────────────────────────────────

    @staticmethod
    def _request(conversation_id: str, index: int, review: dict, clip: dict) -> str:
        """What the shot asks for now. A video that is still running belongs to the shot as it was then."""
        return frame_review.digest([
            frame_review.fingerprint(conversation_id, index, review, clip),
            *(clip.get(k) for k in ("kling_prompt", "duration_sec", "quality", "frame_pick"))])

    @classmethod
    def open_video(cls, conversation_id: str, index: int, review: dict) -> dict | None:
        """The video a provider took for this very shot and has not returned: collect it, buy no other."""
        clip = review["enriched_clips"][index]
        jobs = clip.get("open_videos") or []
        request = cls._request(conversation_id, index, review, clip) if jobs else ""
        return next((job for job in jobs if job["request"] == request), None)

    @classmethod
    def start_estimate(cls, conversation_id: str, review: dict) -> gen_cost.CostEstimate:
        """Quote only outstanding work. A matching first video will be collected, never repurchased."""
        estimate = gen_cost.estimate_plan_cost(review.get("enriched_clips") or [], review.get("video_provider"))
        running = cls.open_video(conversation_id, 0, review) if estimate.clips else None
        if running:
            first = estimate.clips[0]
            first.video = 0.0
            if running.get("frame_paid"):
                first.first_frames = 0.0
            first.total = round(first.first_frames + first.tts, 2)
            estimate.total = round(sum(c.total for c in estimate.clips) + estimate.postprod, 2)
        return estimate

    @staticmethod
    def _book(review: dict, clip: dict, cost: float) -> str | None:
        """Returns the hold that pays for it, if one does."""
        review["spent_cny"] = round(float(review.get("spent_cny") or 0) + cost, 4)
        hold = review.get("project_hold")
        if hold and not clip.get("versions"):  # like take_budget.close_project: the hold owns first takes only
            hold["failed_cny"] = round(hold.get("failed_cny", 0) + cost, 4)
            return hold["id"]

    @classmethod
    async def _settle_open(cls, review: dict, clip: dict, running: dict, cost: float) -> None:
        """It is over. What it really cost is booked in place of the price it was held at."""
        back = await take_budget.give_back(review, running, cost)
        # What went back to an earlier run is no credit for this one.
        cls._book(review, clip, back - running["cost_cny"])
        review["spent_cny"] = round(review["spent_cny"] - back, 4)
        clip["open_videos"].remove(running)

    @staticmethod
    async def _record_frames(conversation_id: str, result) -> None:
        charges = getattr(result, "frame_charges_cny", None)
        if not charges:
            return
        provider, _, model = frame_review.image_model().partition("/")
        unit = settings_mod.get_settings().image_cost_cny
        for amount in charges:
            await cost_ledger.record(conversation_id, kind="frame", provider=provider, model=model,
                                     quoted_cny=unit, actual_cny=amount)

    def _book_bought(self, conversation_id: str, review: dict, index: int, exc: Exception) -> None:
        """What was bought for the shot before ``exc``. It may be charged all the same, so it counts as spent.

        A job that is still running keeps its provider, its id and its price until the next attempt collects it.
        """
        clip, job = review["enriched_clips"][index], getattr(exc, "job", None)
        if job:
            price = video_registry.attempts_cost([job])
            hold = self._book(review, clip, price)
            clip.setdefault("open_videos", []).append({
                "frame_paid": bool(getattr(exc, "generated_frame_count", 0)),
                "provider": job.provider, "task_id": exc.task_id, "cost_cny": price, "hold": hold,
                "request": self._request(conversation_id, index, review, clip),
                "first_frame": exc.first_frame, "chained_from": clip.get("chained_from")})
        self._book(review, clip, video_registry.attempts_cost(getattr(exc, "video_attempts", []))
                   + gen_cost.generated_frame_cost(exc))

    async def _note_fallback(
        self, conversation_id: str, review: dict, index: int, cut_off: ProviderPendingError,
    ) -> None:
        """Another model is about to be paid for the shot. Should the process stop before it answers, the next
        run finds both jobs on the books and collects the second. If it goes on, this run's own books replace that.
        """
        if not (await self.state_store.get(conversation_id)).payload.get("pending_visual_clip_review"):
            return  # the first shot, which no run can pick up again
        review = copy.deepcopy(review)
        if cut_off.job.provider not in RESUMABLE_PROVIDERS:  # nobody could ask for it again
            cut_off.video_attempts, cut_off.job = [*cut_off.video_attempts, cut_off.job], None
        self._book_bought(conversation_id, review, index, cut_off)
        await self._save_books(conversation_id, review, index)

    async def _book_failed_jobs(
        self, conversation_id: str, review: dict, index: int, exc: Exception, running: dict | None = None,
    ) -> None:
        """The shot failed after videos were bought. ``running``: the one it was collecting, on the books already."""
        clip = review["enriched_clips"][index]
        attempts, job = getattr(exc, "video_attempts", []), getattr(exc, "job", None)
        if running:
            if job or isinstance(exc, ProviderPendingError) or (running["task_id"] and not attempts):
                # Starting a film pops its prepared storyboard, even on a second poll failure.
                await self._save_books(conversation_id, review, index)
                return
            # It failed, and one that failed for free has no attempts (Fliq).
            await self._settle_open(review, clip, running, video_registry.attempts_cost(attempts))
        self._book_bought(conversation_id, review, index, exc)
        await self._record_frames(conversation_id, exc)
        if attempts:
            await cost_ledger.record_video(conversation_id, exc, attempts[-1].provider, int(clip["duration_sec"]))
        await self._save_books(conversation_id, review, index)

    async def _save_books(self, conversation_id: str, review: dict, index: int) -> None:
        clip = review["enriched_clips"][index]
        payload = (await self.state_store.get(conversation_id)).payload
        key = next((k for k in ("pending_visual_clip_review", "completed_review") if payload.get(k)), "")
        if key:
            # Only the money: everything else in the stored review is still from before this attempt.
            stored = payload[key]
            stored.update({k: review[k] for k in ("spent_cny", "project_hold") if k in review})
            stored["enriched_clips"][index]["open_videos"] = clip.get("open_videos", [])
        else:
            # The first shot: put the storyboard back, so that starting again is checked against what is left.
            key, stored = "prepared_storyboard", review
            clip["status"] = ClipStatus.PENDING.value
        await self.state_store.save(conversation_id, **{key: stored})

    async def generate_next_clip(
        self,
        conversation_id: str,
        review: dict[str, Any],
        *,
        start_index: int = 0,
        batch_refresh: bool = False,
        take_run=None,
    ) -> None:
        await _refresh_custom_characters()
        style_name = review.get("style_name", DEFAULT_STYLE)
        style = get_template(style_name)
        output_dir = review["output_dir"]
        enriched_clips = review["enriched_clips"]
        clip_paths = review.get("clip_paths", [])
        prev_tail_frame = review.get("prev_tail_frame")
        total_clips = int(review.get("total_clips", len(enriched_clips)))

        ff_strategy = str(getattr(settings_mod.get_settings(), "first_frame_strategy", "auto") or "auto")
        for idx in range(start_index, total_clips):
            clip = enriched_clips[idx]
            prev_clip = enriched_clips[idx - 1] if idx > 0 else None
            ff_source, chosen_first_frame = i2v_mod.decide_first_frame_source(
                ff_strategy,
                clip_index=idx,
                current_clip=clip,
                prev_clip=prev_clip,
                prev_tail_frame=prev_tail_frame,
            )
            products = subjects.selected(review, clip)
            used_versions = subjects.versions(products)
            used_character = roles.version(review)
            requested_frame = clip.get("frame_pick")
            decision_time = selections.now()
            frame_evidence = {}
            if clip.get("frame_pick") and conversation_id.startswith("web:"):
                project_id = conversation_id.removeprefix("web:")
                frame_review.validate_pick(project_id, idx, review, clip, clip["frame_pick"])
                frame_evidence = frame_review.pick_evidence(project_id, idx, review, clip)
            picked_frame = self.picked_frame_path(clip)
            if picked_frame:
                # the reviewer picked this shot's opening image beforehand: use it as is
                ff_source, chosen_first_frame = "picked", picked_frame
            if take_run:
                expected = take_run.plan["source"]
                if expected == "picked" and not picked_frame:
                    raise ValueError("手选首帧不可用")
                if expected == "fresh":
                    ff_source, chosen_first_frame = "fresh", None
            if (batch_refresh and clip.get("first_frame_source") == "chain") or (
                    take_run and take_run.plan["source"] == "chain"):
                # Never silently purchase a new frame when the quote assumes a tail.
                if not prev_tail_frame or not os.path.isfile(prev_tail_frame):
                    raise ValueError("上一镜的结尾画面不可用")
                ff_source, chosen_first_frame = "chain", prev_tail_frame
            clip["first_frame_source"] = ff_source
            # which take of the previous clip this one continues from: when that clip is later
            # switched to another take, this clip no longer lines up (see chain_stale)
            clip["chained_from"] = (
                int(prev_clip.get("current_version") or len(prev_clip.get("versions") or []) or 0)
                if (ff_source == "chain" and prev_clip is not None)
                else None
            )
            clip["status"] = ClipStatus.IN_PROGRESS.value
            out_path = os.path.join(output_dir, f"clip_{clip['clip_no']:02d}.mp4")
            if take_run:
                out_path = os.path.join(output_dir, f"take_{take_run.batch.id}_{take_run.slot}.mp4")
            # Round 2：项目选了非默认模型 / 有多参考图时才传新参数（默认路径的调用参数保持不变）
            video_provider = review.get("video_provider") or video_registry.default_provider_name()
            extra_clip_kwargs: dict[str, Any] = {}
            if video_provider != video_registry.default_provider_name():
                extra_clip_kwargs["provider"] = video_provider
            refs = subjects.video_refs(
                products, review.get("ref_image_paths") or [],
                video_registry.get_capabilities(video_provider).max_ref_images if products else 0,
            )
            if refs:
                extra_clip_kwargs["ref_image_paths"] = refs
            single_video = bool(clip.get("single_video") and not batch_refresh and not take_run)
            running = None if take_run else self.open_video(conversation_id, idx, review)
            spent_so_far = float(review.get("spent_cny") or 0.0)
            if running:
                spent_so_far -= running["cost_cny"]  # on the books since it was submitted
                single_video = True
                extra_clip_kwargs["provider"] = running["provider"]
                chosen_first_frame, clip["chained_from"] = running["first_frame"], running["chained_from"]
            elif not take_run and len(video_registry.fallback_chain(video_provider)) > 1:
                extra_clip_kwargs["on_fallback"] = partial(self._note_fallback, conversation_id, review, idx)
            if single_video:
                extra_clip_kwargs["single_video"] = True
            clip_estimate = gen_cost.estimate_clip_cost(
                video_provider,
                clip["duration_sec"],
                narration_chars=len(str(clip.get("narration_segment") or "")),
                fresh_first_frame=ff_source == "fresh", single_video=single_video, quality=clip["quality"],
            ).total
            first_take = not (take_run or clip.get("versions"))
            short = take_budget.hold_short(review, clip_estimate) if first_take and not running else 0.0
            if short:
                raise gen_cost.BudgetExceeded(
                    take_budget.HOLD_SHORT.format(idx + 1, short), estimate=clip_estimate,
                    budget=review["project_hold"]["limit"], spent=take_budget.first_takes(review))
            try:
                if not (take_run or running):
                    gen_cost.check_budget(clip_estimate, spent=spent_so_far)
            except gen_cost.BudgetExceeded as exc:
                clip["status"] = ClipStatus.PENDING.value
                if batch_refresh:
                    raise
                review.update(current_index=max(0, idx - 1), clip_paths=clip_paths)
                await self.state_store.save(conversation_id, pending_visual_clip_review=review)
                await self.notifier.send_text(
                    conversation_id,
                    f"⛔ 已花费 ¥{spent_so_far:.2f}，生成第 {idx + 1} 段（约 ¥{clip_estimate:.2f}）会超过项目预算 "
                    f"¥{exc.budget:.2f}，已暂停。调高 PROJECT_BUDGET_CNY 后回复「1.继续」接着生成。",
                )
                return
            budget = settings_mod.get_settings().project_budget_cny
            caps = [budget - spent_so_far] if budget > 0 else []
            if first_take and review.get("project_hold"):
                caps.append(take_budget.hold_left(review))
            if caps:
                extra_clip_kwargs["retry_budget_cny"] = max(0, min(caps) - clip_estimate)
            started_at = time.monotonic()
            image_prompt = subjects.prompt(shot_params_mod.image_prompt(clip), products)
            kling_prompt = subjects.prompt(shot_params_mod.video_prompt(clip), products)
            if products and not review.get("character_ref_path"):
                extra_clip_kwargs["product_ref_only"] = True
            generate = partial(take_run.generate, i2v_mod.generate_clip) if take_run else i2v_mod.generate_clip
            try:
                if running:
                    # A crash can leave only the pre-submit checkpoint. Never let a missing
                    # task ID turn collection into a fresh order, even for a completed receipt.
                    name, task_id = running["provider"], running["task_id"]
                    if not task_id and name in RESUMABLE_PROVIDERS:
                        task_id = read_task(Path(f"{out_path}.{name}.json"), name)["task_id"]
                    extra_clip_kwargs["existing_task"] = task_id or None
                video_result = await generate(
                    image_prompt=image_prompt,
                    kling_prompt=kling_prompt,
                    output_path=out_path,
                    style=style,
                    duration_sec=clip["duration_sec"],
                    quality=clip["quality"],
                    character_ref_path=subjects.frame_ref(
                        products, review, settings_mod.get_settings().product_ref_in_first_frame
                    ),
                    first_frame_path=chosen_first_frame,
                    camera_control=shot_params_mod.camera_control(clip),
                    storyboard_id=review.get("storyboard_id")
                    or (review.get("plan") or {}).get("plan_id")
                    or review.get("generation_session_id"),
                    clip_no=clip.get("clip_no"),
                    **extra_clip_kwargs,
                )
            except Exception as exc:
                if not take_run and (running or getattr(exc, "video_attempts", None) or getattr(exc, "job", None)
                                     or getattr(exc, "frame_charges_cny", None)):
                    await self._book_failed_jobs(conversation_id, review, idx, exc, running)
                raise
            # A retry may replace a chained or hand-picked frame with a generated one.
            # The provider calls every supplied image "chain", including hand-picked frames.
            if getattr(video_result, "first_frame_source", "") == "fresh" and ff_source != "fresh":
                ff_source, chosen_first_frame = "fresh", None
                clip["first_frame_source"] = ff_source
                clip["chained_from"] = None
                clip.pop("frame_pick", None)
            elapsed_ms = int((time.monotonic() - started_at) * 1000)
            qr = QualityReport.from_dict(review.get("quality_report"))
            for code, message in list(getattr(video_result, "provider_warnings", None) or []):
                qr.warn(code, f"第 {clip['clip_no']} 段：{message}", {"clip_no": clip["clip_no"]})
            used_provider = getattr(video_result, "provider", "") or video_provider
            if used_provider:
                clip_meta = dict(qr.metrics.get("clip_providers") or {})
                clip_meta[f"clip_{clip['clip_no']}"] = {
                    "provider": used_provider,
                    "model": getattr(video_result, "model", ""),
                    "duration_sec": getattr(video_result, "duration_sec", clip["duration_sec"]),
                    "ref_images": int(getattr(video_result, "ref_images_used", 0) or 0),
                    "native_audio": bool(getattr(video_result, "has_audio", False)),
                    "cost_cny": round(float(getattr(video_result, "cost_cny", 0) or 0), 2),
                }
                qr.metric("clip_providers", clip_meta)
            video_cands = list(getattr(video_result, "video_candidates", None) or [])
            if video_cands:
                vmeta = dict(qr.metrics.get("video_candidates") or {})
                vmeta[f"clip_{clip['clip_no']}"] = video_cands
                qr.metric("video_candidates", vmeta)
            candidates = list(getattr(video_result, "first_frame_candidates", None) or [])
            if candidates:
                cand_meta = dict(qr.metrics.get("first_frame_candidates") or {})
                cand_meta[f"clip_{clip['clip_no']}"] = candidates
                qr.metric("first_frame_candidates", cand_meta)
            if getattr(video_result, "clip_score", None) is not None:
                scores = dict(qr.metrics.get("clip_consistency_scores") or {})
                scores[f"clip_{clip['clip_no']}"] = round(float(video_result.clip_score), 3)
                qr.metric("clip_consistency_scores", scores)
            if getattr(video_result, "clip_warning", ""):
                await self.notifier.send_text(conversation_id, video_result.clip_warning)
                qr.warn(
                    "CONSISTENCY_LOW",
                    f"第 {clip['clip_no']} 段关键帧一致性分低于阈值（{getattr(video_result, 'clip_score', '?')}）",
                    {"clip_no": clip["clip_no"], "score": getattr(video_result, "clip_score", None)},
                )
            if getattr(video_result, "artifact_warning", ""):
                qr.warn(
                    "TEXT_ARTIFACT",
                    f"第 {clip['clip_no']} 段重试后仍检测到疑似文字/水印伪影",
                    {"clip_no": clip["clip_no"], "reason": video_result.artifact_warning[:200]},
                )
            review["quality_report"] = qr.to_dict()

            if out_path not in clip_paths:
                clip_paths.append(out_path)
            clip_narration = (clip.get("narration_segment") or "").strip()
            narration_chars = len(clip_narration)
            est_audio_sec = visual_planner_mod.estimate_narration_audio_sec(clip_narration)
            extra_attempts = int(getattr(video_result, "extra_attempts", 0) or 0)
            # Count frame retries separately. They do not imply another video or voice-over.
            attempts = getattr(video_result, "video_attempts", None)
            measured = sum(a.actual_cny for a in attempts or [] if a.actual_cny is not None)
            if attempts:
                cfg = settings_mod.get_settings()
                video_cost = measured + sum(
                    video_registry.estimate_cost(a.provider or used_provider, a.duration_sec or clip["duration_sec"], a.tier)
                    for a in attempts if a.actual_cny is None
                )
                budget_cost = (video_cost + gen_cost.generated_frame_cost(video_result)
                               + narration_chars * cfg.tts_cost_cny_per_char)
            else:
                quote = gen_cost.estimate_clip_cost(
                    used_provider, clip["duration_sec"], narration_chars=narration_chars,
                    fresh_first_frame=ff_source == "fresh", single_video=single_video, quality=clip["quality"],
                )
                video_cost, budget_cost = quote.video, quote.total * (1 + extra_attempts)
                if not extra_attempts and not getattr(video_result, "cost_is_estimate", True):
                    video_cost = measured = float(video_result.cost_cny or 0)
                    quoted = video_registry.estimate_cost(
                        used_provider, clip["duration_sec"], getattr(video_result, "tier", ""))
                    budget_cost = max(0, budget_cost - quoted) + measured
            if not take_run:  # Confirmed takes have their own per-step receipts.
                await self._record_frames(conversation_id, video_result)
                measured += sum(a for a in getattr(video_result, "frame_charges_cny", []) if a is not None)
            clip_cost = round(budget_cost, 4)
            if used_provider == gen_cost.LEGACY_PROVIDER and getattr(video_result, "cost_is_estimate", True):
                # Preserve the historical rate in legacy notifications.
                clip_cost = cost_mod.estimate_clip_cost(
                    model="kling-v2-5-turbo",
                    duration_sec=clip["duration_sec"],
                    quality=clip.get("quality", "standard"),
                    narration_char_count=narration_chars,
                ) * (1 + extra_attempts)
            if running:
                # With what a retry bought after it: the hold of this run has no room for that.
                await self._settle_open(review, clip, running, video_cost)
            review["spent_cny"] = round(spent_so_far + budget_cost, 4)
            await cost_ledger.record_video(conversation_id, video_result, used_provider, int(clip["duration_sec"]))
            first_frame = ff_source
            if ff_source == "picked":
                first_frame = f"picked:#{clip['frame_pick']}"
            elif ff_source == "chain":
                first_frame = f"chain:v{clip['chained_from']}"
            before_archive = len(clip.get("versions") or [])
            tier = getattr(video_result, "tier", "")
            sample = {"tier": tier} if tier else {}
            if tier == "draft" and getattr(video_result, "draft_expires_at", 0) and video_result.task_id:
                sample.update(draft_task_id=video_result.task_id, draft_expires_at=video_result.draft_expires_at)
            self._archive_clip_version(clip, out_path, output_dir, clip_cost, used_versions,
                                       character_version=used_character, inputs={
                "provider": used_provider,
                "model": getattr(video_result, "model", "") or "",
                "duration_sec": clip["duration_sec"],
                "quality": clip["quality"],
                "shot_params": dict(clip.get("shot_params") or {}),
                "prompt_hash": hashlib.sha256((image_prompt + kling_prompt).encode()).hexdigest()[:16],
                "first_frame": first_frame,
                **(frame_evidence if ff_source == "picked" else {}),
                "ref_count": int(getattr(video_result, "ref_images_used", len(refs)) or 0),
                **sample,
            })
            if len(clip.get("versions") or []) > before_archive:
                take = clip["versions"][-1]
                take.update(total_cny=round(budget_cost, 4),
                            measured_cny=round(measured, 4), candidate_id=uuid.uuid4().hex)
                if take_run:
                    take_run.annotate(take, out_path)
                    clip_cost = take["cost_cny"]
                await selections.observe(selections.frame_used, conversation_id, idx, review, requested_frame,
                                         take["inputs"].get("frame_candidate_id"), decision_time)
                if not clip.get("version_batch"):
                    await selections.observe(selections.default_event, conversation_id, idx, review, "video",
                                             take["n"], "default")
            if extra_attempts:
                clip["regen_count"] = int(clip.get("regen_count", 0)) + extra_attempts

            if take_run and take_run.plan["action"] == "reshoot":
                # The locked take and its database preview stay in use until explicit selection.
                return
            default_first_frame = (os.path.splitext(out_path)[0] + "_first_frame.png")
            first_frame_ref = chosen_first_frame or (default_first_frame if os.path.isfile(default_first_frame) else "")
            clip["status"] = ClipStatus.WAITING_REVIEW.value
            persisted_clip_id = await self.persistence.upsert_clip_generated(
                review.get("storyboard_id"),
                clip_no=int(clip["clip_no"]),
                clip_id=clip.get("clip_id"),
                video_url=(clip["versions"][-1]["path"] if take_run else getattr(video_result, "url", "") or out_path),
                first_frame_url=first_frame_ref,
                status=ClipStatus.WAITING_REVIEW.value,
                model=getattr(video_result, "model", "") or "kling-v2-5-turbo",
                cost_cny=clip_cost,
                duration_ms=elapsed_ms,
                duration_sec=int(clip["duration_sec"]),
                prompt=clip.get("image_prompt", ""),
                kling_prompt=clip.get("kling_prompt", ""),
                narration_segment=clip_narration,
                regen_count=int(clip.get("regen_count", 0)),
                dirty_reason=str(clip.get("dirty_reason") or ""),
            )
            if persisted_clip_id:
                clip["clip_id"] = persisted_clip_id

            if batch_refresh or take_run:
                # reshoot_clip persists completed_review. Publishing a pending review
                # here would briefly unlock review controls and prompt a manual pick.
                return
            review.update(
                current_index=idx,
                current_clip=clip,
                current_clip_path=out_path,
                clip_paths=clip_paths,
                prev_tail_frame=prev_tail_frame,
            )
            await self.state_store.save(conversation_id, pending_visual_clip_review=review)
            locked_count = sum(1 for c in enriched_clips if c.get("status") == "locked")
            pending_count = total_clips - locked_count
            if used_provider == gen_cost.LEGACY_PROVIDER:
                cumulative_cost = cost_mod.estimate_clips_total_cost(
                    enriched_clips[: idx + 1],
                    model="kling-v2-5-turbo",
                    quality=clip.get("quality", "standard"),
                )
            else:
                cumulative_cost = float(review["spent_cny"])
            caption = (
                f"片段 {idx + 1}/{total_clips} 已生成（🔒 锁定 {locked_count} / ⏳ 待审 {pending_count}）\n"
                f"━━━━━━━━━━━━━━\n"
                f"📝 旁白（{narration_chars} 字）：{clip_narration[:80]}{'...' if narration_chars > 80 else ''}\n"
                f"⏱️ 视频 {clip['duration_sec']}s / 估 TTS {est_audio_sec:.2f}s\n"
                f"💰 本段 ¥{clip_cost:.2f} / 累计 ¥{cumulative_cost:.2f}\n"
                f"━━━━━━━━━━━━━━\n"
                f"回复：1.继续\n"
                f"或：2.重新生成: 你的改动意见（如 '人物近 + 不要文字'）\n"
                f"或：3.取消"
            )
            await self.notifier.send_file(
                conversation_id,
                out_path,
                title=f"clip_{clip['clip_no']:02d}_preview.mp4",
                caption=caption,
            )
            progress = int(20 + 50 * (idx + 1) / max(1, total_clips))
            await self.notifier.emit_progress(
                conversation_id,
                "clip",
                progress,
                f"片段 {idx + 1}/{total_clips} 已生成",
                {"clip_index": idx + 1, "clip_no": clip["clip_no"], "clip_path": out_path},
            )
            return

    async def review_clip_from_text(self, conversation_id: str, text: str) -> bool:
        """Parse a text review reply and execute `review_clip`."""
        state = await self.state_store.get(conversation_id)
        if not state.payload or not state.payload.get("pending_visual_clip_review"):
            return False
        review_cmd: ReviewCommand = parse_review_command(text)
        if not review_cmd.is_actionable:
            return False
        return await self.review_clip(
            conversation_id,
            review_cmd.action,
            review_cmd.raw_note,
            hints=review_cmd.hints,
        )

    @staticmethod
    def _add_revision(clip: dict, note: str) -> None:
        # The canvas product and character buttons send these fixed action labels in the legacy note field.
        if note in ("换成商品的新图", "换成角色的新定妆照", "按新的场景和道具重拍", "从选定的首帧重拍"):
            return
        # A retake with a fixed opening image only changes the video prompt.
        keys = ("kling_prompt",) if clip.get("frame_pick") else ("image_prompt", "kling_prompt")
        for key in keys:
            clip[key] = f"{clip.get(key, '')}, user revision: {note}"

    @staticmethod
    def _visual_inputs(clip: dict) -> dict:
        # Keep the author's text separate from the two generated (and sometimes revised) prompts.
        return {key: clip.get(key) for key in ("scene_summary", "image_prompt", "kling_prompt", "frame_pick")}

    @classmethod
    def _restore_pick(cls, review: dict, clip: dict, take: dict) -> None:
        clip.pop("frame_pick", None)
        pick = take["visual"].get("frame_pick")
        if not pick or take.get("first_frame_source") != "picked":
            return
        latest = subjects.latest_versions(review.get("subjects") or [])
        used = take.get("subject_versions") or {}
        if any(pid not in used or used[pid] != latest.get(pid) for pid in clip.get("subject_refs") or []):
            return
        if take.get("character_version") and take["character_version"] != roles.version(review):
            return
        clip["frame_pick"] = pick
        if not cls.picked_frame_path(clip):
            clip.pop("frame_pick")

    @classmethod
    def _apply_visual_edit(cls, review: dict, clip: dict, text: str) -> None:
        # Prefer the selected take when several takes share a script but have different notes.
        takes = sorted(reversed(clip.get("versions") or []), key=lambda v: v["n"] != graph.current(clip))
        # Older clients displayed kling_prompt. Prefer an exact authored-text match.
        for key in ("scene_summary", "kling_prompt"):
            take = next((v for v in takes if (v.get("visual") or {}).get(key) == text), None)
            if not take:
                continue
            saved = take["visual"]
            for field in ("scene_summary", "image_prompt", "kling_prompt"):
                clip[field] = saved[field]
            cls._restore_pick(review, clip, take)
            return
        clip.pop("frame_pick", None)
        clip["scene_summary"] = text
        clip["image_prompt"] = clip["kling_prompt"] = safe_visual_prompt(text, fallback=text)

    @staticmethod
    def _archive_clip_version(
        clip: dict[str, Any], out_path: str, output_dir: str, cost: float,
        subject_versions: dict[str, str] | None = None,
        *, character_version: str = "", inputs: dict[str, Any] | None = None,
    ) -> None:
        """Round W2: keep every generated take as clip_XX_vN.mp4 so regenerating never loses the old one."""
        versions = list(clip.get("versions") or [])
        n = len(versions) + 1
        vpath = os.path.join(output_dir, f"clip_{int(clip['clip_no']):02d}_v{n}.mp4")
        try:
            shutil.copy2(out_path, vpath)
        except OSError as exc:
            log.warning("[versions] 保存第 %s 段 v%d 失败：%s", clip.get("clip_no"), n, exc)
            return
        versions.append(
            {
                "n": n,
                "path": vpath,
                "note": "初版" if n == 1 else str(clip.get("dirty_reason") or "重新生成"),
                "hints": list(clip.get("last_hints") or []),
                "cost_cny": round(float(cost or 0), 2),
                "created_at": datetime.now().isoformat(timespec="seconds"),
                # takes shot together by one multi-candidate regenerate share a batch id
                "batch": str(clip.get("version_batch") or ""),
                "first_frame_source": str(clip.get("first_frame_source") or ""),
                "chained_from": clip.get("chained_from"),
                "subject_versions": subject_versions or {},
                "character_version": character_version,
                "inputs": inputs or {},
                "script": graph.script_version(clip),
                "visual": GenerationOrchestrator._visual_inputs(clip),
            }
        )
        clip["versions"] = versions
        clip["current_version"] = n

    @staticmethod
    def subject_stale(
        review: dict[str, Any], index: int, latest: dict[str, str] | None = None,
    ) -> list[str]:
        clips = review.get("enriched_clips") or []
        if not 0 <= index < len(clips):
            return []
        if latest is None:
            latest = subjects.latest_versions(review.get("subjects") or [])
        shot = graph.build({"enriched_clips": [clips[index]]}, latest)
        reasons = graph.stale(shot).get("shot:0", [])
        return [r.subject_id for r in reasons if r.subject_id is not None]

    @staticmethod
    def chain_stale(clips: list[dict[str, Any]], index: int) -> bool:
        if not 0 < index < len(clips):
            return False
        pair = graph.build({"enriched_clips": clips[index - 1:index + 1]}, {})
        return any(r.kind == "chain" for r in graph.stale(pair).get("shot:1", []))

    @staticmethod
    def _sync_take_fields(clip: dict[str, Any], take: dict[str, Any] | None) -> None:
        """Clip-level first-frame fields follow the take in use (older takes may not have them)."""
        if take and take.get("first_frame_source"):
            clip["first_frame_source"] = take["first_frame_source"]
            clip["chained_from"] = take.get("chained_from")

    def _refresh_tail(self, review: dict[str, Any], index: int) -> str | None:
        """Extract clip ``index``'s current last frame (the start of a chained next clip)."""
        clip = review["enriched_clips"][index]
        src = self._clip_file(review, clip)
        out = os.path.join(review["output_dir"], f"tail_{int(clip['clip_no']):02d}.png")
        try:
            if os.path.isfile(src):
                i2v_mod.extract_last_frame(src, out)
                return out
        except Exception as exc:
            log.warning("[tail] 抽第 %s 段尾帧失败：%s", clip.get("clip_no"), exc)
        return None

    @classmethod
    def _boundary_transitions(
        cls,
        clips: list[dict[str, Any]], clip_paths: list[str], transition_type: str, transition_dur: float
    ) -> list[dict[str, Any]]:
        """One transition per boundary between ``clip_paths``.

        A clip that continues from the previous clip's last frame (first_frame_source
        ``chain``) gets a hard cut: the two frames match, and a fade would only ghost the
        motion and eat time — unless the previous clip has since been switched to another
        take (``chain_stale``): then the frames differ and the style's transition hides it.
        Every other boundary uses the style's transition.
        """
        by_no = {int(c.get("clip_no") or 0): c for c in clips}
        nos: list[int | None] = []
        for p in clip_paths:
            m = re.search(r"clip_(\d+)\.mp4$", os.path.basename(str(p)))
            nos.append(int(m.group(1)) if m else None)
        out: list[dict[str, Any]] = []
        for i in range(1, len(clip_paths)):
            cur = by_no.get(nos[i]) if nos[i] is not None else None
            prev_no = nos[i - 1]
            chained = bool(
                cur
                and cur.get("first_frame_source") == "chain"
                and prev_no is not None
                and nos[i] == prev_no + 1  # only when the clip it continues is really right before it
                and not cls.chain_stale(clips, clips.index(cur))
            )
            out.append(
                {"type": "cut", "duration_sec": 0.0}
                if chained
                else {"type": transition_type, "duration_sec": transition_dur}
            )
        return out

    # ── Phase 1: pick the opening image before paying for the video ────────

    @staticmethod
    def picked_frame_path(clip: dict[str, Any]) -> str:
        """Path of the first frame the reviewer picked for this shot ('' when none / missing)."""
        n = clip.get("frame_pick")
        if not n:
            return ""
        for opt in clip.get("frame_options") or []:
            if int(opt.get("n") or 0) == int(n):
                path = str(opt.get("path") or "")
                return path if path and os.path.isfile(path) else ""
        return ""

    async def _frame_review(self, conversation_id: str, *, finished: bool = False) -> tuple[str, dict[str, Any]]:
        state = await self.state_store.get(conversation_id)
        for key in ("prepared_storyboard", "pending_visual_clip_review", *(["completed_review"] if finished else [])):
            review = state.payload.get(key)
            if review:
                return key, review
        raise ValueError("当前没有可以挑首帧的分镜")

    @staticmethod
    def _check_frame_changeable(key: str, review: dict[str, Any], index: int) -> dict[str, Any]:
        clips = review.get("enriched_clips") or []
        if not 0 <= index < len(clips):
            raise ValueError(f"没有第 {index + 1} 段")
        if key == "pending_visual_clip_review" and index < int(review.get("current_index", 0)):
            raise ValueError(f"第 {index + 1} 段已经通过了，要换画面请用重拍")
        return clips[index]

    @classmethod
    def _check_frame_pickable(cls, key: str, review: dict[str, Any], index: int) -> dict[str, Any]:
        """A shot already passed can be given another opening image too: its next retake starts from it."""
        clips = review.get("enriched_clips") or []
        if 0 <= index < len(clips) and clips[index].get("status") in ("locked", "done"):
            return clips[index]
        return cls._check_frame_changeable(key, review, index)

    @staticmethod
    def frame_options_cost(n: int) -> float:
        return round(float(settings_mod.get_settings().image_cost_cny) * max(0, int(n)), 2)

    async def generate_frame_options(
        self, conversation_id: str, index: int, n: int = 4, note: str = "", *, batch=None
    ) -> dict[str, Any]:
        """Make ``n`` opening images for a shot that has not been shot yet (or the one under
        review), side by side, so the reviewer picks one before the video is paid for.

        Earlier options are kept; new ones are numbered after them.
        """
        key, review = await self._frame_review(conversation_id)
        clip = self._check_frame_changeable(key, review, index)
        n = max(1, min(4, int(n or 1)))
        spent = float(review.get("spent_cny") or 0.0)
        gen_cost.check_budget(batch.details["estimated_cost_cny"] if batch else self.frame_options_cost(n), spent=spent)
        if batch and (frame_review.fingerprint(batch.project_id, index, review, clip) != batch.details["base_hash"]
                      or frame_review.outdated(review, clip, subjects.latest_versions(subjects.selected(review, clip)))):
            raise ValueError("参考信息已变化，请同步后重试")
        note = (note or "").strip()
        products = subjects.selected(review, clip)
        prompt = subjects.prompt(shot_params_mod.image_prompt(clip), products)
        if note:
            prompt = f"{prompt}, {note}"
        options = list(clip.get("frame_options") or [])
        start_n = max([int(o.get("n") or 0) for o in options] or [0]) + 1
        await _refresh_custom_characters()
        try:
            records = await i2v_mod.generate_first_frame_options(
                prompt,
                n=n,
                style=get_template(review.get("style_name", DEFAULT_STYLE)),
                output_dir=review["output_dir"],
                clip_no=int(clip.get("clip_no") or index + 1),
                start_n=batch.start_n if batch else start_n,
                review_externally=bool(batch),
                product_ref_only=bool(products and not review.get("character_ref_path")),
                character_ref_path=subjects.frame_ref(
                    products, review, settings_mod.get_settings().product_ref_in_first_frame
                ),
                storyboard_id=review.get("storyboard_id"),
            )
        except ProviderSpecError as exc:
            if batch:
                await frame_batches.transition(
                    batch, "failed", spec_error=str(exc)[:500], successful=0,
                    failed=list(range(batch.start_n, batch.start_n + batch.requested)),
                    image_estimate_cny=0, review_estimate_cny=0,
                )
            raise
        unit = batch.details["image_unit_cny"] if batch else self.frame_options_cost(1)
        # Keep the user quote separate from the provider receipt, including a reported zero.
        model = batch.details["model"] if batch else frame_review.image_model()
        provider, _, model_id = model.partition("/")
        for r in records:
            actual = r.get("actual_cny")
            r.update(estimated_cny=unit, cost_cny=unit if actual is None else actual)
            if not r.get("simulated"):
                await cost_ledger.record(
                    conversation_id, kind="frame", provider=provider, model=model_id,
                    quoted_cny=unit, actual_cny=actual,
                )
        image_cost = round(sum(r["cost_cny"] for r in records), 4)
        review_cost = 0.0
        if batch:
            numbers = {r["n"] for r in records}
            missing = sorted(set(range(batch.start_n, batch.start_n + n)) - numbers)
            measured = bool(records) and all(r.get("actual_cny") is not None for r in records)
            await frame_batches.transition(batch, "scoring", successful=len(records), failed=missing,
                                           image_estimate_cny=round(unit * len(records), 2),
                                           image_actual_cny=image_cost if measured else None)
            if records:
                await self.notifier.emit_progress(conversation_id, "generating", 50, "首帧评分中")
            for r in records:
                await frame_batches.score(batch, r, prompt, products, review.get("character_ref_path"))
            review_cost = round(sum(r["evaluation"]["estimated_cny"] for r in records), 4)
            # Never write an old snapshot over a later edit or human choice.
            key, review = await self._frame_review(conversation_id)
            clip = review["enriched_clips"][index]
            spent = float(review.get("spent_cny") or 0)
            options = list(clip.get("frame_options") or [])
        stamp = datetime.now().isoformat(timespec="seconds")
        for r in records:
            r.update(note=note, created_at=stamp)
        if batch and records:
            clip["frame_blind"] = batch.details["blind"]
        clip["frame_options"] = options + records
        review["spent_cny"] = round(spent + image_cost + review_cost, 4)
        if batch:
            late = (frame_review.fingerprint(batch.project_id, index, review, clip) != batch.details["base_hash"]
                    or frame_review.outdated(review, clip, subjects.latest_versions(products)))
            await frame_batches.transition(
                batch, "failed" if not records else "stale" if late else "partial" if len(records) < n else "done",
                review_estimate_cny=review_cost, review_actual_cny=None if any(
                    r["evaluation"]["actual_cny"] is None for r in records) else 0,
                review_elapsed_ms=sum(r["evaluation"]["elapsed_ms"] for r in records),
            )
        await self.state_store.save(conversation_id, **{key: review})
        if not records:
            raise RuntimeError(f"第 {index + 1} 段的首帧全部生成失败")
        await self.notifier.send_text(
            conversation_id,
            f"第 {clip.get('clip_no', index + 1)} 段出了 {len(records)} 张首帧，挑一张后再拍视频。",
        )
        return dict(clip)

    async def pick_frame(self, conversation_id: str, index: int, n: int, *, project_id: str = "",
                         presentation=None, request=None, source="manual") -> dict[str, Any]:
        """Use option ``n`` as the shot's first frame (0 = back to automatic). No API cost.

        Every pick is logged with the scores of the options shown, so automatic scoring can
        later be checked against what people actually chose.
        """
        key, review = await self._frame_review(conversation_id, finished=True)
        clip = self._check_frame_pickable(key, review, index)
        options = clip.get("frame_options") or []
        if n:
            target = next((o for o in options if int(o.get("n") or 0) == int(n)), None)
            if not target or not os.path.isfile(str(target.get("path") or "")):
                raise ValueError(f"第 {index + 1} 段没有第 {n} 张首帧")
            if project_id:
                frame_review.validate_pick(project_id, index, review, clip, n)
            if target.get("origin"):
                await frame_edit.check_usable(review, clip)
        if project_id and selections.enabled():
            clip["frame_decision"] = await selections.choose(
                project_id, index, review, "frame", n, presentation=presentation, request=request, source=source)
        if n:
            clip["frame_pick"] = int(n)
            review.setdefault("frame_picks", []).append(
                {
                    "clip_no": int(clip.get("clip_no") or index + 1),
                    "picked": int(n),
                    "candidate_id": target.get("candidate_id"),
                    "shown": [
                        {"n": int(o.get("n") or 0), "score": o.get("score"), "artifact": bool(o.get("artifact"))}
                        for o in options
                    ],
                    "at": datetime.now().isoformat(timespec="seconds"),
                }
            )
        else:
            clip.pop("frame_pick", None)
        await self.state_store.save(conversation_id, **{key: review})
        return dict(clip)

    async def _editable_review(self, conversation_id: str) -> tuple[str, dict[str, Any]]:
        """The review state whose clips can still be changed: the one under review, or the
        snapshot kept after the final video was made (``completed_review``)."""
        state = await self.state_store.get(conversation_id)
        for key in ("pending_visual_clip_review", "completed_review"):
            review = state.payload.get(key)
            if review:
                return key, review
        raise ValueError("当前没有可修改的片段")

    @staticmethod
    def _clip_file(review: dict[str, Any], clip: dict[str, Any]) -> str:
        return os.path.join(review["output_dir"], f"clip_{int(clip['clip_no']):02d}.mp4")

    @staticmethod
    def _check_changeable(key: str, review: dict[str, Any], index: int) -> dict[str, Any]:
        clips = review.get("enriched_clips") or []
        if not 0 <= index < len(clips):
            raise ValueError(f"没有第 {index + 1} 段")
        clip = clips[index]
        if key == "pending_visual_clip_review":
            current_index = int(review.get("current_index", 0))
            if index > current_index or (index < current_index and clip.get("status") != "locked"):
                raise ValueError(f"第 {index + 1} 段还没生成，轮到它时再改")
        elif clip.get("status") not in ("locked", "done"):
            raise ValueError(f"第 {index + 1} 段没有已完成的版本")
        return clip

    async def select_clip_version(self, conversation_id: str, index: int, version: int, *,
                                  presentation=None, request=None, source="manual") -> dict[str, Any]:
        """Round W2: switch a clip to another take (no API cost).

        Works for the clip under review, for clips already locked, and after the final video
        was made — then the final video is marked stale until it is re-composed.
        """
        key, review = await self._editable_review(conversation_id)
        clip = self._check_changeable(key, review, index)
        target = next((v for v in clip.get("versions") or [] if int(v.get("n", 0)) == int(version)), None)
        if not target or not os.path.isfile(target["path"]):
            raise ValueError(f"第 {clip['clip_no']} 段没有 v{version}")
        if conversation_id.startswith("web:") and selections.enabled():
            clip["video_decision"] = await selections.choose(
                conversation_id.removeprefix("web:"), index, review, "video", version,
                presentation=presentation, request=request, source=source)
        is_reviewing = key == "pending_visual_clip_review" and index == int(review.get("current_index", 0))
        dest = review.get("current_clip_path") if is_reviewing else self._clip_file(review, clip)
        if dest:
            shutil.copy2(target["path"], dest)
        changed = int(clip.get("current_version") or 0) != int(version)
        clip["current_version"] = int(version)
        self._sync_take_fields(clip, target)
        if changed and target.get("visual") and target.get("script") == graph.script_version(clip):
            self._restore_pick(review, clip, target)
        if key == "completed_review" and changed:
            if review.get("composed_from") is None:
                review["legacy_final_stale"] = review["final_stale"] = True
            else:
                review["final_stale"] = "final" in graph.stale(graph.build(review, {}))
        # the clip right before the one under review: its regenerations chain from this take now
        if key == "pending_visual_clip_review" and changed and index == int(review.get("current_index", 0)) - 1:
            review["prev_tail_frame"] = self._refresh_tail(review, index)
        await self.state_store.save(conversation_id, **{key: review})
        msg = f"第 {clip['clip_no']} 段已切换到 v{version}（{target['note']}）。"
        if changed and self.chain_stale(review["enriched_clips"], index + 1):
            msg += f"第 {clip['clip_no'] + 1} 段是接它的结尾画面拍的，可以按新结尾重拍一版接上。"
        if key == "completed_review" and changed and review["final_stale"]:
            msg += "成片还是旧的，更新后生效。"
        await self.notifier.send_text(conversation_id, msg)
        return dict(clip)

    async def reshoot_clip(
        self,
        conversation_id: str,
        index: int,
        note: str,
        *,
        hints: list[str] | None = None,
        candidates: int = 1,
        rechain: bool = False,
        batch_refresh: bool = False,
    ) -> bool:
        """Re-shoot a clip that was already locked (during review or after the final video).

        ``rechain``: only re-shoot it from the previous clip's new last frame, prompts unchanged
        (after the previous clip was switched to another take).

        Shoots 1–4 new takes kept as versions; the locked take stays in use until the user
        picks another one, and the review position does not move. The clip starts from the
        previous clip's current last frame when the first-frame strategy chains it.
        """
        key, review = await self._editable_review(conversation_id)
        clip = self._check_changeable(key, review, index)
        if key == "pending_visual_clip_review" and index == int(review.get("current_index", 0)):
            raise ValueError("正在审核的镜头请直接重新生成")
        note = (note or "").strip()
        if rechain:
            if index == 0 or clip.get("first_frame_source") != "chain":
                raise ValueError(f"第 {clip['clip_no']} 段不是接上一段结尾拍的")
            note = note or "接上一段新的结尾画面"
            clip.pop("frame_pick", None)  # it starts from the previous shot, not from a picked image
        if not note:
            raise ValueError("重拍时请写清楚要怎么改")
        subjects.refresh(review, clip.get("subject_refs") or [])
        await roles.refresh(review)
        enriched = review["enriched_clips"]
        kept = {k: review.get(k) for k in ("current_index", "current_clip", "current_clip_path", "clip_paths", "prev_tail_frame")}
        kept_status = [c.get("status") for c in enriched]
        locked_version = int(clip.get("current_version") or len(clip.get("versions") or []) or 0)

        # chain from the previous clip as it is now (its version may have changed since)
        review["prev_tail_frame"] = self._refresh_tail(review, index - 1) if index > 0 else None

        clip["regen_count"] = int(clip.get("regen_count", 0)) + 1
        clip["dirty_reason"] = note
        clip["last_hints"] = list(hints or [])
        # Only explicit human feedback belongs in prompts. Batch reasons are metadata.
        if not rechain and not batch_refresh:
            self._add_revision(clip, note)
        takes = max(1, min(4, int(candidates or 1)))
        clip["version_batch"] = f"r{clip['regen_count']}-{datetime.now().strftime('%H%M%S')}"
        made = 0
        try:
            for take in range(takes):
                before = len(clip.get("versions") or [])
                await self.notifier.emit_progress(
                    conversation_id, "generating", 50, f"正在重拍第 {clip['clip_no']} 段（{take + 1}/{takes}）"
                )
                await self.generate_next_clip(
                    conversation_id, review, start_index=index, batch_refresh=batch_refresh,
                )
                if len(clip.get("versions") or []) <= before:
                    break  # stopped (budget, failure): don't keep spending
                made += 1
                if take + 1 < takes:
                    clip["regen_count"] = int(clip.get("regen_count", 0)) + 1
        finally:
            clip.pop("version_batch", None)
            # put everything back: review position, statuses, and the locked take on disk
            review.update(kept)
            for c, st in zip(enriched, kept_status):
                c["status"] = st
            locked = next((v for v in clip.get("versions") or [] if int(v.get("n", 0)) == locked_version), None)
            if locked and os.path.isfile(locked["path"]):
                shutil.copy2(locked["path"], self._clip_file(review, clip))
            clip["current_version"] = locked_version
            self._sync_take_fields(clip, locked)
            if (key == "completed_review" and locked and locked.get("visual")
                    and locked.get("script") == graph.script_version(clip)):
                self._restore_pick(review, clip, locked)
            if key == "completed_review":
                await self.state_store.pop_keys(conversation_id, "pending_visual_clip_review")
            await self.state_store.save(conversation_id, **{key: review})
            await self.persistence.update_clip_state(
                review.get("storyboard_id"),
                clip_no=int(clip["clip_no"]),
                clip_id=clip.get("clip_id"),
                status=str(clip.get("status") or "locked"),
            )
        if batch_refresh:
            return made > 0
        await self.notifier.send_text(
            conversation_id,
            f"第 {clip['clip_no']} 段重拍了 {made} 版，原来的 v{locked_version} 仍在使用，挑一个满意的换上。",
        )
        return made > 0

    async def set_draft_mode(self, conversation_id: str, enabled: bool) -> dict[str, Any]:
        """Shoot the whole storyboard as cheap drafts (or not). Only before the first shot is paid for."""
        review = (await self.state_store.get(conversation_id)).payload.get("prepared_storyboard")
        if not review:
            raise ValueError("开拍之后不能再改，重拍时可以逐镜选择样片")
        provider = review.get("video_provider") or video_registry.default_provider_name()
        for clip in review["enriched_clips"]:
            wanted = take_budget.quality_of(clip, provider, enabled)
            if wanted == "draft" and clip.get("quality") != "draft":
                clip["full_quality"] = clip.get("quality") or "standard"
            clip["quality"] = wanted
        review["cost_estimate"] = gen_cost.estimate_plan_cost(review["enriched_clips"], provider).to_dict()
        await self.state_store.save(conversation_id, prepared_storyboard=review)
        return review

    async def finish_draft(self, conversation_id: str, index: int, version: int) -> int:
        """Make the full-resolution final of a draft take and keep it as a new version.

        The model reuses everything the draft was made with, so the new take keeps the draft's
        opening image, script and chain; only the picture gets sharper.
        """
        review = (await self.state_store.get(conversation_id)).payload.get("completed_review")
        if not review:
            raise ValueError("出过成片之后才能出正片")
        clip = self._check_changeable("completed_review", review, index)
        sample = next((v for v in clip.get("versions") or [] if int(v.get("n") or 0) == version), None)
        if sample is None or finals.reason(clip, sample):
            raise ValueError("这一版样片不能出正片")
        inputs = sample["inputs"]
        provider, duration = inputs["provider"], int(inputs["duration_sec"])
        quoted = video_registry.estimate_cost(provider, duration, "final")
        spent = float(review.get("spent_cny") or 0)
        gen_cost.check_budget(quoted, spent=spent)
        await self.notifier.emit_progress(conversation_id, "generating", 50, f"正在出镜头 {index + 1} 的正片")
        # A fixed name: running again after a dropped connection picks the same paid task up.
        out = os.path.join(review["output_dir"], f"clip_{int(clip['clip_no']):02d}_final_of_v{version}.mp4")
        result = await video_registry.finish_draft(
            provider, task_id=inputs["draft_task_id"], output_path=out, duration_sec=duration,
            aspect_ratio=get_template(review.get("style_name", DEFAULT_STYLE)).aspect_ratio)
        n = max(int(v.get("n") or 0) for v in clip["versions"]) + 1
        path = os.path.join(review["output_dir"], f"clip_{int(clip['clip_no']):02d}_v{n}.mp4")
        os.replace(out, path)
        cost = round(float(result.cost_cny or 0), 4)
        take = {k: v for k, v in sample.items() if k not in (
            "batch", "slot", "comparison_id", "evaluation", "blind", "retries", "hints")}
        take.update(
            n=n, path=path, note=f"正片，由第 {version} 版样片出", draft_of=version, hints=[], batch="",
            created_at=datetime.now().isoformat(timespec="seconds"), candidate_id=uuid.uuid4().hex,
            content_hash=frame_review.content(path), cost_cny=round(cost, 2), total_cny=cost,
            measured_cny=0.0 if result.cost_is_estimate else cost,
            inputs={**{k: v for k, v in inputs.items() if not k.startswith("draft_")},
                    "model": result.model, "tier": "final", "quality": "final"})
        clip["versions"].append(take)
        review["spent_cny"] = round(spent + cost, 4)
        await cost_ledger.record_video(conversation_id, result, provider, duration)
        await self.state_store.save(conversation_id, completed_review=review)
        return n

    async def reshoot_part(self, conversation_id: str, index: int, quote: dict[str, Any], change: str) -> int:
        """Shoot a few seconds of a take again and keep the result as a new version.

        The new part starts (and, inside the shot, ends) on the original pictures. The rest of the
        take, its length and its sound are untouched, and the take in use does not change.
        """
        key, review = await self._editable_review(conversation_id)
        clip = self._check_changeable(key, review, index)
        fallback = review.get("video_provider") or video_registry.default_provider_name()
        base = segments.take_of(clip, quote["version"])
        now = await asyncio.to_thread(
            segments.plan, clip, fallback, quote["version"], quote["start_sec"], quote["length_sec"])
        if now["plan_id"] != quote["plan_id"]:
            raise ValueError("片段或价格有变化，请重新确认")
        provider, length, (first, last) = quote["provider"], quote["length_sec"], quote["frames"]
        parts = os.path.join(review["output_dir"], "parts")
        os.makedirs(parts, exist_ok=True)
        # The same request keeps the same name: after a failure it picks the paid part up again.
        name = f"clip_{int(clip['clip_no']):02d}_part_" + hashlib.sha256(
            f"{quote['plan_id']}:{change}".encode()).hexdigest()[:12]
        piece, opening, closing = (os.path.join(parts, name + end) for end in (".mp4", "_first.png", "_last.png"))
        path = os.path.join(
            review["output_dir"],
            f"clip_{int(clip['clip_no']):02d}_v{max(int(v.get('n') or 0) for v in clip['versions']) + 1}.mp4")
        await self.notifier.emit_progress(conversation_id, "generating", 50, f"正在重拍镜头 {index + 1} 的片段")
        paid = (review.get("paid_parts") or {}).get(name)
        if paid is None or not os.path.isfile(piece):
            spent = float(review.get("spent_cny") or 0)
            gen_cost.check_budget(quote["cost_cny"], spent=spent)
            await asyncio.to_thread(clip_splice.frame_at, base["path"], first, opening)
            if not quote["to_end"]:
                # the frame right before the original goes on
                await asyncio.to_thread(clip_splice.frame_at, base["path"], last - 1, closing)
            products = subjects.selected(review, clip)
            refs = subjects.video_refs(
                products, review.get("ref_image_paths") or [],
                video_registry.get_capabilities(provider).max_ref_images if products else 0)
            try:
                result = await video_registry.generate_video(
                    image_path=opening, end_image_path=None if quote["to_end"] else closing,
                    prompt=f"{change}\n{subjects.prompt(shot_params_mod.video_prompt(clip), products)}",
                    output_path=piece, duration_sec=length, quality=quote["tier"] or "standard",
                    aspect_ratio=get_template(review.get("style_name", DEFAULT_STYLE)).aspect_ratio,
                    ref_image_paths=refs, provider=provider, allow_fallback=False)
            except ProviderTaskFailedError as exc:
                await self._book_failed_jobs(conversation_id, review, index, exc)
                raise
            paid = {"cost_cny": round(float(result.cost_cny or 0), 4), "measured": not result.cost_is_estimate,
                    "model": result.model}
            # Saved before the edit, so a failed edit does not pay for the same seconds again.
            review["spent_cny"] = round(spent + paid["cost_cny"], 4)
            review.setdefault("paid_parts", {})[name] = paid
            await cost_ledger.record_video(conversation_id, result, provider, length)
            await self.state_store.save(conversation_id, **{key: review})
        await asyncio.to_thread(clip_splice.splice, base["path"], piece, first, last, path)
        n = int(path.rsplit("_v", 1)[1].removesuffix(".mp4"))
        cost = paid["cost_cny"]
        take = {k: v for k, v in base.items() if k not in (
            "batch", "slot", "comparison_id", "evaluation", "blind", "retries", "hints", "draft_of", "ends_like")}
        take.update(
            n=n, path=path, note=segments.note(quote, change), hints=[], batch="",
            created_at=datetime.now().isoformat(timespec="seconds"), candidate_id=uuid.uuid4().hex,
            content_hash=frame_review.content(path), cost_cny=round(cost, 2), total_cny=cost,
            measured_cny=cost if paid["measured"] else 0.0,
            part={"of": int(base["n"]), "start_sec": quote["start_sec"], "end_sec": quote["end_sec"],
                  "provider": provider, "model": paid["model"]},
            inputs={k: v for k, v in (base.get("inputs") or {}).items() if not k.startswith("draft_")})
        if not quote["to_end"]:
            take["ends_like"] = graph.ending(clip, int(base["n"]))
        clip["versions"].append(take)
        review["paid_parts"].pop(name, None)
        await self.state_store.save(conversation_id, **{key: review})
        await self.notifier.send_text(
            conversation_id, f"镜头 {index + 1} 的片段重拍好了，是第 {n} 版。原来的一版仍在使用，满意再换上。")
        return n

    async def edit_script(
        self,
        conversation_id: str,
        index: int,
        *,
        narration: str | None = None,
        visual_prompt: str | None = None,
    ) -> bool:
        """Change one shot's text after the final video was made. Nothing is generated here.

        A new picture description makes that shot stale (and, through the refresh plan, the
        shots chained after it); new narration only makes the voice-over and subtitles stale.
        The refresh plan then quotes exactly that work.
        """
        state = await self.state_store.get(conversation_id)
        review = state.payload.get("completed_review")
        if not review or state.payload.get("pending_visual_clip_review"):
            raise ValueError("成片做好之后才能这样改；审核中请逐镜处理")
        clip = self._check_changeable("completed_review", review, index)
        enriched = review["enriched_clips"]

        old_visual = str(clip.get("scene_summary") or clip.get("kling_prompt") or clip.get("image_prompt") or "")
        new_visual = (visual_prompt or "").strip()
        visual_changed = visual_prompt is not None and bool(new_visual) and new_visual != old_visual.strip()
        new_narration = narration.strip() if narration is not None else str(clip.get("narration_segment") or "").strip()
        narration_changed = new_narration != str(clip.get("narration_segment") or "").strip()
        if visual_prompt is not None and not new_visual:
            raise ValueError("画面描述不能为空")
        if new_visual and new_visual == str(clip.get("kling_prompt") or "").strip():
            visual_changed = False  # unchanged text submitted by the old editor
        if not visual_changed and not narration_changed:
            return False
        limit = get_shot_narration_char_limit(
            float(clip.get("duration_sec") or 5), settings_mod.get_settings().narration_chars_per_sec
        )
        if narration_changed and len(new_narration) > limit:
            raise ValueError(f"旁白字数（{len(new_narration)} 字）超过 {clip.get('duration_sec')}s 片段上限 {limit} 字，请精简后再保存")

        # Old projects may have a cut with no per-shot composition map. Preserve its
        # independent stale flag so undoing narration cannot erase a previous take switch.
        before = graph.script_version(clip)
        for take in clip.get("versions") or []:
            if take.setdefault("script", before) == before:
                take.setdefault("visual", self._visual_inputs(clip))
        if review.get("composed_from") is None:
            review.setdefault("legacy_final_stale", bool(review.get("final_stale")))
            review.setdefault("final_stale", False)
        for kind, version in graph.soundtrack(review).items():
            review.setdefault(f"composed_{kind}", version)

        if visual_changed:
            self._apply_visual_edit(review, clip, new_visual)
        if narration_changed:
            clip["narration_segment"] = new_narration
            full = " ".join(
                (c.get("narration_segment") or "").strip() for c in enriched if (c.get("narration_segment") or "").strip()
            ).strip()
            total = float(sum(int(c.get("duration_sec") or 5) for c in enriched))
            review["narration_text"] = full
            review["timed_captions"] = rebuild_timed_captions_from_narration(enriched, full, total)
        plan = review.get("plan")
        if isinstance(plan, dict) and isinstance(plan.get("clips"), list) and index < len(plan["clips"]):
            plan["clips"][index]["narration_segment"] = clip["narration_segment"]
            plan["clips"][index]["scene_summary"] = clip.get("scene_summary", "")
        review["final_stale"] = "final" in graph.stale(graph.build(review, {}))

        await self.state_store.save(conversation_id, completed_review=review)
        await self.persistence.update_clip_state(
            review.get("storyboard_id"),
            clip_no=int(clip["clip_no"]),
            clip_id=clip.get("clip_id"),
            narration_segment=clip["narration_segment"],
            prompt=clip.get("image_prompt"),
            kling_prompt=clip.get("kling_prompt"),
        )
        parts = (["画面描述"] if visual_changed else []) + (["旁白"] if narration_changed else [])
        await self.notifier.send_text(
            conversation_id,
            f"第 {clip['clip_no']} 段的{'和'.join(parts)}已保存，还没花钱。顶部的更新清单里可以看到要重做哪些、多少钱。",
        )
        return True

    async def recompose_final(self, conversation_id: str) -> dict[str, Any] | None:
        """Make the final video again from the clips' current takes (after shots were changed)."""
        state = await self.state_store.get(conversation_id)
        review = state.payload.get("completed_review")
        if not review:
            raise ValueError("还没有成片，不需要重新合成")
        await self.notifier.emit_progress(conversation_id, "postprod", 75, "正在重新合成成片")
        # No intermediate from another cut may be consumed or overwrite the published assets.
        with tempfile.TemporaryDirectory(dir=review["output_dir"], prefix="compose_") as work_dir:
            return await self.finalize(conversation_id, review, work_dir=work_dir)

    async def review_clip(
        self,
        conversation_id: str,
        action: str,
        note: str = "",
        *,
        hints: list[str] | None = None,
        candidates: int = 1,
        presentation: str | None = None,
    ) -> bool:
        """Process a clip review decision: 'continue' | 'regenerate' | 'cancel'.

        ``candidates`` > 1 (regenerate only) shoots that many takes in a row; every take is kept
        as a version of the same batch and the reviewer picks one side by side.
        """
        if action not in ("continue", "regenerate", "cancel"):
            return False

        state = await self.state_store.get(conversation_id)
        session = state.payload
        if not session or not session.get("pending_visual_clip_review"):
            return False

        review = session["pending_visual_clip_review"]
        style_name = review.get("style_name", state.style_name)
        current_index = int(review.get("current_index", 0))
        enriched_clips = review["enriched_clips"]
        current_clip = enriched_clips[current_index]
        current_path = review.get("current_clip_path")
        gs_id = session.get("generation_session_id") or review.get("generation_session_id")
        hints_list = list(hints) if hints is not None else []

        storyboard_id = review.get("storyboard_id")
        if gs_id:
            await self.persistence.emit_review_event(
                gs_id,
                stage="clip",
                decision="regen" if action == "regenerate" else action,
                clip_index=current_index + 1,
                comment=note,
                hints=hints_list,
                event_metadata={
                    "regen_count": current_clip.get("regen_count", 0),
                    "duration_sec": current_clip.get("duration_sec", 5),
                },
            )

        if action == "cancel":
            current_clip["status"] = "cancelled"
            remember_visual_review_action(style_name, "cancel", note)
            await self.persistence.update_clip_state(
                storyboard_id,
                clip_no=int(current_clip["clip_no"]),
                clip_id=current_clip.get("clip_id"),
                status="cancelled",
            )
            await self.persistence.update_storyboard_status(storyboard_id, "cancelled")
            await self.persistence.update_generation_session(gs_id, status="cancelled")
            await self.state_store.pop_keys(
                conversation_id, "pending_visual_clip_review", "pending_visual_review"
            )
            await self.notifier.send_text(
                conversation_id,
                "已取消这条视频的后续生成，并记录你的操作偏好。",
            )
            await self.notifier.emit_progress(conversation_id, "cancelled", 100, "已取消生成")
            return True

        if action == "regenerate":
            remember_visual_review_action(style_name, "regenerate", note)
            if not note:
                await self.notifier.send_text(
                    conversation_id,
                    "请用「2.重新生成: 你的改动意见」告诉我怎么改。",
                )
                return True
            subjects.refresh(review, current_clip.get("subject_refs") or [])
            await roles.refresh(review)
            current_clip["status"] = "dirty"
            current_clip["dirty_reason"] = note
            current_clip["regen_count"] = current_clip.get("regen_count", 0) + 1
            current_clip["last_hints"] = hints_list
            self._add_revision(current_clip, note)
            review["clip_paths"] = [p for p in review.get("clip_paths", []) if p != current_path]
            await self.persistence.update_clip_state(
                storyboard_id,
                clip_no=int(current_clip["clip_no"]),
                clip_id=current_clip.get("clip_id"),
                status="dirty",
                regen_count=current_clip["regen_count"],
                dirty_reason=note,
                prompt=current_clip["image_prompt"],
                kling_prompt=current_clip["kling_prompt"],
            )
            takes = max(1, min(4, int(candidates or 1)))
            current_clip["version_batch"] = (
                f"b{int(current_clip['regen_count'])}-{datetime.now().strftime('%H%M%S')}" if takes > 1 else ""
            )
            for take in range(takes):
                before = len(current_clip.get("versions") or [])
                if take:
                    await self.notifier.emit_progress(
                        conversation_id, "generating", 50, f"正在生成第 {take + 1}/{takes} 个候选"
                    )
                await self.generate_next_clip(conversation_id, review, start_index=current_index)
                if len(current_clip.get("versions") or []) <= before:
                    break  # stopped (budget, failure): don't keep spending
                if take + 1 < takes:
                    current_clip["regen_count"] = int(current_clip.get("regen_count", 0)) + 1
            current_clip.pop("version_batch", None)
            await self.state_store.save(conversation_id, pending_visual_clip_review=review)
            return True

        await selections.observe(selections.confirm_video, conversation_id, current_index, review, presentation)
        current_clip["status"] = "locked"
        current_clip["locked_at"] = datetime.now().isoformat(timespec="seconds")
        remember_visual_review_action(style_name, "continue", f"clip_index={current_index + 1}")
        total_clips = int(review.get("total_clips", len(enriched_clips)))
        if current_index + 1 >= total_clips:
            await self.persistence.update_clip_state(
                storyboard_id,
                clip_no=int(current_clip["clip_no"]),
                clip_id=current_clip.get("clip_id"),
                status="locked",
            )
            try:
                await self.finalize(conversation_id, review)
            except Exception as exc:
                try:
                    gs_id = (await self.state_store.get(conversation_id)).get(
                        "generation_session_id"
                    ) or review.get("generation_session_id")
                    await self.persistence.update_storyboard_status(storyboard_id, "failed")
                    if gs_id:
                        await self.persistence.update_generation_session(gs_id, status="failed")
                        await self.persistence.emit_review_event(
                            gs_id, stage="final", decision="failed", comment=str(exc)[:500]
                        )
                        await self.record_failure(
                            conversation_id,
                            stage="final",
                            exc=exc,
                            session_id=gs_id,
                        )
                except Exception:
                    pass
                raise
            return True

        try:
            tail_out = os.path.join(review["output_dir"], f"tail_{current_clip['clip_no']:02d}.png")
            if current_path:
                i2v_mod.extract_last_frame(current_path, tail_out)
                review["prev_tail_frame"] = tail_out
        except Exception as exc:
            review["prev_tail_frame"] = None
            log.warning("[visual_review] tail frame extraction failed: %s", exc)
            qr = QualityReport.from_dict(review.get("quality_report"))
            qr.warn(
                "TAIL_FRAME_FAILED",
                f"第 {current_clip['clip_no']} 段抽尾帧失败，下一段将回退为重新文生图首帧",
                {"clip_no": current_clip["clip_no"], "error": str(exc)[:200]},
            )
            review["quality_report"] = qr.to_dict()

        await self.persistence.update_clip_state(
            storyboard_id,
            clip_no=int(current_clip["clip_no"]),
            clip_id=current_clip.get("clip_id"),
            status="locked",
            tail_frame_url=review.get("prev_tail_frame") or "",
        )

        await self.generate_next_clip(conversation_id, review, start_index=current_index + 1)
        return True

    # ── Stage 4: Post-production & final delivery ────────────────────────────

    async def finalize(
        self,
        conversation_id: str,
        review: dict[str, Any] | None = None,
        *,
        work_dir: str | None = None,
    ) -> dict[str, Any] | None:
        if review is None:
            state = await self.state_store.get(conversation_id)
            review = state.payload.get("pending_visual_clip_review")
            if not review:
                return None

        choice_idx = int(review.get("choice_idx", 1))
        # the narration and subtitles this cut is made from (an edit later makes it stale)
        soundtrack = graph.soundtrack(review)
        operator = review.get("operator", "解说")
        style_name = review.get("style_name", DEFAULT_STYLE)
        source_name = review.get("source_name", "manual")
        current_theme = review.get("current_theme", operator)
        scripts_text = review.get("scripts_text", "")
        plan = review.get("plan", {})
        narration_text = review.get("narration_text", "")
        fallback_scene = review.get("fallback_scene", operator)
        captions = review.get("captions", [])
        timed_captions = review.get("timed_captions", [])
        plan_duration_sec = float(review.get("plan_duration_sec", 0) or 0)
        image_prompt = review.get("image_prompt", "")
        vi_tags = review.get("vi_tags", [])
        output_dir = work_dir or review.get("output_dir", "")
        clip_paths = review.get("clip_paths", [])
        total_clips = int(review.get("total_clips", len(clip_paths) or 1))
        rhythm_plan = review.get("rhythm_plan")
        rhythm_density = float(review.get("rhythm_density", 0.0) or 0.0)
        voice_key = review.get("voice_key") or chains.get_voice_for_style(style_name)
        style = get_template(style_name)
        quality_report = QualityReport.from_dict(review.get("quality_report"))
        quality_report.metric("total_clips", total_clips)
        quality_report.metric("succeeded_clips", len(clip_paths))

        final_path = os.path.join(output_dir, "final.mp4")
        cfg_settings = settings_mod.get_settings()
        transition_type = getattr(style, "transition_type", None) or cfg_settings.default_transition_type
        transition_dur = (
            getattr(style, "transition_duration_sec", None)
            if getattr(style, "transition_duration_sec", None) is not None
            else cfg_settings.default_transition_duration_sec
        )
        effective_video_duration_sec = plan_duration_sec
        if len(clip_paths) == 1:
            final_path = clip_paths[0]
        else:
            transitions = self._boundary_transitions(
                review.get("enriched_clips") or [], clip_paths, transition_type, float(transition_dur)
            )
            quality_report.metric(
                "hard_cuts_on_chained_shots", sum(1 for t in transitions if t["type"] == "cut")
            )
            try:
                final_path, effective_video_duration_sec = await asyncio.to_thread(
                    i2v_mod.concat_with_transitions,
                    clip_paths,
                    transitions,
                    final_path,
                )
                quality_report.metric("transition_type", f"{transition_type} ({float(transition_dur):.2f}s)")
                quality_report.metric("video_duration_after_transitions_sec", effective_video_duration_sec)
            except Exception as xfade_exc:
                log.warning("[visual_review] xfade concat failed, falling back to concat_clips: %s", xfade_exc)
                quality_report.warn(
                    "TRANSITION_FALLBACK",
                    f"转场拼接失败（{transition_type}），已退回硬切拼接",
                    {"transition": transition_type, "error": str(xfade_exc)[:200]},
                )
                try:
                    await asyncio.to_thread(i2v_mod.concat_clips, clip_paths, final_path)
                except Exception as exc:
                    log.error("[visual_review] concat failed: %s", exc)
                    quality_report.warn("CONCAT_FAILED", "片段拼接失败，已退回仅使用第 1 段", {"error": str(exc)[:200]})
                    final_path = clip_paths[0]
                    await self.notifier.send_text(conversation_id, "拼接失败，先用第一段继续后期。")

        await self.notifier.send_text(conversation_id, "视觉片段已全部确认，开始配音、字幕和最终成片...")
        await self.notifier.emit_progress(conversation_id, "postprod", 75, "开始音频与后期处理")

        voiceover_path = None
        voiceover_result = None
        if narration_text:
            try:
                vo_out = os.path.join(output_dir, "voiceover.mp3")
                voiceover_result = await voiceover_mod.synthesize_with_fallback(
                    text=narration_text, output_path=vo_out, voice=voice_key
                )
                if not os.path.isfile(vo_out) or not os.path.getsize(vo_out):
                    raise RuntimeError("未生成配音文件")
                voiceover_path = vo_out
                if getattr(voiceover_result, "duration_ms", 0):
                    quality_report.metric("voiceover_sec", round(voiceover_result.duration_ms / 1000.0, 2))
            except Exception as exc:
                await self.record_failure(conversation_id, stage="final", exc=exc, error_code="TTS_TIMEOUT")
                if work_dir:
                    raise RuntimeError("配音失败，已保留原成片，请重试") from exc
                soundtrack["voice"] = "failed"
                log.warning("[visual_review] TTS failed: %s", exc)
                quality_report.warn("TTS_FAILED", "AI 配音生成失败，成片将无旁白", {"error": str(exc)[:200]})

        sfx_items = []
        try:
            sfx_plan = await sfx_mod.analyze_scene_sfx(
                fallback_scene,
                video_duration_sec=effective_video_duration_sec or plan.get("total_duration_sec", 10),
            )
            sfx_items = list(sfx_plan.items)
        except Exception as exc:
            log.warning("[visual_review] sfx failed: %s", exc)
            quality_report.warn("SFX_FAILED", "音效分析失败，已跳过音效", {"error": str(exc)[:200]})

        # Extract rhythm SFX cues BEFORE mixing so they are actually mixed into the audio track
        if rhythm_plan:
            try:
                from layers.L5_postprod.rhythm_editor import extract_sfx_cues

                for cue in extract_sfx_cues(rhythm_plan):
                    sfx_type = cue["sfx_type"]
                    sfx_items.append(
                        sfx_mod.SFXItem(
                            category=sfx_type,
                            name=sfx_type,
                            timestamp_sec=float(cue["timestamp_sec"]),
                            duration_sec=1.2,
                            file_path=sfx_mod._resolve_sfx_file(sfx_type),
                        )
                    )
            except Exception as exc:
                log.warning("[visual_review] rhythm sfx cue extraction failed: %s", exc)

        missing_sfx = [
            getattr(it, "category", "") or getattr(it, "name", "")
            for it in sfx_items
            if not getattr(it, "file_path", None)
        ]
        if missing_sfx:
            quality_report.warn(
                "SFX_MISSING",
                f"缺少音效素材（{', '.join(missing_sfx[:4])}），对应音效已跳过",
                {"missing_types": missing_sfx},
            )

        bgm_path = None
        bgm_volume = 0.3
        bgm_name = ""
        try:
            bgm_match = await bgm_mod.analyze_mood(f"{operator} {fallback_scene} {' '.join(captions)}")
            bgm_name = getattr(bgm_match, "mood_name", "")
            if bgm_match.file_path:
                bgm_path = str(bgm_match.file_path)
                bgm_volume = bgm_match.volume_ratio
                if getattr(bgm_match, "is_fallback", False):
                    quality_report.warn(
                        "BGM_FALLBACK",
                        f"未精确匹配到「{bgm_name or bgm_match.mood}」配乐，已使用兜底配乐",
                        {"mood": bgm_match.mood},
                    )
            else:
                quality_report.warn(
                    "BGM_MISSING",
                    f"未找到可用配乐素材（情绪：{bgm_name or bgm_match.mood}），成片无 BGM",
                    {"mood": bgm_match.mood},
                )
        except Exception as exc:
            log.warning("[visual_review] bgm failed: %s", exc)
            quality_report.warn("BGM_MISSING", "配乐匹配失败，成片无 BGM", {"error": str(exc)[:200]})

        if bgm_name:
            quality_report.metric("bgm_mood", bgm_name)

        mixed_path = final_path
        keep_ambience = bool(getattr(settings_mod.get_settings(), "keep_native_ambience", False))
        native_audio_clips = [
            k for k, v in (quality_report.metrics.get("clip_providers") or {}).items()
            if isinstance(v, dict) and v.get("native_audio")
        ]
        if keep_ambience and native_audio_clips:
            quality_report.metric("native_ambience", f"保留 {len(native_audio_clips)} 段模型原生环境声")
        if voiceover_path or bgm_path or sfx_items:
            try:
                mixed_out = os.path.join(output_dir, "mixed.mp4")
                mix_extra: dict[str, Any] = {}
                if keep_ambience and native_audio_clips:
                    mix_extra = {
                        "keep_original_audio": True,
                        "original_volume": float(settings_mod.get_settings().native_ambience_volume),
                    }
                await mixer_mod.mix_simple(
                    video_path=final_path,
                    output_path=mixed_out,
                    voiceover_path=voiceover_path,
                    bgm_path=bgm_path,
                    bgm_volume=bgm_volume,
                    sfx_items=sfx_items,
                    **mix_extra,
                )
                if not os.path.isfile(mixed_out) or not os.path.getsize(mixed_out):
                    raise RuntimeError("未生成混音文件")
                mixed_path = mixed_out
            except Exception as exc:
                if voiceover_path:
                    if work_dir:
                        raise RuntimeError("配音混合失败，已保留原成片，请重试") from exc
                    soundtrack["voice"] = "failed"
                    voiceover_path = None
                log.warning("[visual_review] mix failed: %s", exc)
                quality_report.warn("AUDIO_MIX_FAILED", "音轨混音失败，已保留原视频音轨", {"error": str(exc)[:200]})

        av_sync_report: AvSyncReport | None = None
        if mixed_path != final_path and voiceover_path:
            corrected_out = os.path.join(output_dir, "mixed_corrected.mp4")
            try:
                av_sync_report = av_sync_mod.check_and_correct_av_sync(
                    video_path=final_path,
                    voiceover_path=voiceover_path,
                    mixed_path=mixed_path,
                    corrected_output_path=corrected_out,
                )
                quality_report.metric("duration_sec", round(float(av_sync_report.final_sec or 0), 2))
                quality_report.metric("av_drift_sec", round(float(av_sync_report.drift_sec or 0), 2))
                if av_sync_report.correction_applied not in ("none", "no_voiceover"):
                    mixed_path = corrected_out
                    quality_report.warn(
                        "AV_DRIFT_RESCUED",
                        f"音画漂移 {av_sync_report.drift_sec:+.2f}s，已自动校准（{av_sync_report.correction_applied}）",
                        {"drift_sec": av_sync_report.drift_sec, "correction": av_sync_report.correction_applied},
                    )
                await self.notifier.send_text(
                    conversation_id, "音画同步：" + format_av_sync_summary(av_sync_report)
                )
            except AVDriftTooLargeError as drift_err:
                rescued_path = await self._attempt_av_rescue_guarded(
                    conversation_id,
                    mixed_path=mixed_path,
                    video_path=final_path,
                    voiceover_path=voiceover_path,
                    narration_text=narration_text,
                    drift_err=drift_err,
                    output_dir=output_dir,
                    voice_key=voice_key,
                    storyboard_id=(review.get("plan") or {}).get("plan_id")
                    or review.get("generation_session_id"),
                )
                if rescued_path:
                    mixed_path = rescued_path
                    quality_report.warn(
                        "AV_DRIFT_RESCUED",
                        f"音画漂移过大（{drift_err.report.drift_sec:+.2f}s），已通过自动救援修复",
                        {"drift_sec": drift_err.report.drift_sec},
                    )
                else:
                    await self.record_failure(
                        conversation_id,
                        stage="final",
                        exc=drift_err,
                        error_code="AV_DRIFT",
                        metadata=drift_err.report.model_dump(),
                    )
                    log.error("[端到端] 音画漂移过大，救援失败，不发成片: %s", drift_err)
                    drift_line = format_av_sync_summary(drift_err.report)
                    await self.notifier.send_text(conversation_id, "音画同步：" + drift_line)
                    await self.notifier.send_text(
                        conversation_id,
                        f"🔴 音画漂移过大且救援失败，不发成片\n{drift_line}\n"
                        f"建议：缩短旁白、拆段，或重新生成本条视频",
                    )
                    return None
            except Exception as av_err:
                log.warning("[端到端] av_sync 检查失败但不阻断: %s", av_err)
                quality_report.warn("AV_SYNC_CHECK_FAILED", "音画同步检查异常，已跳过自动校准", {"error": str(av_err)[:200]})

        captioned_path = mixed_path
        if narration_text and cfg_settings.enable_burn_captions:
            try:
                cap_out = os.path.join(output_dir, "captioned.mp4")
                caption_style = getattr(style, "caption_style", "military") or "military"
                word_ts = list(getattr(voiceover_result, "word_timestamps", None) or [])
                ts_src = str(getattr(voiceover_result, "timestamp_source", "") or "")
                caption_source = (
                    "whisper_timestamps"
                    if ts_src == "whisper"
                    else ("tts_timestamps" if word_ts else "")
                )

                # Priority 2: run Whisper alignment if synthesize_with_fallback didn't already attempt it
                if (
                    not word_ts
                    and ts_src != "none"
                    and voiceover_path
                    and os.path.isfile(voiceover_path)
                    and os.path.getsize(voiceover_path) > 512
                ):
                    try:
                        whisper_ts = await voiceover_mod.whisper_fallback_timestamps(voiceover_path)
                        if whisper_ts:
                            word_ts = list(whisper_ts)
                            caption_source = "whisper_timestamps"
                    except Exception as w_exc:
                        log.warning("[端到端] Whisper 对齐失败: %s", w_exc)

                if word_ts:
                    await captions_mod.burn_captions_from_word_timestamps(
                        video_path=mixed_path,
                        output_path=cap_out,
                        word_timestamps=word_ts,
                        chars_per_line=14,
                        style=caption_style,
                    )
                    cap_items = captions_mod.group_words_to_caption_items(word_ts, chars_per_line=14)
                    quality_report.metric("caption_count", len(cap_items))
                    quality_report.metric("caption_source", caption_source)
                else:
                    # Priority 3: char-weighted fallback from narration ONLY + explicit warning
                    voiceover_duration_sec = (
                        getattr(voiceover_result, "duration_ms", 0) / 1000.0
                        if voiceover_result
                        else 0.0
                    )
                    caption_duration_sec = (
                        (float(av_sync_report.final_sec) if av_sync_report and av_sync_report.final_sec else 0.0)
                        or effective_video_duration_sec
                        or voiceover_duration_sec
                        or plan_duration_sec
                    )
                    weighted_items = captions_mod.build_weighted_caption_items(
                        narration_text,
                        caption_duration_sec,
                        max_chars_per_line=14,
                    )
                    quality_report.warn(
                        "CAPTION_TIMESTAMPS_FALLBACK",
                        "TTS 与 Whisper 均未返回字级时间戳，已退回按字数加权分配字幕时间轴",
                        {"caption_count": len(weighted_items)},
                    )
                    if weighted_items:
                        await captions_mod.burn_captions(
                            video_path=mixed_path,
                            output_path=cap_out,
                            captions=weighted_items,
                            style=caption_style,
                        )
                        quality_report.metric("caption_count", len(weighted_items))
                        quality_report.metric("caption_source", "weighted_fallback")
                if not os.path.isfile(cap_out) or not os.path.getsize(cap_out):
                    raise RuntimeError("未生成字幕视频")
                captioned_path = cap_out
            except Exception as exc:
                if work_dir:
                    raise RuntimeError("字幕烧录失败，已保留原成片，请重试") from exc
                soundtrack["captions"] = "failed"
                log.warning("[visual_review] caption failed: %s", exc)
                quality_report.warn("CAPTION_BURN_FAILED", "字幕烧录失败，成片不含烧录字幕", {"error": str(exc)[:200]})
        else:
            log.info("[visual_review] empty narration or caption burn disabled")

        cover_path = None
        try:
            cover_out = os.path.join(output_dir, "cover.jpg")
            await cover_mod.generate_cover(captioned_path, cover_out, title=f"{operator}的故事", frame_sec=1.0)
            cover_path = cover_out
        except Exception as exc:
            log.warning("[visual_review] cover failed: %s", exc)
            quality_report.warn("COVER_FAILED", "封面生成失败", {"error": str(exc)[:200]})

        final_output = captioned_path
        try:
            comp_out = os.path.join(output_dir, "final_compressed.mp4")
            await editor_mod.compress(input_path=captioned_path, output_path=comp_out, preset="douyin")
            final_output = comp_out
        except Exception as exc:
            log.warning("[visual_review] compress failed: %s", exc)
            quality_report.warn("COMPRESS_FAILED", "成片压缩失败，已使用未压缩版本", {"error": str(exc)[:200]})

        # Measure final output loudness (EBU R128) for quality report metrics
        try:
            loud = await asyncio.to_thread(mixer_mod.measure_loudness, final_output)
            if "integrated_lufs" in loud:
                quality_report.metric("loudness_lufs", loud["integrated_lufs"])
            if "true_peak_db" in loud:
                quality_report.metric("true_peak_db", loud["true_peak_db"])
        except Exception as exc:
            log.debug("[visual_review] measure_loudness skipped: %s", exc)

        file_size_mb = os.path.getsize(final_output) / 1024 / 1024
        quality_report.metric("file_size_mb", round(file_size_mb, 2))
        q_score = None
        try:
            from layers.L7_optimization.quality_gate import format_quality_report, score_content

            q_score = await score_content(
                narration=narration_text,
                image_prompt=image_prompt,
                style_name=style_name,
                rhythm_density=rhythm_density,
                voice_key=voice_key,
            )
            await self.notifier.send_text(conversation_id, format_quality_report(q_score))
        except Exception as exc:
            log.warning("[visual_review] quality failed: %s", exc)

        vl_score = None
        try:
            from layers.L7_optimization.critic_engine import format_vl_critic_report, score_video_with_vl

            caption_sample = "\n".join(
                item.text if hasattr(item, "text") else str(item) for item in timed_captions[:3]
            )
            vl_score = await asyncio.to_thread(
                score_video_with_vl,
                final_output,
                narration=narration_text,
                style_name=style_name,
                caption_sample=caption_sample,
                frame_count=6,
                regen_attempt=0,
            )
            await self.notifier.send_text(conversation_id, format_vl_critic_report(vl_score))
        except Exception as exc:
            log.warning("[visual_review] vl score failed: %s", exc)

        op: dict[str, Any] = {}
        try:
            op_items = parse_json_array(chains.lobster_operation(scripts_text))
            if op_items:
                op = op_items[min(choice_idx - 1, len(op_items) - 1)]
        except Exception as exc:
            log.warning("[visual_review] operation copy failed: %s", exc)

        if work_dir:
            # Give each successful cut an independent URL. Clean up the intermediate files
            # when leaving recompose_final, including on failure.
            stem = os.path.join(review["output_dir"], f"cut_{uuid.uuid4().hex}")
            if os.path.dirname(final_output) == work_dir:
                os.replace(final_output, stem + ".mp4")
            else:
                shutil.copy2(final_output, stem + ".mp4")  # single clip, no postprocessing
            final_output = stem + ".mp4"
            if cover_path and os.path.isfile(cover_path):
                os.replace(cover_path, stem + ".jpg")
                cover_path = stem + ".jpg"
        await self.notifier.send_file(conversation_id, final_output, title=f"方案{choice_idx}.mp4")
        if cover_path and os.path.exists(cover_path):
            await self.notifier.send_file(conversation_id, cover_path, title=f"封面_{choice_idx}.jpg")

        title = op.get("title", "")
        tags = op.get("tags", vi_tags)
        video_id = ""
        try:
            q_total = (
                vl_score.total
                if vl_score is not None and getattr(vl_score, "valid", True)
                else (q_score.total if q_score is not None else None)
            )
            video_id = await record_video_output(
                conversation_id=self._session_chat_id or conversation_id,
                source=source_name,
                style_name=style_name,
                theme=current_theme or operator,
                title=title,
                narration=narration_text,
                tags=tags if isinstance(tags, list) else [],
                video_path=final_output,
                cover_path=cover_path,
                quality_score=q_total,
                plan_id=None,
            )
        except Exception as exc:
            log.warning("[visual_review] record failed: %s", exc)

        if title:
            await self.notifier.send_text(conversation_id, f"【标题】{title}")
        if tags:
            tag_str = " ".join(f"#{t}" for t in tags) if isinstance(tags, list) else str(tags)
            await self.notifier.send_text(conversation_id, f"【话题】{tag_str}")

        summary_parts = [f"视频生成完成（{file_size_mb:.1f}MB，{len(clip_paths)}/{total_clips} 段成功）"]
        if video_id:
            summary_parts.append(f"视频ID：{video_id}")
        if voiceover_path:
            summary_parts.append("已添加 AI 配音")
        if bgm_path:
            summary_parts.append(f"BGM: {bgm_name}")
        if cover_path:
            summary_parts.append("已生成封面")
        if q_score is not None:
            quality_report.metric("content_quality_score", round(float(q_score.total), 1))
        if vl_score is not None and getattr(vl_score, "valid", True):
            quality_report.metric("vl_critic_score", round(float(vl_score.total), 1))

        qr_dict = quality_report.to_dict()
        degrade_line = quality_report.format_summary_line()
        summary_msg = "。".join(summary_parts) + "。"
        if degrade_line:
            summary_msg += f"\n⚠️ {degrade_line}"
        await self.notifier.send_text(conversation_id, summary_msg)

        await self.persistence.update_storyboard_metadata(
            review.get("storyboard_id"),
            {"quality_report": qr_dict},
        )

        await self.state_store.pop_keys(
            conversation_id, "pending_visual_clip_review", "pending_visual_review"
        )
        # keep the clips and their takes so single shots can still be re-shot / swapped later
        review["composed_from"] = graph.composition(review)
        for kind in graph.SOUNDTRACK:
            review[f"composed_{kind}"] = soundtrack[kind]
        # The initial quote reserved post-production. Count it once when the cut exists.
        if review.get("project_hold") and not review.get("final_version"):
            review["spent_cny"] = round(float(review.get("spent_cny") or 0) + review["project_hold"]["postprod"], 4)
        review["final_version"] = video_id
        review.pop("legacy_final_stale", None)
        # A first cut may be delivered degraded. Explicit failed inputs remain retryable.
        review["final_stale"] = "failed" in soundtrack.values()
        await self.state_store.save(
            conversation_id,
            completed_review=review,
            last_video_path=final_output,
            last_title=title,
            last_tags=tags if isinstance(tags, list) else [],
            last_cover_path=cover_path,
            last_plan_id="",
            last_video_id=video_id,
            last_quality_report=qr_dict,
        )
        await selections.observe(selections.composed, conversation_id, review)
        await self._notify_video_ready(conversation_id)
        await self.persistence.update_storyboard_status(review.get("storyboard_id"), "completed")
        try:
            gs_id = (await self.state_store.get(conversation_id)).get(
                "generation_session_id"
            ) or review.get("generation_session_id")
            if gs_id:
                await self.persistence.update_generation_session(gs_id, status="completed")
                await self.persistence.emit_review_event(gs_id, stage="final", decision="completed")
                await self._send_final_score_prompt(conversation_id, gs_id)
        except Exception as exc:
            log.warning("[端到端] P8 mark session completed 失败（不阻断）: %s", exc)

        await self.notifier.emit_progress(
            conversation_id,
            "completed",
            100,
            "成片已完成",
            {"video_id": video_id, "video_path": final_output, "cover_path": cover_path},
        )
        return {
            "video_id": video_id,
            "video_path": final_output,
            "cover_path": cover_path,
            "title": title,
            "tags": tags if isinstance(tags, list) else [],
            "quality_report": qr_dict,
        }

    # ── Auto-run helper (batch / scheduled jobs) ─────────────────────────────

    async def run_auto_job(
        self,
        conversation_id: str,
        theme: str,
        *,
        style_name: str = DEFAULT_STYLE,
        choice_idx: int = 1,
        source: str = "auto",
        job_id: str | None = None,
        max_clip_retries: int = 2,
    ) -> dict[str, Any]:
        """Run an automated/worker job end-to-end without pausing for human clip review.

        Outbound notifications still go to ``conversation_id``, while state reads/writes
        are scoped to ``{conversation_id}#job:{job_tag}`` with empty character/skill and
        always cleaned up in ``finally`` (both on success and failure).
        """
        job_tag = (job_id or uuid.uuid4().hex[:12]).strip()[:32]
        prefix_limit = 128 - len("#job:") - len(job_tag)
        state_conv_id = f"{conversation_id[:prefix_limit]}#job:{job_tag}"

        scoped = GenerationOrchestrator(
            notifier=RoutedNotifier(self.notifier, conversation_id),
            state_store=self.state_store,
            persistence=self.persistence,
            session_chat_id=conversation_id,
        )
        try:
            await self.state_store.save(
                state_conv_id,
                style_name=style_name,
                character_key="",
                skill_id="",
            )
            await scoped.notifier.send_text(state_conv_id, f"自动任务启动（{source}）：{theme}")
            evaluation = await scoped.start_script(
                state_conv_id,
                "vertical",
                theme,
                style_name=style_name,
                vertical_key=style_name,
            )
            if not evaluation or not evaluation.get("plans"):
                raise RuntimeError("自动任务未获得可用方案")

            review = await scoped.prepare_storyboard(state_conv_id, choice=choice_idx)
            if not review:
                raise RuntimeError(f"自动任务准备分镜失败（choice={choice_idx}）")

            enriched_clips = review.get("enriched_clips") or []
            total_clips = int(review.get("total_clips", len(enriched_clips)))
            storyboard_id = review.get("storyboard_id")
            await scoped.notifier.send_text(
                state_conv_id,
                f"开始自动生成视频（{total_clips} 段，跳过人工逐段审核）...",
            )

            # Generate every clip sequentially with bounded retries, auto-locking each clip
            for idx in range(total_clips):
                last_exc: Exception | None = None
                for attempt in range(max(1, int(max_clip_retries)) + 1):
                    try:
                        await scoped.generate_next_clip(state_conv_id, review, start_index=idx)
                        if review["enriched_clips"][idx]["status"] == ClipStatus.PENDING.value:
                            # Stopped by the project budget: nothing was shot, and trying again changes nothing.
                            last_exc = last_exc or RuntimeError("剩余项目预算不够生成这一段，自动任务已停止")
                            break
                        last_exc = None
                        break
                    except Exception as exc:
                        last_exc = exc
                        log.warning(
                            "[auto_job] clip %d/%d failed (attempt %d): %s",
                            idx + 1,
                            total_clips,
                            attempt + 1,
                            exc,
                        )
                        if isinstance(exc, ProviderTaskFailedError) and not exc.transient:
                            break
                if last_exc is not None:
                    raise last_exc

                st_after = await self.state_store.get(state_conv_id)
                review = st_after.payload.get("pending_visual_clip_review") or review
                cur_clip = review["enriched_clips"][idx]
                cur_clip["status"] = ClipStatus.LOCKED.value
                cur_clip["locked_at"] = datetime.now().isoformat(timespec="seconds")
                cur_path = review.get("current_clip_path") or ""

                if idx + 1 < total_clips:
                    try:
                        tail_out = os.path.join(review["output_dir"], f"tail_{cur_clip['clip_no']:02d}.png")
                        if cur_path:
                            i2v_mod.extract_last_frame(cur_path, tail_out)
                            review["prev_tail_frame"] = tail_out
                    except Exception as exc:
                        review["prev_tail_frame"] = None
                        qr = QualityReport.from_dict(review.get("quality_report"))
                        qr.warn(
                            "TAIL_FRAME_FAILED",
                            f"自动任务第 {cur_clip['clip_no']} 段抽尾帧失败，下一段将重新文生图首帧",
                            {"clip_no": cur_clip["clip_no"], "error": str(exc)[:200]},
                        )
                        review["quality_report"] = qr.to_dict()

                await scoped.persistence.update_clip_state(
                    storyboard_id,
                    clip_no=int(cur_clip["clip_no"]),
                    clip_id=cur_clip.get("clip_id"),
                    status=ClipStatus.LOCKED.value,
                    tail_frame_url=review.get("prev_tail_frame") or "",
                )
                await self.state_store.save(state_conv_id, pending_visual_clip_review=review)

            final_res = await scoped.finalize(state_conv_id, review) or {}
            state = await self.state_store.get(state_conv_id)
            return {
                "theme": theme,
                "style_name": style_name,
                "choice_idx": choice_idx,
                "source": source,
                "state_conversation_id": state_conv_id,
                "last_video_id": final_res.get("video_id") or state.get("last_video_id", ""),
                "video_path": final_res.get("video_path") or state.get("last_video_path", ""),
                "quality_report": final_res.get("quality_report") or state.get("last_quality_report"),
            }
        finally:
            await self.state_store.delete(state_conv_id)
