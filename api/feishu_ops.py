"""Operational Feishu commands (trending, batch, schedule, metrics, viral, memory).

Separated from api/webhooks.py so the webhook router stays a thin adapter layer.
"""
from __future__ import annotations

import json
import logging

from services.feedback.rules import is_viral
from services.generation.notifier import Notifier
from services.generation.state import ConversationStateStore

log = logging.getLogger(__name__)


async def handle_trending(
    cid: str,
    notifier: Notifier,
    state_store: ConversationStateStore,
    force_refresh: bool = False,
) -> None:
    try:
        from db.connection import get_session_factory
        from layers.L1_trending.fetcher import fetch_all, format_trending_for_feishu

        async with get_session_factory()() as session:
            if force_refresh:
                await notifier.send_text(cid, "正在抓取最新热搜...")
                await fetch_all(session)
                await session.commit()
            msg, topic_list = await format_trending_for_feishu(session)
            if topic_list:
                await state_store.save(cid, trending_topics=topic_list)
            await notifier.send_text(cid, msg)
    except Exception as e:
        log.error("[trending] %s", e, exc_info=True)
        await notifier.send_text(cid, f"热搜获取失败：{str(e)[:100]}")


async def handle_recommend(
    cid: str,
    notifier: Notifier,
    state_store: ConversationStateStore,
) -> None:
    try:
        from db.connection import get_session_factory
        from layers.L1_trending.analyzer import analyze_and_recommend, format_recommendations

        await notifier.send_text(cid, "正在分析热搜，生成选题推荐...")
        async with get_session_factory()() as session:
            recs = await analyze_and_recommend(session, limit=5)
            if recs:
                await state_store.save(cid, recommendations=recs)
            await notifier.send_text(cid, format_recommendations(recs))
    except Exception as e:
        log.error("[recommend] %s", e, exc_info=True)
        await notifier.send_text(cid, f"推荐生成失败：{str(e)[:100]}")


async def handle_batch(cid: str, notifier: Notifier, count: int) -> None:
    from core.scheduler import enqueue_job
    from db.connection import get_session_factory
    from layers.L1_trending.analyzer import analyze_and_recommend
    from layers.L1_trending.fetcher import fetch_all

    count = max(1, min(10, count))
    await notifier.send_text(cid, f"开始批量模式：准备从热搜里选 {count} 个题目入队生成...")

    async with get_session_factory()() as session:
        recs = await analyze_and_recommend(session, limit=count)
        if not recs:
            await notifier.send_text(cid, "当前没有可用推荐，先刷新热搜再重试。")
            await fetch_all(session)
            await session.commit()
            recs = await analyze_and_recommend(session, limit=count)

    if not recs:
        await notifier.send_text(cid, "批量模式失败：热搜推荐为空。")
        return

    lines = [f"批量任务已入队（{len(recs)} 条）：\n"]
    for idx, rec in enumerate(recs, start=1):
        topic = rec.get("title", "")
        angle = rec.get("angle", "")
        theme = topic if not angle else f"{topic}（切入角度：{angle}）"
        job_id = await enqueue_job("task_generate_video", cid, theme, "hot_news_commentary", "batch", 1)
        lines.append(f"{idx}. {topic}  → {job_id[:8]}")
    await notifier.send_text(cid, "\n".join(lines))


async def handle_schedule_toggle(cid: str, notifier: Notifier, enabled: bool, count: int) -> None:
    from core.scheduler import runtime_set

    if enabled:
        count = max(1, min(10, count or 3))
        await runtime_set("daily_batch_enabled", "1")
        await runtime_set("daily_batch_size", str(count))
        await runtime_set("default_chat_id", cid)
        await notifier.send_text(cid, f"已开启每日自动产出：每天 09:00 自动生成 {count} 条热门解说视频。")
    else:
        await runtime_set("daily_batch_enabled", "0")
        await notifier.send_text(cid, "已关闭每日自动产出。")


async def handle_trigger_daily_batch(cid: str, notifier: Notifier) -> None:
    from core.scheduler import enqueue_job, runtime_set

    await runtime_set("default_chat_id", cid)
    job_id = await enqueue_job("task_daily_batch")
    await notifier.send_text(cid, f"已触发一次每日自动产出任务：{job_id[:8]}")


def parse_rate_token(value: str) -> float:
    value = value.strip()
    if value.endswith("%"):
        return round(float(value[:-1]) / 100.0, 4)
    num = float(value)
    return round(num / 100.0, 4) if num > 1 else round(num, 4)


def parse_metrics_payload(payload: str) -> tuple[str, dict]:
    parts = payload.split()
    if not parts:
        raise ValueError("格式应为：数据 <视频ID> 播放量=10000 完播率=35% 互动率=7%")
    video_id = parts[0].strip()
    metrics: dict = {
        "views": 0,
        "completion_rate": None,
        "engagement_rate": None,
        "likes": 0,
        "comments": 0,
        "shares": 0,
        "note": "",
    }
    alias = {
        "播放量": "views",
        "播放": "views",
        "完播率": "completion_rate",
        "互动率": "engagement_rate",
        "点赞": "likes",
        "评论": "comments",
        "分享": "shares",
        "备注": "note",
    }
    for token in parts[1:]:
        if "=" not in token:
            continue
        k, v = token.split("=", 1)
        key = alias.get(k.strip(), k.strip())
        val = v.strip()
        if key in {"completion_rate", "engagement_rate"}:
            metrics[key] = parse_rate_token(val)
        elif key in {"views", "likes", "comments", "shares"}:
            metrics[key] = int(val.replace(",", ""))
        elif key == "note":
            metrics[key] = val
    return video_id, metrics


async def handle_metrics_input(cid: str, notifier: Notifier, payload: str) -> None:
    from db.connection import get_session_factory
    from db.models import VideoMetric, VideoRecord
    from services.feedback.queries import scoped_videos
    from sqlalchemy import select

    try:
        video_id, metrics = parse_metrics_payload(payload)
    except Exception as e:
        await notifier.send_text(cid, f"数据录入格式错误：{e}")
        return

    async with get_session_factory()() as session:
        video = (await session.execute(select(VideoRecord).where(
            VideoRecord.id == video_id, VideoRecord.id.in_(scoped_videos())
        ).with_for_update())).scalar_one_or_none()
        if not video:
            await notifier.send_text(cid, f"视频ID不存在：{video_id}")
            return
        session.add(VideoMetric(video_id=video_id, source="manual", **metrics))
        views = metrics.get("views", 0)
        completion_rate = metrics.get("completion_rate") or 0
        engagement_rate = metrics.get("engagement_rate") or 0
        viral = is_viral(views, completion_rate, engagement_rate)
        if viral:
            video.is_viral = True
        await session.commit()

    viral_text = "，已标记为爆款" if viral else ""
    await notifier.send_text(
        cid,
        f"数据已录入：{video_id}\n播放量={views} 完播率={completion_rate:.0%} 互动率={engagement_rate:.0%}{viral_text}",
    )


METRICS_EXPORT_SUFFIXES = (".xlsx", ".xlsm", ".csv")
MAX_METRICS_FILE_BYTES = 20 * 1024 * 1024


def is_metrics_export(file_name: str) -> bool:
    return str(file_name or "").lower().endswith(METRICS_EXPORT_SUFFIXES)


async def handle_metrics_file(cid: str, notifier: Notifier, msg_id: str, file_key: str, file_name: str) -> None:
    """A platform data export sent into the chat: download, import, reply with the report."""
    import os
    import shutil
    import tempfile

    from integrations.feishu import download_file
    from services.feedback.export_parser import ExportFormatError
    from services.feedback.metrics_import import format_report, import_metrics_export

    tmp_dir = tempfile.mkdtemp(prefix="feishu_metrics_")
    try:
        path = os.path.join(tmp_dir, "export" + os.path.splitext(file_name)[1].lower())
        await download_file(msg_id, file_key, path, resource_type="file")
        if os.path.getsize(path) > MAX_METRICS_FILE_BYTES:
            await notifier.send_text(cid, "数据表太大（超过 20MB），请只导出作品数据表")
            return
        with open(path, "rb") as f:
            data = f.read()
        report = await import_metrics_export(data, file_name)
        await notifier.send_text(cid, format_report(report))
    except ExportFormatError as e:
        await notifier.send_text(cid, f"数据表无法导入：{e}")
    except Exception as e:  # noqa: BLE001 - report any failure back to the chat
        log.error("[metrics_import] %s", e, exc_info=True)
        await notifier.send_text(cid, f"数据导入失败：{str(e)[:200]}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def handle_viral_trigger(cid: str, notifier: Notifier, video_id: str) -> None:
    from services.feedback.queries import scoped_videos
    from sqlalchemy import select
    from core.scheduler import enqueue_job
    from db.connection import get_session_factory
    from db.models import VideoRecord
    from layers.L2_creative.structure_library import build_structure_library
    from layers.L2_creative.variant_generator import format_variants, generate_variants

    async with get_session_factory()() as session:
        video = (await session.execute(select(VideoRecord).where(
            VideoRecord.id == video_id, VideoRecord.id.in_(scoped_videos())
        ))).scalar_one_or_none()
        if not video:
            await notifier.send_text(cid, f"视频ID不存在：{video_id}")
            return
        structures = await build_structure_library(session, limit=10)

    await notifier.send_text(cid, f"开始裂变爆款 {video_id}：{video.title or video.theme}")
    variants = await generate_variants(
        seed_title=video.title,
        seed_theme=video.theme,
        style_name=video.style_name,
        narration=video.narration,
        structure_hints=structures,
        count=5,
    )
    if not variants:
        await notifier.send_text(cid, "未生成可用裂变变体。")
        return

    await notifier.send_text(cid, format_variants(variants))
    lines = ["裂变任务已入队："]
    for idx, item in enumerate(variants, start=1):
        theme = item.get("theme") or f"{video.theme} 变体{idx}"
        style_name = item.get("style_name") or video.style_name or "hot_news_commentary"
        job_id = await enqueue_job("task_generate_video", cid, theme, style_name, "variant", 1)
        lines.append(f"{idx}. {theme} → {job_id[:8]}")
    await notifier.send_text(cid, "\n".join(lines))


async def handle_memory_dream(cid: str, notifier: Notifier) -> None:
    try:
        from core.dreaming_scheduler import format_memory_proposals, propose_memory_updates
        from core.scheduler import runtime_set
        from db.connection import get_session_factory

        async with get_session_factory()() as session:
            result = await propose_memory_updates(session, force=True)
        if not result.triggered or not result.proposals:
            await notifier.send_text(cid, f"暂无可写入记忆的规律：{result.reason}")
            return

        payload = [
            {
                "id": p.id,
                "style_name": p.style_name,
                "insight": p.insight,
                "evidence": p.evidence,
                "prompt_rule": p.prompt_rule,
                "confidence": p.confidence,
            }
            for p in result.proposals
        ]
        await runtime_set("pending_memory_proposals", json.dumps(payload, ensure_ascii=False))
        await notifier.send_text(cid, format_memory_proposals(result.proposals))
    except Exception as e:
        log.error("[memory_dream] %s", e, exc_info=True)
        await notifier.send_text(cid, f"记忆提炼失败：{str(e)[:160]}")


async def handle_memory_approve(cid: str, notifier: Notifier, proposal_id: str) -> None:
    try:
        from core.dreaming_scheduler import MemoryProposal, append_approved_memory
        from core.scheduler import runtime_get, runtime_set

        raw = await runtime_get("pending_memory_proposals")
        if not raw:
            await notifier.send_text(cid, "没有待审核的记忆提案。先发「记忆提炼」。")
            return
        items = json.loads(raw)
        matched = next(
            (item for item in items if str(item.get("id", "")).upper() == proposal_id.upper()),
            None,
        )
        if not matched:
            await notifier.send_text(cid, f"未找到记忆提案：{proposal_id}")
            return

        proposal = MemoryProposal(
            id=matched["id"],
            style_name=matched.get("style_name", "global"),
            insight=matched.get("insight", ""),
            evidence=matched.get("evidence", ""),
            prompt_rule=matched.get("prompt_rule", ""),
            confidence=float(matched.get("confidence", 0.5)),
        )
        append_approved_memory(proposal)
        remaining = [item for item in items if str(item.get("id", "")).upper() != proposal_id.upper()]
        await runtime_set("pending_memory_proposals", json.dumps(remaining, ensure_ascii=False))
        await notifier.send_text(cid, f"已写入长期记忆：{proposal.prompt_rule}")
    except Exception as e:
        log.error("[memory_approve] %s", e, exc_info=True)
        await notifier.send_text(cid, f"记忆写入失败：{str(e)[:160]}")
