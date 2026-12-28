"""Freeze a commercial import in ConversationState, then derive its graph in the same transaction."""
from __future__ import annotations

from copy import deepcopy

from db.models import WebProject
from services.generation import graph, graph_store
from services.generation.project_scope import COMMERCIAL_PREFIX


def conversation_id(project_id: str) -> str:
    return COMMERCIAL_PREFIX + project_id


def _clip(shot: dict, assets: dict[str, str], number: int) -> dict:
    # Keep the source index and stable ID independent from the legacy one-based clip number.
    # The media keys identify copies in this import, never paths in the job's output directory.
    frame = assets[shot["frame"]] if shot.get("frame") else None
    audio = assets[shot["audio"]] if shot.get("audio") else None
    video = assets[shot["clip"]] if shot.get("clip") else None
    clip = {
        **deepcopy(shot),
        "clip_no": number,
        "original_index": shot.get("index"),
        "duration_sec": shot["duration_ms"] / 1000,
        "scene_summary": shot.get("scene_summary") or "",
        "first_frame_asset_id": frame,
        "audio_asset_id": audio,
        "video_asset_id": video,
        "frame_options": [{"n": 1, "asset_id": frame}] if frame else [],
        "frame_pick": 1 if frame else None,
        "versions": [],
        "current_version": None,
    }
    if video:
        inputs = {"shot_id": shot["shot_id"], "audio_asset_id": audio}
        take = {"n": 1, "asset_id": video, "inputs": inputs}
        if frame:
            take["first_frame_source"] = "picked"
            inputs["first_frame"] = "picked:#1"
        if clip["scene_summary"]:
            take["script"] = graph.script_version(clip)
        clip["versions"] = [take]
        clip["current_version"] = 1
    return clip


def build_payload(snapshot: dict, asset_ids: dict[str, str], *, order_id: str, version: int,
                  source_id: str) -> dict:
    """Represent only supported evidence. A whole film has no guessed takes or voice tracks."""
    clips = []
    if snapshot["mode"] == "shots":
        clips = [_clip(shot, asset_ids, number) for number, shot in enumerate(snapshot["shots"], 1)]
    review = {
        "commercial_source_id": source_id,
        "enriched_clips": clips,
        "final_version": version,
        "final_asset_id": asset_ids[snapshot["final"]],
        "narration_text": "\n".join(c["narration"] for c in clips if c.get("narration")),
        "voice_key": snapshot.get("voice_key"),
    }
    # Even a single-file import has one final node. Its upstream map is intentionally empty.
    review["composed_from"] = graph.composition(review)
    return {
        "commercial_source": {
            **deepcopy(snapshot), "source_id": source_id, "order_id": order_id,
            "version": version, "asset_ids": dict(asset_ids),
        },
        "completed_review": review,
    }


async def project_graph(db, owner: WebProject, payload: dict) -> None:
    if owner.conversation_id != conversation_id(owner.id) or not payload.get("commercial_source"):
        raise ValueError("商业项目与来源不匹配")
    await db.flush()
    await graph_store._write(db, owner, graph_store.project(graph_store.review_of(payload), {}))
    await db.flush()
