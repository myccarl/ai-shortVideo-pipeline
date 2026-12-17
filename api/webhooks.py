"""Feishu webhook adapter layer.

Parses incoming Feishu events, routes lightweight operational commands,
and delegates all video generation orchestration to `GenerationOrchestrator`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import shutil
import tempfile
import uuid

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse

from api import feishu_ops
from api.feishu_ops import parse_metrics_payload as _parse_metrics_payload  # noqa: F401
from config.settings import get_settings
from integrations.feishu import download_file
from layers.L2_creative.character_manager import get_character, list_characters
from layers.L2_creative.creative_skills import (
    format_creative_skills_for_feishu,
    get_creative_skill,
)
from layers.L2_creative.rating_service import parse_score_reply
from layers.L2_creative.style_engine import StyleTemplate, get_template, list_template_names

# Backward-compatible re-exports checked by existing phase2/sprint3 tests
from layers.L4_audio.bgm import analyze_mood  # noqa: F401
from layers.L4_audio.mixer import mix_simple  # noqa: F401
from layers.L4_audio.sfx import analyze_scene_sfx  # noqa: F401
from layers.L4_audio.voiceover import synthesize_with_fallback as tts_synthesize  # noqa: F401
from layers.L5_postprod.captions import burn_captions  # noqa: F401
from layers.L5_postprod.cover import generate_cover  # noqa: F401
from layers.L5_postprod.editor import compress  # noqa: F401
from layers.L5_postprod.multi_ratio import generate_all_ratios  # noqa: F401
from services.generation.gate import Ticket, get_generation_queue
from services.generation.notifier import FeishuNotifier, Notifier
from services.generation.orchestrator import (
    GenerationOrchestrator,
    build_timed_captions_from_plan as _build_timed_captions_from_plan,  # noqa: F401
    build_timed_captions_from_text as _build_timed_captions_from_text,  # noqa: F401
    normalize_camera_control as _normalize_camera_control,  # noqa: F401
    parse_visual_review_command as _parse_visual_review_command,  # noqa: F401
    rebuild_timed_captions_from_narration as _rebuild_timed_captions_from_narration,  # noqa: F401
    safe_visual_prompt as _safe_visual_prompt,  # noqa: F401
    shot_map_from_visual as _shot_map_from_visual,  # noqa: F401
    shot_template_map as _shot_template_map,  # noqa: F401
    split_caption_text as _split_caption_text,  # noqa: F401
)
from services.generation.state import ConversationStateStore, get_state_store

log = logging.getLogger(__name__)

router = APIRouter(prefix="/webhook", tags=["webhook"])
_queue = get_generation_queue()


def _chat_key(cid: str) -> str:
    return f"feishu:{cid}"


def _queue_ticket(cid: str, label: str = "") -> Ticket:
    """Reserve the chat's place in the shared generation queue (one run per chat)."""
    return _queue.claim(_chat_key(cid), label=label[:60])


def _wait_notice(cid: str):
    """Tell the chat it is queued, if its run has to wait for a slot."""

    async def notice(st: dict) -> None:
        await _notifier.send_text(cid, f"现在生成的人多，已排队（前面还有 {st.get('ahead', 0)} 个在等），轮到时自动开始")

    return notice
_notifier: Notifier = FeishuNotifier()
_state_store: ConversationStateStore = get_state_store()

HELP_TEXT = """指令说明：

【快速生成】
  解说 <热搜话题>    → 自动写解说稿 + 生成视频
  科普 <知识主题>    → 查资料 + 写科普稿 + 生成视频
  故事 <情感主题>    → 写情感故事 + 配氛围画面
  奇闻 <猎奇话题>    → 写猎奇文案 + 悬疑画面
  观点 <社会话题>    → 写观点输出 + 生成视频

【通用创作】
  任务 <主题>        → 用当前风格生成5条解说稿方案

【改编模式】
  改编 <B站链接>     → 多帧理解视频内容 → VLM 改编（推荐）
  改编 <本地路径>    → 服务器本地视频文件 → VLM 改编
  （直接上传视频到聊天）→ 自动识别并 VLM 改编
  模仿 <文字或链接>  → 参考爆款结构改编
  爆改 <链接或文字>  → 基于原内容深度二创（不是换皮）
  改写 <原文>        → 真正的内容改写（换角度重写）

【热搜联动】
  热搜               → 展示最新热搜
  热门               → AI 推荐 Top 5 选题
  热搜 3             → 直接用第3条热搜生成解说视频
  刷新热搜           → 强制刷新热搜数据
  批量 5             → 批量入队生成 5 条热门解说视频
  定时 3             → 每日自动产出 3 条视频
  定时关             → 关闭每日自动产出
  触发定时           → 立即执行一次每日自动产出
  数据 <视频ID> ...   → 手动录入播放/完播/互动数据
  （直接发创作者后台导出的作品数据 .xlsx/.csv → 自动批量导入）
  爆了 <视频ID>      → 自动裂变 5 条变体
  记忆提炼           → 基于已录入数据生成待审核运营规律
  记忆通过 <ID>      → 通过一条记忆提案并注入后续 prompt

【角色 IP】
  角色               → 查看可用角色列表
  角色 <角色名>      → 切换当前角色

【风格切换】
  风格               → 查看/切换内容垂类模板

【创作 Skill】
  Skill              → 查看可用 Skill
  Skill 电影         → 切换当前创作 Skill

【生成视频】
  确认               → 生成推荐方案1
  确认 2             → 生成第2条方案

【管理】
  计划 / 帮助
"""

# 垂类指令→模板映射
_VERTICAL_CMD_MAP: dict[str, str] = {
    "解说": "hot_news_commentary",
    "科普": "knowledge_explainer",
    "故事": "emotional_story",
    "奇闻": "curiosity_facts",
    "观点": "social_insight",
}

_FEISHU_UPLOAD_HINT = "请直接把视频上传到飞书聊天，bot 会自动识别并改编。"


def _get_orchestrator() -> GenerationOrchestrator:
    return GenerationOrchestrator(notifier=_notifier, state_store=_state_store)


def _caption_burn_enabled() -> bool:
    return bool(get_settings().enable_burn_captions)


_TOKEN_WARNED = False


def _feishu_token_ok(body: dict) -> bool:
    """Check the event's Verification Token (``token`` in v1 events and URL checks, ``header.token`` in v2).

    Without ``FEISHU_VERIFICATION_TOKEN`` every callback is accepted (the old behaviour), with a warning:
    anyone who knows the URL could then start paid generation.
    """
    global _TOKEN_WARNED
    expected = (get_settings().feishu_verification_token or "").strip()
    if not expected:
        if not _TOKEN_WARNED:
            log.warning("[Webhook] 未设置 FEISHU_VERIFICATION_TOKEN，飞书回调不做校验；生产环境请设置")
            _TOKEN_WARNED = True
        return True
    header = body.get("header") if isinstance(body.get("header"), dict) else {}
    got = str(body.get("token") or header.get("token") or "")
    return bool(got) and secrets.compare_digest(got, expected)


@router.post("/feishu")
async def webhook(request: Request, bg: BackgroundTasks):
    try:
        body = await request.json()
    except Exception as e:
        log.error("[Webhook] 解析body失败: %s", e)
        return {"ok": False}
    if not isinstance(body, dict) or not _feishu_token_ok(body):
        log.warning("[Webhook] 拒绝来源不明的飞书回调（token 不对）")
        return JSONResponse(status_code=401, content={"ok": False})

    if body.get("type") == "url_verification":
        return {"challenge": body.get("challenge", "")}

    event = body.get("event", {})
    message = event.get("message", {})
    msg_type = message.get("message_type")
    cid = message.get("chat_id")
    raw_content = message.get("content", "{}")
    try:
        content_obj = json.loads(raw_content)
    except Exception:
        content_obj = {}

    log.info("[Webhook] msg_type=%s cid=%s content_keys=%s", msg_type, cid, list(content_obj.keys()))

    # ── 飞书视频/文件上传 → 自动改编 ──
    if msg_type in ("media", "video", "file"):
        if not cid:
            return {"ok": True}
        file_key = content_obj.get("file_key") or content_obj.get("video_key") or ""
        msg_id = message.get("message_id", "")
        log.info("[Webhook] 收到媒体消息 type=%s file_key=%s msg_id=%s", msg_type, file_key[:20] if file_key else "", msg_id)
        file_name = str(content_obj.get("file_name") or "")
        if msg_type == "file" and feishu_ops.is_metrics_export(file_name):
            # A platform data export, not a video: quick, so it skips the generation queue.
            if file_key and msg_id:
                bg.add_task(feishu_ops.handle_metrics_file, cid, _notifier, msg_id, file_key, file_name)
            return {"ok": True}
        if file_key and msg_id:
            if _queue.holds(_chat_key(cid)):
                bg.add_task(_notifier.send_text, cid, "你的上一个任务还在排队或进行中，请稍候")
                return {"ok": True}
            ticket = _queue_ticket(cid)

            async def _handle_feishu_video():
                async with _queue.run(ticket, _wait_notice(cid)):
                    try:
                        await _run_rewrite_vlm_from_feishu(cid, msg_id, file_key, msg_type)
                    except Exception as e:
                        log.error("[feishu_video] %s", e, exc_info=True)
                        await _notifier.send_text(cid, f"视频分析失败：{str(e)[:200]}")

            bg.add_task(_handle_feishu_video)
        else:
            log.warning("[Webhook] 媒体消息缺少 file_key 或 msg_id，忽略")
        return {"ok": True}

    if msg_type != "text":
        return {"ok": True}

    try:
        text = content_obj["text"].strip()
    except Exception:
        return {"ok": True}

    async def _record_active_chat() -> None:
        try:
            from core.scheduler import runtime_set

            await runtime_set("default_chat_id", cid)
            await runtime_set("last_active_chat_id", cid)
        except Exception:
            pass

    bg.add_task(_record_active_chat)

    log.info("[Webhook] text=%s", text[:80])

    # P9: final score replies have the highest priority after we prompt the user.
    conv_state = await _state_store.get(cid)
    if conv_state.get("pending_final_score_session_id"):
        score = parse_score_reply(text)
        if score is not None:
            bg.add_task(_get_orchestrator().submit_final_score, cid, score)
            return {"ok": True}

    # ── 轻量指令 ──
    if await _handle_light_command(cid, text, bg):
        return {"ok": True}

    # ── 逐段视觉审核回复（复用上方已读取的 conv_state，避免重复查库）──
    if conv_state.get("pending_visual_clip_review"):
        if _queue.holds(_chat_key(cid)):
            bg.add_task(_notifier.send_text, cid, "你的上一个任务还在排队或进行中，请稍候")
            return {"ok": True}
        ticket = _queue_ticket(cid)

        async def handle_visual_clip_review():
            async with _queue.run(ticket, _wait_notice(cid)):
                try:
                    handled = await _handle_visual_clip_review(cid, text)
                    if not handled:
                        await _notifier.send_text(
                            cid, "请回复：1.继续；或 2.重新生成: 你的改动意见；或 3.取消"
                        )
                except Exception as e:
                    log.error("[visual_review] %s", e, exc_info=True)
                    await _get_orchestrator().record_failure(cid, stage="clip", exc=e)
                    await _notifier.send_text(cid, f"片段审核处理失败：{str(e)[:200]}")

        bg.add_task(handle_visual_clip_review)
        return {"ok": True}

    # ── 确认（触发端到端视频生成）──
    if text == "确认" or text.startswith("确认 "):
        if _queue.holds(_chat_key(cid)):
            bg.add_task(_notifier.send_text, cid, "你的上一个任务还在排队或进行中，请稍候")
            return {"ok": True}
        ticket = _queue_ticket(cid)

        async def confirm_chain():
            async with _queue.run(ticket, _wait_notice(cid)):
                try:
                    await _handle_confirm(cid, text)
                except Exception as e:
                    log.error("[confirm] %s", e, exc_info=True)
                    await _get_orchestrator().record_failure(cid, stage="session", exc=e)
                    await _notifier.send_text(cid, f"生成失败：{str(e)[:200]}")

        bg.add_task(confirm_chain)
        return {"ok": True}

    # ── 龙虾链（占 Semaphore）──
    if _queue.holds(_chat_key(cid)):
        bg.add_task(_notifier.send_text, cid, "你的上一个任务还在排队或进行中，请稍候（发「计划」查看进度）")
        return {"ok": True}
    ticket = _queue_ticket(cid)

    async def guarded_chain():
        async with _queue.run(ticket, _wait_notice(cid)):
            try:
                await _dispatch_chain(cid, text)
            except Exception as e:
                log.error("[chain] %s", e, exc_info=True)
                await _get_orchestrator().record_failure(cid, stage="session", exc=e)
                await _notifier.send_text(cid, f"系统错误：{str(e)[:100]}")

    bg.add_task(guarded_chain)
    return {"ok": True}


async def _handle_light_command(cid: str, text: str, bg: BackgroundTasks) -> bool:
    if text in ("帮助", "help", "?", "？"):
        bg.add_task(_notifier.send_text, cid, HELP_TEXT)
        return True

    if text in ("Skill", "skill", "技能"):
        state = await _state_store.get(cid)
        bg.add_task(_notifier.send_text, cid, format_creative_skills_for_feishu(state.skill_id))
        return True

    if text.startswith(("Skill ", "skill ", "技能 ")):
        state = await _state_store.get(cid)
        name = text.split(None, 1)[1].strip()
        skill = await _get_orchestrator().set_skill(cid, name)
        if not skill:
            bg.add_task(
                _notifier.send_text,
                cid,
                f"Skill「{name}」不存在。\n\n{format_creative_skills_for_feishu(state.skill_id)}",
            )
            return True
        bg.add_task(
            _notifier.send_text,
            cid,
            (
                f"Skill 已切换为：{skill.name}\n"
                f"默认风格：{skill.default_prompt_style}\n"
                f"强度：{skill.default_intensity}\n"
                f"下一次生成会按这个 Skill 起步。"
            ),
        )
        return True

    if text == "风格":
        state = await _state_store.get(cid)
        active_style = state.style_name
        names = list_template_names()
        msg = "可用风格模板：\n" + "\n".join(
            f"  {'> ' if n == active_style else '  '}{n}" for n in names
        )
        msg += f"\n\n当前：{active_style}\n切换：发「风格 <模板名>」"
        bg.add_task(_notifier.send_text, cid, msg)
        return True

    if text.startswith("风格 "):
        name = text.split(None, 1)[1].strip()
        try:
            await _get_orchestrator().set_style(cid, name)
            bg.add_task(_notifier.send_text, cid, f"风格已切换为：{name}")
        except KeyError as e:
            bg.add_task(_notifier.send_text, cid, str(e))
        return True

    if text == "角色":
        state = await _state_store.get(cid)
        active_char = state.character_key
        chars = list_characters()
        if not chars:
            bg.add_task(_notifier.send_text, cid, "暂无可用角色，请检查 config/characters.yaml")
        else:
            active = active_char or "(自动选择)"
            lines = [f"可用角色 IP（当前：{active}）：\n"]
            for c in chars:
                marker = "> " if c.key == active_char or c.display_name == active_char else "  "
                ref_status = "有参考图" if c.best_ref_path() else "待生成参考图"
                lines.append(f"  {marker}{c.display_name}（{c.key}）— {ref_status}")
                lines.append(f"      {c.description[:40]}...")
            lines.append("\n切换：发「角色 <角色名>」")
            bg.add_task(_notifier.send_text, cid, "\n".join(lines))
        return True

    if text.startswith("角色 "):
        name = text.split(None, 1)[1].strip()
        char = await _get_orchestrator().set_character(cid, name)
        if char:
            ref_info = f"（参考图：{'已就绪' if char.best_ref_path() else '待生成'}）"
            bg.add_task(_notifier.send_text, cid, f"角色已切换为：{char.display_name} {ref_info}")
        else:
            chars = list_characters()
            names = ", ".join(f"{c.display_name}({c.key})" for c in chars)
            bg.add_task(_notifier.send_text, cid, f"角色 '{name}' 不存在。可用角色：{names}")
        return True

    if text in ("热搜", "热门话题", "刷新热搜"):
        bg.add_task(_handle_trending, cid, force_refresh=(text == "刷新热搜"))
        return True

    if text in ("热门", "推荐", "选题"):
        bg.add_task(_handle_recommend, cid)
        return True

    if text == "触发定时":
        bg.add_task(_handle_trigger_daily_batch, cid)
        return True

    if text in ("定时关", "关闭定时"):
        bg.add_task(_handle_schedule_toggle, cid, False, 0)
        return True

    if text == "批量":
        bg.add_task(_handle_batch, cid, 5)
        return True

    if text.startswith("批量 "):
        try:
            n = int(text.split(None, 1)[1].strip())
        except Exception:
            bg.add_task(_notifier.send_text, cid, "批量数量格式不对，示例：批量 5")
            return True
        bg.add_task(_handle_batch, cid, n)
        return True

    if text.startswith("定时 "):
        try:
            n = int(text.split(None, 1)[1].strip())
        except Exception:
            bg.add_task(_notifier.send_text, cid, "定时数量格式不对，示例：定时 3")
            return True
        bg.add_task(_handle_schedule_toggle, cid, True, n)
        return True

    if text.startswith("数据 "):
        bg.add_task(_handle_metrics_input, cid, text.split(None, 1)[1].strip())
        return True

    if text.startswith("爆了 "):
        bg.add_task(_handle_viral_trigger, cid, text.split(None, 1)[1].strip())
        return True

    if text == "记忆提炼":
        bg.add_task(_handle_memory_dream, cid)
        return True

    if text.startswith("记忆通过 "):
        bg.add_task(_handle_memory_approve, cid, text.split(None, 1)[1].strip())
        return True

    if text.isdigit() and 1 <= int(text) <= 30:
        bg.add_task(_handle_topic_select, cid, int(text))
        return True

    return False


# ── Operational Feishu commands (delegated to api.feishu_ops) ────────────────


async def _handle_trending(cid: str, force_refresh: bool = False) -> None:
    await feishu_ops.handle_trending(cid, _notifier, _state_store, force_refresh=force_refresh)


async def _handle_recommend(cid: str) -> None:
    await feishu_ops.handle_recommend(cid, _notifier, _state_store)


async def _handle_topic_select(cid: str, choice: int) -> None:
    state = await _state_store.get(cid)
    session_data = state.payload
    if not session_data:
        await _notifier.send_text(cid, "没有可选的列表，请先发「热搜」或「热门」。")
        return

    recommendations = session_data.get("recommendations")
    if recommendations and choice <= len(recommendations):
        rec = recommendations[choice - 1]
        topic = rec.get("title", "")
        angle = rec.get("angle", "")
        theme = f"{topic}（切入角度：{angle}）" if angle else topic
        await _notifier.send_text(cid, f"已选择推荐 {choice}：{topic}\n用「热搜解说」模式开始创作...")
        await _run_vertical(cid, theme, get_template("hot_news_commentary"), "hot_news_commentary")
        return

    trending = session_data.get("trending_topics")
    if trending and choice <= len(trending):
        topic = trending[choice - 1].get("title", "")
        await _notifier.send_text(cid, f"已选择热搜 {choice}：{topic}\n用「热搜解说」模式开始创作...")
        await _run_vertical(cid, topic, get_template("hot_news_commentary"), "hot_news_commentary")
        return

    await _notifier.send_text(cid, "序号超出范围，请先发「热搜」或「热门」获取列表。")


async def _handle_batch(cid: str, count: int) -> None:
    await feishu_ops.handle_batch(cid, _notifier, count)


async def _handle_schedule_toggle(cid: str, enabled: bool, count: int) -> None:
    await feishu_ops.handle_schedule_toggle(cid, _notifier, enabled, count)


async def _handle_trigger_daily_batch(cid: str) -> None:
    await feishu_ops.handle_trigger_daily_batch(cid, _notifier)


async def _handle_metrics_input(cid: str, payload: str) -> None:
    await feishu_ops.handle_metrics_input(cid, _notifier, payload)


async def _handle_viral_trigger(cid: str, video_id: str) -> None:
    await feishu_ops.handle_viral_trigger(cid, _notifier, video_id)


async def _handle_memory_dream(cid: str) -> None:
    await feishu_ops.handle_memory_dream(cid, _notifier)


async def _handle_memory_approve(cid: str, proposal_id: str) -> None:
    await feishu_ops.handle_memory_approve(cid, _notifier, proposal_id)


# ── Generation dispatch & thin wrappers over GenerationOrchestrator ──────────


async def _dispatch_chain(cid: str, text: str) -> None:
    state = await _state_store.get(cid)
    active_skill = state.skill_id
    style = get_template(state.style_name)

    for cmd, template_name in _VERTICAL_CMD_MAP.items():
        if text.startswith(f"{cmd} ") or text.startswith(f"{cmd}　"):
            theme = text.split(None, 1)[1].strip()
            if active_skill:
                await _run_vertical(cid, theme, style, style.name)
            else:
                vertical_style = get_template(template_name)
                await _run_vertical(cid, theme, vertical_style, template_name)
            return

    orch = _get_orchestrator()
    if text.startswith("改编 ") or text.startswith("改编　"):
        src = text.split(None, 1)[1].strip()
        await orch.start_script(
            cid, "rewrite_vlm", src, style_name=style.name, login_hint=_FEISHU_UPLOAD_HINT
        )
    elif text.startswith("改写 ") or text.startswith("改写　"):
        src = text.split(None, 1)[1].strip()
        await _run_rewrite(cid, src, style)
    elif text.startswith("爆改 ") or text.startswith("爆改\u3000"):
        src = text.split(None, 1)[1].strip()
        await orch.start_script(cid, "baogai", src, style_name=style.name)
    elif text.startswith("模仿 ") or text.startswith("模仿\u3000"):
        ref = text.split(None, 1)[1].strip()
        await orch.start_script(cid, "reference", ref, style_name=style.name)
    elif any(kw in text for kw in ["任务", "出击", "创意", "行动"]):
        await orch.start_script(cid, "creative", text, style_name=style.name)
    else:
        await _notifier.send_text(cid, HELP_TEXT)


async def _run_vertical(cid: str, theme: str, style: StyleTemplate, vertical_key: str) -> None:
    await _get_orchestrator().start_script(
        cid, "vertical", theme, style_name=style.name, vertical_key=vertical_key
    )


async def _run_rewrite(cid: str, source: str, style: StyleTemplate) -> None:
    await _get_orchestrator().start_script(cid, "rewrite", source, style_name=style.name)


async def _handle_confirm(cid: str, text: str) -> None:
    parts = text.strip().split()
    choice_idx = 1
    if len(parts) >= 2:
        try:
            choice_idx = int(parts[1])
        except ValueError:
            choice_idx = 1
    await _get_orchestrator().confirm_plan(cid, choice=choice_idx)


async def _handle_visual_clip_review(cid: str, text: str) -> bool:
    return await _get_orchestrator().review_clip_from_text(cid, text)


async def run_auto_video_job(
    chat_id: str,
    theme: str,
    style_name: str = "hot_news_commentary",
    choice_idx: int = 1,
    source: str = "auto",
    job_id: str | None = None,
) -> dict:
    """Worker-safe helper: generate a video end-to-end without manual confirm."""
    async with _queue.slot(f"auto:{job_id or uuid.uuid4().hex}", label=theme[:60]):
        return await _get_orchestrator().run_auto_job(
            chat_id,
            theme,
            style_name=style_name,
            choice_idx=choice_idx,
            source=source,
            job_id=job_id,
        )


async def _run_rewrite_vlm_from_feishu(
    cid: str,
    msg_id: str,
    file_key: str,
    msg_type: str = "media",
) -> None:
    """Download Feishu media/file attachment and hand off to channel-agnostic VLM rewrite."""
    resource_type = "video" if file_key.startswith("video_key") else "file"
    tmp_dir = tempfile.mkdtemp(prefix="feishu_video_")
    try:
        save_path = os.path.join(tmp_dir, "feishu_video.mp4")
        await _notifier.send_text(cid, "收到视频，正在下载并分析（多帧 VLM）...")
        await download_file(msg_id, file_key, save_path, resource_type=resource_type)
        await _get_orchestrator().start_script_from_video(
            cid,
            save_path,
            source_label="（飞书上传视频）",
            theme="飞书视频",
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
