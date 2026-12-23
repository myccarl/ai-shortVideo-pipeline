"""Operator-only preview/confirmation for pre-034 videos. Run via python -m scripts.confirm_video_ownership."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json

from sqlalchemy import select

from db.connection import get_session_factory
from db.models import VideoRecord, WebProject, WebProjectEvent


async def assign(db, workspace, video_ids, *, confirm="", operator=""):
    """Only confirm explicit IDs with a single consistent project-derived owner."""
    requested = sorted(set(video_ids))
    if not workspace or not 1 <= len(requested) <= 100:
        raise ValueError("请指定一个工作区和 1 至 100 条旧视频编号")
    projects = select(WebProject).where(WebProject.last_video_id.in_(requested)).order_by(WebProject.id)
    videos = select(VideoRecord).where(VideoRecord.id.in_(requested)).order_by(VideoRecord.id)
    if confirm:
        projects, videos = projects.with_for_update(), videos.with_for_update()
    links = {vid: [] for vid in requested}
    for project in (await db.execute(projects)).scalars():
        links[project.last_video_id].append(project)
    records = {video.id: video for video in (await db.execute(videos)).scalars()}
    candidates, unresolved = {}, []
    for vid in requested:
        if (vid not in records or records[vid].workspace_id is not None
                or {p.workspace_id for p in links[vid]} != {workspace}):
            unresolved.append(vid)
        else:
            candidates[vid] = [p.id for p in links[vid]]
    evidence = dict(workspace=workspace, candidates=candidates, unresolved=unresolved)
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    if confirm:
        if confirm != digest or unresolved or not operator.strip():
            raise ValueError("清单不匹配、仍有歧义或未注明操作人，未写入任何记录")
        for vid, pids in candidates.items():
            records[vid].workspace_id = workspace
            for pid in pids:
                db.add(WebProjectEvent(project_id=pid, type="video_ownership_confirmed",
                       payload=dict(video_id=vid, workspace_id=workspace, operator=operator, digest=digest)))
        await db.commit()
    return dict(**evidence, digest=digest, written=len(candidates) if confirm else 0)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace")
    parser.add_argument("video_ids", nargs="+")
    parser.add_argument("--confirm", default="", help="Digest printed by a previous preview")
    parser.add_argument("--operator", default="")
    args = parser.parse_args()
    async with get_session_factory()() as db:
        print(json.dumps(await assign(db, **vars(args)), indent=2))


if __name__ == "__main__":
    asyncio.run(main())
