"""Round 0 characterization (golden) tests for the 3 core Feishu generation flows.

These tests lock the exact outbound message sequences (text / long / file)
before refactoring api/webhooks.py into services/generation/.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import BigInteger, create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import api.webhooks as webhooks
import core.dreaming_scheduler as dreaming_scheduler
import core.scheduler as scheduler_mod
import db.connection as db_conn
import integrations.feishu as feishu
import layers.L2_creative.chains as chains_mod
import layers.L2_creative.character_manager as char_mgr
import layers.L2_creative.generation_session as gs_mod
import layers.L2_creative.hook_engine as hook_mod
import layers.L2_creative.prompt_director.anchors as anchors_mod
import layers.L2_creative.rating_service as rating_mod
import layers.L2_creative.rhythm_engine as rhythm_mod
import layers.L3_visual.image_to_video as i2v_mod
import layers.L4_audio.bgm as bgm_mod
import layers.L4_audio.mixer as mixer_mod
import layers.L4_audio.sfx as sfx_mod
import layers.L4_audio.voiceover as voiceover_mod
import layers.L5_postprod.av_sync as av_sync_mod
import layers.L5_postprod.cover as cover_mod
import layers.L5_postprod.editor as editor_mod
import layers.L5_postprod.rhythm_editor as rhythm_editor_mod
import layers.L7_optimization.critic_engine as critic_mod
import layers.L7_optimization.quality_gate as quality_mod
from db.models import Base
from layers.L2_creative.hook_engine import HookResult, HookVariant
from layers.L2_creative.prompt_director.anchors import StoryAnchors
from layers.L2_creative.rhythm_engine import AttentionPoint, RhythmPlan
from layers.L3_visual.providers.base import VideoResult
from layers.L4_audio.bgm import BGMMatch
from layers.L4_audio.sfx import SFXPlan
from layers.L5_postprod.av_sync import AvSyncReport
from layers.L5_postprod.rhythm_editor import RhythmEditResult
from layers.L7_optimization.critic_engine import VLCriticScore
from layers.L7_optimization.quality_gate import QualityScore


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type, _compiler, **_kwargs):
    return "JSON"


@compiles(BigInteger, "sqlite")
def _compile_bigint_sqlite(_type, _compiler, **_kwargs):
    return "INTEGER"


def _make_sqlite_session_factory():
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    sync_factory = sessionmaker(engine, expire_on_commit=False)

    class _AsyncSessionWrapper:
        def __init__(self):
            self._session = sync_factory()

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            self._session.close()
            return False

        async def execute(self, statement):
            return self._session.execute(statement)

        async def get(self, entity, ident):
            return self._session.get(entity, ident)

        async def flush(self):
            self._session.flush()

        async def refresh(self, obj):
            self._session.refresh(obj)

        async def commit(self):
            self._session.commit()

        async def rollback(self):
            self._session.rollback()

        def add(self, obj):
            self._session.add(obj)

        def delete(self, obj):
            self._session.delete(obj)

    class _Factory:
        bind = engine

        def __call__(self):
            return _AsyncSessionWrapper()

    return _Factory()


@dataclass
class _DummyTTSResult:
    audio_path: Path
    duration_ms: int = 9800


def _patch_if_present(monkeypatch: pytest.MonkeyPatch, module: Any, attr: str, value: Any) -> None:
    if hasattr(module, attr):
        monkeypatch.setattr(module, attr, value)


def _normalize_text(text: str, output_root: Path) -> str:
    s = text.replace(str(output_root), "<OUTPUT_ROOT>")
    s = re.sub(r"<OUTPUT_ROOT>[^\n]*", lambda m: m.group().replace("\\", "/"), s)
    s = re.sub(r"job_\d+(?:_[0-9a-f]{8})?", "job_<TS>", s)
    s = re.sub(r"视频ID：[A-F0-9]{10}", "视频ID：<VIDEO_ID>", s)
    return s


def _feishu_text_payload(chat_id: str, text: str) -> dict[str, Any]:
    return {
        "event": {
            "message": {
                "message_type": "text",
                "chat_id": chat_id,
                "content": json.dumps({"text": text}, ensure_ascii=False),
            }
        }
    }


def _sample_evaluation() -> dict[str, Any]:
    return {
        "plans": [
            {
                "script_index": 1,
                "angle": "AI视频爆发真相",
                "total_duration_sec": 10,
                "quality": "standard",
                "quality_reason": "图文解说",
                "clips": [
                    {
                        "clip_no": 1,
                        "duration_sec": 5,
                        "scene_summary": "深夜城市霓虹屏幕闪烁",
                        "narration_segment": "AI视频正在彻底改变创作方式。",
                        "reason": "强开场",
                    },
                    {
                        "clip_no": 2,
                        "duration_sec": 5,
                        "scene_summary": "创作者在工作室剪辑画面",
                        "narration_segment": "普通人也能做出电影级短片。",
                        "reason": "收束观点",
                    },
                ],
            }
        ]
    }


@pytest.fixture
def golden_harness(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # pinned to the legacy Kling path this test was written for (the defaults moved to Kling 3.0 / Image 3.0)
    from config.settings import get_settings as _gs
    monkeypatch.setattr(_gs(), "visual_video_provider", "kling")
    monkeypatch.setattr(_gs(), "visual_image_provider", "kling")
    output_root = tmp_path / "output"
    output_root.mkdir(parents=True, exist_ok=True)

    # Reset any module-level globals/stores if present
    if hasattr(webhooks, "_session_store"):
        webhooks._session_store.clear()
    _patch_if_present(monkeypatch, webhooks, "_current_style", "hot_news_commentary")
    _patch_if_present(monkeypatch, webhooks, "_current_character", "")
    _patch_if_present(monkeypatch, webhooks, "_current_skill", "")

    # In-memory SQLite DB so DB operations (GenerationSession, VideoRecord, Storyboard, Clip, State) work offline
    session_factory = _make_sqlite_session_factory()
    monkeypatch.setattr(db_conn, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(gs_mod, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(rating_mod, "get_session_factory", lambda: session_factory)

    # Deterministic settings pointing output_dir to tmp_path
    from config.settings import Settings

    test_settings = Settings(
        output_dir=output_root,
        enable_burn_captions=False,
        use_legacy_av_pipeline=False,
        auto_cast=False,  # recorded messages predate per-video casting
    )
    import config.settings as settings_mod

    monkeypatch.setattr(settings_mod, "get_settings", lambda: test_settings)
    _patch_if_present(monkeypatch, webhooks, "get_settings", lambda: test_settings)

    # Record outbound Feishu messages
    outbound: list[dict[str, Any]] = []

    async def _rec_send_text(chat_id: str, text: str) -> None:
        outbound.append({"kind": "text", "chat_id": chat_id, "text": _normalize_text(text, output_root)})

    async def _rec_send_long(chat_id: str, text: str, chunk: int = 3000) -> None:
        outbound.append({"kind": "long", "chat_id": chat_id, "text": _normalize_text(text, output_root)})

    async def _rec_send_file(
        chat_id: str,
        file_path: str,
        title: str = "video.mp4",
        caption: str = "",
    ) -> None:
        outbound.append(
            {
                "kind": "file",
                "chat_id": chat_id,
                "title": title,
                "caption": _normalize_text(caption, output_root),
            }
        )

    monkeypatch.setattr(feishu, "send_text", _rec_send_text)
    monkeypatch.setattr(feishu, "send_long", _rec_send_long)
    monkeypatch.setattr(feishu, "send_file", _rec_send_file)
    _patch_if_present(monkeypatch, webhooks, "send_text", _rec_send_text)
    _patch_if_present(monkeypatch, webhooks, "send_long", _rec_send_long)
    _patch_if_present(monkeypatch, webhooks, "send_file", _rec_send_file)

    # Mock scheduler runtime_set (Redis)
    async def _noop_runtime_set(key: str, value: str, ttl: int = 0) -> None:
        return None

    monkeypatch.setattr(scheduler_mod, "runtime_set", _noop_runtime_set)

    # Mock character auto-resolution to deterministic None (no external ref images)
    monkeypatch.setattr(char_mgr, "resolve_operator_to_character", lambda op, style_name="": None)
    _patch_if_present(monkeypatch, webhooks, "resolve_operator_to_character", lambda op, style_name="": None)

    # Mock LLM chains
    async def _fake_lobster_vertical(theme: str, style, vertical_key: str) -> str:
        return f"解说稿草稿：{theme}"

    def _fake_lobster_review(scripts: str, style) -> str:
        return f"审核通过解说稿：{scripts}"

    async def _fake_lobster_evaluate(review: str) -> dict[str, Any]:
        return _sample_evaluation()

    async def _fake_lobster_visual(selected: str, style, character=None) -> str:
        return json.dumps(
            {
                "shots": [
                    {
                        "shot_no": 1,
                        "image_prompt": "night neon city skyline glowing reflections",
                        "kling_prompt": "slow cinematic push in on glowing night skyline",
                        "camera_control": {"type": "push_in", "config": {"horizontal": 0, "vertical": 0, "zoom": 5}},
                    },
                    {
                        "shot_no": 2,
                        "image_prompt": "creator working in moody studio with soft blue light",
                        "kling_prompt": "gentle pan right across studio desk",
                        "camera_control": {"type": "pan_right", "config": {"horizontal": 4, "vertical": 0, "zoom": 0}},
                    },
                ],
                "captions": ["AI视频爆发", "普通人也能拍大片"],
                "tags": ["AI视频", "短视频"],
            },
            ensure_ascii=False,
        )

    def _fake_lobster_operation(scripts_text: str) -> str:
        return json.dumps(
            [{"title": "AI视频爆发背后的真相", "tags": ["AI视频", "科技热点"]}],
            ensure_ascii=False,
        )

    monkeypatch.setattr(chains_mod, "lobster_vertical", _fake_lobster_vertical)
    monkeypatch.setattr(chains_mod, "lobster_review", _fake_lobster_review)
    from layers.L2_creative import script_craft as _craft

    async def _fake_edit_scripts(scripts: str, theme: str, facts: str = "") -> str:
        return _fake_lobster_review(scripts, None)  # the editor pass replaced the review step

    monkeypatch.setattr(_craft, "edit_scripts", _fake_edit_scripts)
    monkeypatch.setattr(chains_mod, "lobster_evaluate", _fake_lobster_evaluate)
    monkeypatch.setattr(chains_mod, "lobster_visual", _fake_lobster_visual)
    monkeypatch.setattr(chains_mod, "lobster_operation", _fake_lobster_operation)

    # Mock Hook / Rhythm / Anchors
    async def _fake_hooks(narration: str, style_name: str, n: int = 3) -> HookResult:
        return HookResult(
            variants=[
                HookVariant("data", "数据冲击型", "3秒看懂AI视频为什么突然爆发", "数字开场"),
            ],
            recommended="data",
        )

    monkeypatch.setattr(hook_mod, "generate_hook_variants", _fake_hooks)

    async def _fake_rhythm(narration: str, total_sec: float, style_name: str) -> RhythmPlan:
        return RhythmPlan(
            total_duration_sec=total_sec,
            attention_points=[AttentionPoint(3.0, "cut", 4, "镜头切换", "")],
            density_score=2.0,
        )

    monkeypatch.setattr(rhythm_mod, "annotate_rhythm", _fake_rhythm)

    async def _fake_anchors(*args, **kwargs) -> StoryAnchors:
        return StoryAnchors()

    monkeypatch.setattr(anchors_mod, "extract_anchors_from_first_clip", _fake_anchors)
    _patch_if_present(monkeypatch, webhooks, "extract_anchors_from_first_clip", _fake_anchors)

    # Mock visual generation & ffmpeg helpers
    generate_clip_calls: list[dict[str, Any]] = []

    async def _fake_generate_clip(
        *,
        image_prompt: str,
        kling_prompt: str,
        output_path: str,
        style,
        duration_sec: int = 5,
        quality: str = "standard",
        character_ref_path: str | None = None,
        first_frame_path: str | None = None,
        camera_control: dict | None = None,
        storyboard_id: str | None = None,
        clip_no: int | None = None,
        single_video: bool = False,
    ) -> VideoResult:
        generate_clip_calls.append(
            {
                "clip_no": clip_no,
                "image_prompt": image_prompt,
                "kling_prompt": kling_prompt,
                "duration_sec": duration_sec,
                "first_frame_path": first_frame_path,
                "output_path": output_path,
            }
        )
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        Path(output_path).write_bytes(b"fake-mp4-data" * 100)
        return VideoResult(
            url=f"https://mock.kling/{os.path.basename(output_path)}",
            local_path=output_path,
            duration_sec=float(duration_sec),
            model="kling-v2-5-turbo",
        )

    def _fake_extract_last_frame(video_path: str, output_path: str) -> str:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        Path(output_path).write_bytes(b"fake-png-tail")
        return output_path

    def _fake_concat_clips(clip_paths: list[str], output_path: str) -> str:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        Path(output_path).write_bytes(b"fake-concat-mp4" * 200)
        return output_path

    monkeypatch.setattr(i2v_mod, "generate_clip", _fake_generate_clip)
    monkeypatch.setattr(i2v_mod, "extract_last_frame", _fake_extract_last_frame)
    monkeypatch.setattr(i2v_mod, "concat_clips", _fake_concat_clips)
    _patch_if_present(monkeypatch, webhooks, "concat_clips", _fake_concat_clips)

    # Mock audio & post-production
    async def _fake_tts(text: str, output_path: str, voice: str = "narrator_male", **kwargs):
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        Path(output_path).write_bytes(b"fake-mp3")
        return _DummyTTSResult(audio_path=Path(output_path), duration_ms=9800)

    monkeypatch.setattr(voiceover_mod, "synthesize_with_fallback", _fake_tts)
    _patch_if_present(monkeypatch, webhooks, "tts_synthesize", _fake_tts)

    async def _fake_sfx(scene: str, video_duration_sec: float = 10) -> SFXPlan:
        return SFXPlan(scene_desc=scene, items=[])

    monkeypatch.setattr(sfx_mod, "analyze_scene_sfx", _fake_sfx)
    _patch_if_present(monkeypatch, webhooks, "analyze_scene_sfx", _fake_sfx)

    async def _fake_bgm(script_text: str) -> BGMMatch:
        bgm_file = tmp_path / "bgm.mp3"
        bgm_file.write_bytes(b"fake-bgm")
        return BGMMatch(
            mood="cyberpunk",
            mood_name="赛博/科技",
            file_path=bgm_file,
            confidence=0.9,
            reason="科技感",
            volume_ratio=0.25,
        )

    monkeypatch.setattr(bgm_mod, "analyze_mood", _fake_bgm)
    _patch_if_present(monkeypatch, webhooks, "analyze_mood", _fake_bgm)

    async def _fake_mix(video_path: str, output_path: str, **kwargs) -> str:
        Path(output_path).write_bytes(b"fake-mixed-mp4" * 200)
        return output_path

    monkeypatch.setattr(mixer_mod, "mix_simple", _fake_mix)
    _patch_if_present(monkeypatch, webhooks, "mix_simple", _fake_mix)

    def _fake_av_sync(video_path, voiceover_path, mixed_path, corrected_output_path) -> AvSyncReport:
        return AvSyncReport(
            video_sec=10.0,
            voiceover_sec=9.8,
            final_sec=10.0,
            drift_sec=-0.2,
            severity="pass",
            correction_applied="none",
        )

    monkeypatch.setattr(av_sync_mod, "check_and_correct_av_sync", _fake_av_sync)
    _patch_if_present(monkeypatch, webhooks, "check_and_correct_av_sync", _fake_av_sync)

    async def _fake_cover(video_path: str, output_path: str, title: str = "", frame_sec: float = 1.0) -> str:
        Path(output_path).write_bytes(b"fake-cover-jpg")
        return output_path

    monkeypatch.setattr(cover_mod, "generate_cover", _fake_cover)
    _patch_if_present(monkeypatch, webhooks, "generate_cover", _fake_cover)

    async def _fake_compress(input_path: str, output_path: str, preset: str = "douyin") -> str:
        Path(output_path).write_bytes(b"fake-compressed-mp4" * 200)
        return output_path

    monkeypatch.setattr(editor_mod, "compress", _fake_compress)
    _patch_if_present(monkeypatch, webhooks, "compress", _fake_compress)

    async def _fake_apply_rhythm(input_path: str, output_path: str, rhythm_plan) -> RhythmEditResult:
        return RhythmEditResult(output_path=input_path, sfx_cues=[])

    monkeypatch.setattr(rhythm_editor_mod, "apply_rhythm", _fake_apply_rhythm)

    async def _fake_quality(**kwargs) -> QualityScore:
        return QualityScore(
            total=86.0,
            passed=True,
            dimensions={"hook_score": 88, "content_score": 85, "structure_score": 85, "visual_score": 86, "viral_score": 86},
            issues=[],
            suggestions=[],
        )

    monkeypatch.setattr(quality_mod, "score_content", _fake_quality)

    def _fake_vl_critic(video_path: str, **kwargs) -> VLCriticScore:
        return VLCriticScore(
            total=84.0,
            passed=True,
            dimensions={"visual_realism": 84, "shot_diversity": 85},
            issues=[],
            suggestions=[],
            should_regenerate=False,
            frames_analyzed=6,
        )

    monkeypatch.setattr(critic_mod, "score_video_with_vl", _fake_vl_critic)

    # Mock long-term memory file append so tests never mutate config/LONG_TERM_MEMORY.md
    memory_calls: list[Any] = []
    monkeypatch.setattr(dreaming_scheduler, "append_approved_memory", lambda proposal, path=None: memory_calls.append(proposal))

    app = FastAPI()
    app.include_router(webhooks.router)

    async def send_user_message(chat_id: str, text: str) -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post("/webhook/feishu", json=_feishu_text_payload(chat_id, text))
            assert resp.status_code == 200
            assert resp.json() == {"ok": True}

    return {
        "send": send_user_message,
        "outbound": outbound,
        "generate_clip_calls": generate_clip_calls,
        "memory_calls": memory_calls,
        "session_factory": session_factory,
        "output_root": output_root,
    }


def _expected_script_and_confirm_prefix(chat_id: str) -> list[dict[str, Any]]:
    return [
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": "「热搜解说」模式启动，主题：AI视频新趋势...",
        },
        {
            "kind": "long",
            "chat_id": chat_id,
            "text": "解说稿审核完成：\n审核通过解说稿：解说稿草稿：AI视频新趋势",
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": chains_mod.format_evaluation(_sample_evaluation())[0],
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": "确认方案1（AI视频爆发真相，10秒），开始生成...",
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": hook_mod.format_hook_variants(
                HookResult(
                    variants=[HookVariant("data", "数据冲击型", "3秒看懂AI视频为什么突然爆发", "数字开场")],
                    recommended="data",
                )
            ),
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": (
                "📐 P3 时长规划（先估 TTS 再选视频档）：\n"
                "  clip 1: 15 字 → 估 TTS 2.00s → 选 5s 视频\n"
                "  clip 2: 13 字 → 估 TTS 1.73s → 选 5s 视频"
            ),
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": "开始生成视频（2 段，预计 3-10 分钟）...",
        },
        {
            "kind": "file",
            "chat_id": chat_id,
            "title": "clip_01_preview.mp4",
            "caption": (
                "片段 1/2 已生成（🔒 锁定 0 / ⏳ 待审 2）\n"
                "━━━━━━━━━━━━━━\n"
                "📝 旁白（15 字）：AI视频正在彻底改变创作方式。\n"
                "⏱️ 视频 5s / 估 TTS 2.00s\n"
                "💰 本段 ¥0.60 / 累计 ¥0.60\n"
                "━━━━━━━━━━━━━━\n"
                "回复：1.继续\n"
                "或：2.重新生成: 你的改动意见（如 '人物近 + 不要文字'）\n"
                "或：3.取消"
            ),
        },
    ]


def _expected_clip2_preview(chat_id: str) -> dict[str, Any]:
    return {
        "kind": "file",
        "chat_id": chat_id,
        "title": "clip_02_preview.mp4",
        "caption": (
            "片段 2/2 已生成（🔒 锁定 1 / ⏳ 待审 1）\n"
            "━━━━━━━━━━━━━━\n"
            "📝 旁白（13 字）：普通人也能做出电影级短片。\n"
            "⏱️ 视频 5s / 估 TTS 1.73s\n"
            "💰 本段 ¥0.60 / 累计 ¥1.20\n"
            "━━━━━━━━━━━━━━\n"
            "回复：1.继续\n"
            "或：2.重新生成: 你的改动意见（如 '人物近 + 不要文字'）\n"
            "或：3.取消"
        ),
    }


def _expected_finalize_tail(chat_id: str) -> list[dict[str, Any]]:
    q_score = QualityScore(
        total=86.0,
        passed=True,
        dimensions={"hook_score": 88, "content_score": 85, "structure_score": 85, "visual_score": 86, "viral_score": 86},
        issues=[],
        suggestions=[],
    )
    vl_score = VLCriticScore(
        total=84.0,
        passed=True,
        dimensions={"visual_realism": 84, "shot_diversity": 85},
        issues=[],
        suggestions=[],
        should_regenerate=False,
        frames_analyzed=6,
    )
    return [
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": "视觉片段已全部确认，开始配音、字幕和最终成片...",
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": "音画同步：✅ 视频 10.00s / 配音 9.80s / 漂移 -0.20s (pass)",
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": quality_mod.format_quality_report(q_score),
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": critic_mod.format_vl_critic_report(vl_score),
        },
        {
            "kind": "file",
            "chat_id": chat_id,
            "title": "方案1.mp4",
            "caption": "",
        },
        {
            "kind": "file",
            "chat_id": chat_id,
            "title": "封面_1.jpg",
            "caption": "",
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": "【标题】AI视频爆发背后的真相",
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": "【话题】#AI视频 #科技热点",
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": (
                "视频生成完成（0.0MB，2/2 段成功）。视频ID：<VIDEO_ID>。已添加 AI 配音。BGM: 赛博/科技。已生成封面。\n"
                "⚠️ 本次成片有 1 项降级：TRANSITION_FALLBACK（转场拼接失败（fade），已退回硬切拼接）"
            ),
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": (
                "📹 视频已就绪\n\n"
                "标题：AI视频爆发背后的真相\n"
                "标签：#AI视频 #科技热点\n"
                "视频：<OUTPUT_ROOT>/job_<TS>/final_compressed.mp4\n"
                "封面：<OUTPUT_ROOT>/job_<TS>/cover.jpg\n\n"
                "请手动发布到各平台。"
            ),
        },
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": (
                "视频已完成。请给本次效果打 1-10 分（10 最好）："
                "\n - 直接回数字（如 `8`）"
                "\n - 或 `评分 8`"
                "\n - >=6 分自动写入偏好库，下次类似生成会参考"
            ),
        },
    ]


@pytest.mark.asyncio
async def test_golden_flow_happy_path_to_final_video(golden_harness):
    """Flow 1: 解说 <话题> -> 确认 1 -> 每段回复继续 -> 发出成片.

    Note: In current api/webhooks.py, bare digits 1..30 are intercepted by
    _handle_light_command (topic_select) before pending_visual_clip_review,
    so the Feishu HTTP webhook requires '1.继续' (matching the prompt text).
    Bare '1' is verified directly on _handle_visual_clip_review below.
    """
    chat_id = "chat_golden_happy"
    send = golden_harness["send"]

    await send(chat_id, "解说 AI视频新趋势")
    await send(chat_id, "确认 1")
    await send(chat_id, "1.继续")
    await send(chat_id, "1.继续")

    expected = (
        _expected_script_and_confirm_prefix(chat_id)
        + [_expected_clip2_preview(chat_id)]
        + _expected_finalize_tail(chat_id)
    )
    assert golden_harness["outbound"] == expected
    assert len(golden_harness["generate_clip_calls"]) == 2
    assert golden_harness["generate_clip_calls"][0]["clip_no"] == 1
    assert golden_harness["generate_clip_calls"][1]["clip_no"] == 2
    # Round 1 Step 6: default first_frame_strategy="auto" starts fresh T2I when scene changes
    # ("深夜城市霓虹屏幕闪烁" -> "创作者在工作室剪辑画面") instead of chaining the previous tail frame.
    assert golden_harness["generate_clip_calls"][1]["first_frame_path"] is None


@pytest.mark.asyncio
async def test_golden_flow_regenerate_clip_with_note(golden_harness):
    """Flow 2: 中途回复 '2 重新生成: 更近景' 后再继续完成成片."""
    chat_id = "chat_golden_regen"
    send = golden_harness["send"]

    await send(chat_id, "解说 AI视频新趋势")
    await send(chat_id, "确认 1")
    await send(chat_id, "1.继续")
    await send(chat_id, "2 重新生成: 更近景")
    await send(chat_id, "1.继续")

    expected = (
        _expected_script_and_confirm_prefix(chat_id)
        + [_expected_clip2_preview(chat_id)]
        + [_expected_clip2_preview(chat_id)]
        + _expected_finalize_tail(chat_id)
    )
    assert golden_harness["outbound"] == expected
    assert len(golden_harness["generate_clip_calls"]) == 3
    regen_call = golden_harness["generate_clip_calls"][2]
    assert regen_call["clip_no"] == 2
    assert "user revision: 更近景" in regen_call["image_prompt"]
    assert "user revision: 更近景" in regen_call["kling_prompt"]


@pytest.mark.asyncio
async def test_golden_flow_cancel_midway(golden_harness):
    """Flow 3: 中途回复 '3.取消' 取消."""
    chat_id = "chat_golden_cancel"
    send = golden_harness["send"]

    await send(chat_id, "解说 AI视频新趋势")
    await send(chat_id, "确认 1")
    await send(chat_id, "3.取消")

    expected = _expected_script_and_confirm_prefix(chat_id) + [
        {
            "kind": "text",
            "chat_id": chat_id,
            "text": "已取消这条视频的后续生成，并记录你的操作偏好。",
        }
    ]
    assert golden_harness["outbound"] == expected
    assert len(golden_harness["generate_clip_calls"]) == 1


@pytest.mark.asyncio
async def test_golden_review_handler_accepts_bare_1_and_3(golden_harness):
    """Direct review-handler golden check for bare '1' and '3' commands."""
    chat_id_ok = "chat_golden_bare_1"
    send = golden_harness["send"]

    await send(chat_id_ok, "解说 AI视频新趋势")
    await send(chat_id_ok, "确认 1")
    assert await webhooks._handle_visual_clip_review(chat_id_ok, "1") is True
    assert await webhooks._handle_visual_clip_review(chat_id_ok, "1") is True

    expected_ok = (
        _expected_script_and_confirm_prefix(chat_id_ok)
        + [_expected_clip2_preview(chat_id_ok)]
        + _expected_finalize_tail(chat_id_ok)
    )
    assert golden_harness["outbound"] == expected_ok

    golden_harness["outbound"].clear()
    chat_id_cancel = "chat_golden_bare_3"
    await send(chat_id_cancel, "解说 AI视频新趋势")
    await send(chat_id_cancel, "确认 1")
    assert await webhooks._handle_visual_clip_review(chat_id_cancel, "3") is True

    expected_cancel = _expected_script_and_confirm_prefix(chat_id_cancel) + [
        {
            "kind": "text",
            "chat_id": chat_id_cancel,
            "text": "已取消这条视频的后续生成，并记录你的操作偏好。",
        }
    ]
    assert golden_harness["outbound"] == expected_cancel
