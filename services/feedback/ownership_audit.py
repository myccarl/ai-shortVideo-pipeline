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
    WebAsset,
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

    # Check studio_selection (5e adopted cuts) against the ACTUAL adopted asset under trusted output_dir.
    import hashlib
    from pathlib import Path

    from config.settings import get_settings
    from services.generation.web_notifier import resolve_output_relative_path, resolve_safe_asset_path

    trusted_root = get_settings().output_dir.resolve()
    asset_rows = (
        await session.execute(select(WebAsset.id, WebAsset.project_id, WebAsset.rel_path))
    ).all()
    asset_map = {(pid, aid): rel for aid, pid, rel in asset_rows}
    video_path_map = {vid: (vpath or "") for vid, vpath in (await session.execute(select(VideoRecord.id, VideoRecord.video_path))).all()}

    def _verify_asset_match(vpath: str, rel_path: str, expected_sha: str | None) -> tuple[bool, str]:
        if not vpath or not rel_path:
            return False, "unrelated_last_video_id"
        try:
            asset_path = resolve_safe_asset_path(rel_path)
            canonical_asset_rel = resolve_output_relative_path(asset_path)
        except ValueError:
            return False, "invalid_asset_rel_path"
        raw_vp = Path(vpath)
        canonical_video_rel: str | None = None
        try:
            # Handles both absolute paths under output_dir and output_dir-prefixed relative paths (e.g. demo/scene_jobs/...).
            canonical_video_rel = resolve_output_relative_path(raw_vp)
        except ValueError:
            if not raw_vp.is_absolute() and ".." not in raw_vp.parts:
                try:
                    # Also handles asset-relative paths stored without the output_dir prefix (e.g. scene_jobs/...).
                    canonical_video_rel = resolve_output_relative_path(trusted_root / raw_vp)
                except ValueError:
                    canonical_video_rel = None
        if canonical_video_rel is None:
            return False, "external_root_path"
        if canonical_video_rel != canonical_asset_rel:
            return False, "unrelated_last_video_id"
        if not asset_path.is_file() or asset_path.stat().st_size == 0:
            return False, "missing_file"
        if expected_sha:
            with asset_path.open("rb") as fh:
                actual_sha = hashlib.file_digest(fh, "sha256").hexdigest()
            if actual_sha != expected_sha:
                return False, "sha256_mismatch"
            return True, "canonical_path_and_sha256"
        return True, "canonical_path_under_output_dir"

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
    studio_matched_video_records: list[dict[str, Any]] = []
    studio_no_valid_final: list[dict[str, Any]] = []
    proj_video_map = {(ws, pid): vid for pid, ws, vid, _ in projects}
    for ws, pid, bid, rev, details in choose_events:
        key = (ws, pid)
        if key in seen_proj:
            continue
        seen_proj.add(key)
        final_media = (details or {}).get("final") or {}
        final_aid = final_media.get("asset_id")
        if not final_aid:
            studio_no_valid_final.append(
                {
                    "workspace_id": ws,
                    "project_id": pid,
                    "branch_id": bid,
                    "revision": rev,
                    "reason": "adopted_event_without_valid_final",
                }
            )
            continue
        last_vid = proj_video_map.get(key)
        rel_path = asset_map.get((pid, final_aid), "")
        if not last_vid:
            studio_without_video_record.append(
                {
                    "workspace_id": ws,
                    "project_id": pid,
                    "branch_id": bid,
                    "revision": rev,
                    "final_asset_id": final_aid,
                    "reason": "no_video_record",
                }
            )
        elif last_vid not in video_ws_map:
            studio_without_video_record.append(
                {
                    "workspace_id": ws,
                    "project_id": pid,
                    "branch_id": bid,
                    "revision": rev,
                    "final_asset_id": final_aid,
                    "last_video_id": last_vid,
                    "reason": "ambiguous_last_video_id",
                }
            )
        else:
            matched, match_reason = _verify_asset_match(
                video_path_map.get(last_vid, ""), rel_path, final_media.get("sha256")
            )
            if matched:
                studio_matched_video_records.append(
                    {
                        "workspace_id": ws,
                        "project_id": pid,
                        "branch_id": bid,
                        "revision": rev,
                        "final_asset_id": final_aid,
                        "video_id": last_vid,
                        "proof": match_reason,
                    }
                )
            else:
                studio_without_video_record.append(
                    {
                        "workspace_id": ws,
                        "project_id": pid,
                        "branch_id": bid,
                        "revision": rev,
                        "final_asset_id": final_aid,
                        "last_video_id": last_vid,
                        "reason": match_reason,
                    }
                )

    metrics = (await session.execute(select(VideoMetric.id, VideoMetric.video_id, VideoMetric.platform))).all()
    unassigned_metrics = [
        {"metric_id": mid, "video_id": vid, "platform": plat}
        for mid, vid, plat in metrics
        if vid not in video_ws_map
    ]

    publishes = (
        await session.execute(
            select(PublishRecord.id, PublishRecord.plan_id, PublishRecord.platform, PublishRecord.status)
        )
    ).all()
    publish_records_audit = {
        "total": len(publishes),
        "provable_workspace": 0,
        "unassigned": len(publishes),
        "reason": "publish_records 表当前无 workspace_id 列，且与 web_projects/experiment_variants 无可靠外键，需 6c 独立建表绑定",
    }

    memories = (
        await session.execute(
            select(CreatorMemory.id, CreatorMemory.owner_id, CreatorMemory.scope, CreatorMemory.status)
        )
    ).all()
    scoped_memories = sum(1 for _, owner_id, scope, _ in memories if owner_id and scope != "global")
    global_or_unscoped_memories = len(memories) - scoped_memories
    creator_memories_audit = {
        "total": len(memories),
        "owner_scoped": scoped_memories,
        "global_or_unscoped": global_or_unscoped_memories,
        "workspace_column_present": False,
        "reason": "creator_memories 仅含 owner_id 与 scope，不含显式 workspace_id；6e 前禁止由实验自动写入",
    }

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
            "studio_matched_video_records": len(studio_matched_video_records),
            "studio_adopted_without_video_record": len(studio_without_video_record),
            "studio_adopted_no_valid_final": len(studio_no_valid_final),
            "video_metrics_total": len(metrics),
            "video_metrics_unassigned": len(unassigned_metrics),
            "publish_records_total": len(publishes),
            "creator_memories_total": len(memories),
        },
        "provable_videos": provable_videos,
        "ambiguous_videos": ambiguous_videos,
        "unassigned_videos": unassigned_videos,
        "studio_matched_video_records": studio_matched_video_records,
        "studio_without_video_record": studio_without_video_record,
        "studio_no_valid_final": studio_no_valid_final,
        "unassigned_metrics": unassigned_metrics,
        "publish_records_audit": publish_records_audit,
        "creator_memories_audit": creator_memories_audit,
        "legacy_scope_audit": list(LEGACY_SCOPE_AUDIT),
    }
