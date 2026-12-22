"""Read-only ownership pre-check for Stage 6a (no auto-backfill, no title guessing).

Inventories:
- Provable VideoRecord -> WebProject(workspace_id) links (via WebProject.last_video_id)
- Studio-adopted final cuts (SceneBranchEvent action='choose') that have NO VideoRecord
- Unassigned / orphan VideoRecord, VideoMetric, PublishRecord, and CreatorMemory rows
- Known scope gaps in legacy entry points (Web, CLI, Feishu, L1, L2, dreaming)
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import (
    CreatorMemory,
    PublishRecord,
    SceneBranchEvent,
    VideoMetric,
    VideoRecord,
    WebProject,
)

LEGACY_SCOPE_AUDIT: tuple[dict[str, str], ...] = (
    {
        "surface": "web_api:/api/v1/web/metrics/import",
        "file": "api/web_api.py",
        "auth": "require_web_auth",
        "workspace_filtered": "no",
        "risk": "Loads all VideoRecord and VideoMetric rows across all workspaces; legacy title history ignores platform_item_id and workspace_id.",
    },
    {
        "surface": "cli:scripts/import_metrics.py",
        "file": "scripts/import_metrics.py",
        "auth": "none (local DB)",
        "workspace_filtered": "no",
        "risk": "Calls import_metrics_export with no workspace filter.",
    },
    {
        "surface": "feishu:handle_metrics_input / handle_metrics_file / handle_viral_trigger",
        "file": "api/feishu_ops.py",
        "auth": "feishu_verification_token",
        "workspace_filtered": "no",
        "risk": "Uses session.get(VideoRecord, video_id) and import_metrics_export globally without workspace boundary.",
    },
    {
        "surface": "services:feedback/{metrics_import,matcher,queries}",
        "file": "services/feedback/metrics_import.py",
        "auth": "caller",
        "workspace_filtered": "no",
        "risk": "export_parser parses platform_item_id, but matcher/metrics_import do not bind by platform_item_id; known_links overwrites by normalized title (newest wins), causing duplicate-title cross-match.",
    },
    {
        "surface": "L1:get_feedback_boost",
        "file": "layers/L1_trending/recommender.py",
        "auth": "internal",
        "workspace_filtered": "no",
        "risk": "Reads latest_metric_ids() globally across all videos and platforms.",
    },
    {
        "surface": "L2:build_structure_library",
        "file": "layers/L2_creative/structure_library.py",
        "auth": "internal",
        "workspace_filtered": "no",
        "risk": "Reads latest_metric_ids() globally; no workspace or simulation filter.",
    },
    {
        "surface": "memory:propose_memory_updates",
        "file": "core/dreaming_scheduler.py",
        "auth": "internal",
        "workspace_filtered": "no",
        "risk": "Aggregates VideoMetric globally by style_name with no workspace boundary.",
    },
    {
        "surface": "memory:CreatorMemory",
        "file": "layers/L2_creative/rating_service.py",
        "auth": "owner_id",
        "workspace_filtered": "partial",
        "risk": "Uses owner_id and scope, lacks explicit workspace_id column; must not silently write global memory from experiments.",
    },
)


async def build_ownership_audit(session: AsyncSession) -> dict[str, Any]:
    """Produce a strictly read-only ownership inventory without modifying any row."""
    projects = (
        await session.execute(
            select(WebProject.id, WebProject.workspace_id, WebProject.last_video_id, WebProject.title)
        )
    ).all()
    by_video_id: dict[str, list[dict[str, str]]] = {}
    for pid, ws, vid, title in projects:
        if vid:
            by_video_id.setdefault(vid, []).append(
                {"project_id": pid, "workspace_id": ws, "project_title": title or ""}
            )

    videos = (
        await session.execute(
            select(VideoRecord.id, VideoRecord.title, VideoRecord.source, VideoRecord.plan_id, VideoRecord.chat_id)
        )
    ).all()
    provable_videos: list[dict[str, Any]] = []
    unassigned_videos: list[dict[str, Any]] = []
    ambiguous_videos: list[dict[str, Any]] = []
    video_ws_map: dict[str, str] = {}

    for vid, title, source, plan_id, chat_id in videos:
        links = by_video_id.get(vid, [])
        workspaces = sorted({lnk["workspace_id"] for lnk in links})
        if len(workspaces) == 1:
            video_ws_map[vid] = workspaces[0]
            provable_videos.append(
                {
                    "video_id": vid,
                    "workspace_id": workspaces[0],
                    "proof": "web_projects.last_video_id",
                    "project_ids": [lnk["project_id"] for lnk in links],
                    "title": title or "",
                    "source": source,
                }
            )
        elif len(workspaces) > 1:
            ambiguous_videos.append(
                {
                    "video_id": vid,
                    "reason": "linked_to_multiple_workspaces",
                    "workspaces": workspaces,
                    "project_ids": [lnk["project_id"] for lnk in links],
                    "title": title or "",
                }
            )
        else:
            unassigned_videos.append(
                {
                    "video_id": vid,
                    "reason": "no_web_project_last_video_id",
                    "plan_id": plan_id,
                    "has_chat_id": bool(chat_id),
                    "title": title or "",
                    "source": source,
                }
            )

    # Check studio_selection (5e adopted cuts) which may exist with NO VideoRecord!
    choose_events = (
        await session.execute(
            select(
                SceneBranchEvent.workspace_id,
                SceneBranchEvent.project_id,
                SceneBranchEvent.branch_id,
                SceneBranchEvent.revision,
                SceneBranchEvent.details,
            )
            .filter_by(action="choose")
            .order_by(SceneBranchEvent.id.desc())
        )
    ).all()
    seen_proj: set[tuple[str, str]] = set()
    studio_without_video_record: list[dict[str, Any]] = []
    proj_video_map = {(ws, pid): vid for pid, ws, vid, _ in projects}
    for ws, pid, bid, rev, details in choose_events:
        key = (ws, pid)
        if key in seen_proj:
            continue
        seen_proj.add(key)
        if not proj_video_map.get(key):
            final_media = (details or {}).get("final") or {}
            studio_without_video_record.append(
                {
                    "workspace_id": ws,
                    "project_id": pid,
                    "branch_id": bid,
                    "revision": rev,
                    "final_asset_id": final_media.get("asset_id"),
                    "reason": "adopted_studio_cut_without_video_record",
                }
            )

    metrics = (await session.execute(select(VideoMetric.id, VideoMetric.video_id, VideoMetric.platform))).all()
    unassigned_metrics = [
        {"metric_id": mid, "video_id": vid, "platform": plat}
        for mid, vid, plat in metrics
        if vid not in video_ws_map
    ]

    publishes = (await session.execute(select(PublishRecord.id, PublishRecord.platform, PublishRecord.status))).all()
    memories = (
        await session.execute(
            select(CreatorMemory.id, CreatorMemory.owner_id, CreatorMemory.scope, CreatorMemory.status)
        )
    ).all()

    return {
        "read_only": True,
        "auto_backfill": False,
        "experiment_import_closed_before_6d": True,
        "summary": {
            "web_projects": len(projects),
            "video_records_total": len(videos),
            "video_records_provable": len(provable_videos),
            "video_records_ambiguous": len(ambiguous_videos),
            "video_records_unassigned": len(unassigned_videos),
            "studio_adopted_without_video_record": len(studio_without_video_record),
            "video_metrics_total": len(metrics),
            "video_metrics_unassigned": len(unassigned_metrics),
            "publish_records_total": len(publishes),
            "creator_memories_total": len(memories),
        },
        "provable_videos": provable_videos,
        "ambiguous_videos": ambiguous_videos,
        "unassigned_videos": unassigned_videos,
        "studio_without_video_record": studio_without_video_record,
        "unassigned_metrics": unassigned_metrics,
        "legacy_scope_audit": list(LEGACY_SCOPE_AUDIT),
    }
