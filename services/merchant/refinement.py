"""Link a registered local edit to an identical commercial master, without mutating either."""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select

from db import connection
from db.models import ConversationState, DeliveryVersion, WebAsset, WebProject
from services.generation import graph
from services.generation.web_notifier import resolve_output_relative_path, resolve_safe_asset_path
from services.merchant import canvas, canvas_files, canvas_source, catalog, intake
from services.merchant.contracts import Form

FPS = 30
MAX_SHOTS = 32
_RENDER = asyncio.Semaphore(1)


class Adjustment(Form):
    zoom: int = Field(default=100, ge=100, le=135)
    x: int = Field(default=0, ge=-100, le=100)
    y: int = Field(default=0, ge=-100, le=100)
    brightness: int = Field(default=0, ge=-20, le=20)
    contrast: int = Field(default=100, ge=60, le=140)
    saturation: int = Field(default=100, ge=0, le=160)


class Refine(canvas.Target):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{8,64}$")
    parent_version: int = Field(ge=1, lt=2**31-1)
    link_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    adjustments: dict[str, Adjustment] = Field(max_length=MAX_SHOTS)


def _frames(path: Path, count: int):
    """Validate presentation times, including fractional-second cuts and the last frame."""
    args = ["ffprobe", "-v", "error", "-protocol_whitelist", "file", *canvas_source._VIDEO_ARGS,
            "-select_streams", "v:0", "-show_entries", "stream=time_base,duration_ts:packet=pts",
            "-of", "json", str(path)]
    result = subprocess.run(args, capture_output=True, timeout=15, check=True)
    info = json.loads(result.stdout)
    stream = info["streams"][0]
    step = Fraction(stream["time_base"]) * FPS
    pts = sorted(int(p["pts"]) for p in info["packets"])
    if (result.stderr or len(pts) != count or int(stream["duration_ts"]) * step != count
            or any(t * step != i for i, t in enumerate(pts))):
        raise ValueError


def _sheet(payload, registered, master, original, licensed):
    review, local = payload["completed_review"], payload["local_intake"]
    clips = review["enriched_clips"]
    if (not 0 < len(clips) <= MAX_SHOTS or review["final_stale"] or review["source_name"] != "manual"
            or review["composed_from"] != graph.composition(review)
            or review["final_version"] != payload["last_video_id"] or local["scope"] != "internal_preview"
            or local["order_id"] != master["order_id"] or master["variable_timing"] or master["rotation"]
            or master["width"] * 16 != master["height"] * 9 or not set(local["sources"]) <= licensed):
        return

    def verified(path, name, frames):
        rel = resolve_output_relative_path(path)
        if Path(rel).name != name or rel not in registered:
            raise ValueError
        file = resolve_safe_asset_path(rel)
        digest = local["media"][rel]
        if canvas_source._sha(file, canvas_files.MAX_UPLOAD) != digest:
            raise ValueError
        _frames(file, frames)
        return digest

    cursor, shots = 0, []
    for n, clip in enumerate(clips, 1):
        take, = clip["versions"]
        inputs = take["inputs"]
        length = inputs["duration_sec"] * FPS
        count = round(length)
        sid = inputs.get("source_id")
        if (clip["clip_no"] != n or clip["current_version"] != 1 or take["n"] != 1
                or take["script"] != graph.script_version(clip) or not 0 < count <= 1800
                or abs(count - length) > 1e-6 or clip["duration_sec"] != inputs["duration_sec"]
                or (sid and n not in local["sources"][sid]["clip_nos"])):
            return
        digest = verified(take["path"], f"clip_{n:02d}_preview.mp4", count)
        start, end = round(cursor * 1000 / FPS), round((cursor + count) * 1000 / FPS)
        shots.append(dict(shot_id=f"S{n}", index=n-1, start_frame=cursor, end_frame=cursor + count,
                          start_ms=start, end_ms=end, duration_ms=end-start, take_sha256=digest,
                          scene_summary=clip["scene_summary"], script_narration=clip["narration_segment"],
                          source_id=sid, model=inputs.get("model"), take_version=take["n"]))
        cursor += count
    if (round(cursor * 1000 / FPS) != master["duration_ms"]
            or verified(payload["last_video_path"], "final.mp4", cursor) != master["media_sha256"]):
        return
    return dict(original=original, master_id=master["project_id"], master_asset=master["assets"]["final"]["id"],
                master_sha256=master["media_sha256"], master_version=master["version"],
                fps=FPS, shots=shots, adjustments={})


async def _link(ctx, row, view):
    src, _, brief = row
    draft = brief["draft"]
    original = draft.get("existing_ref")
    if (view["variant"] != "upload" or draft["path"] != "existing" or not original or len(original) > 16
            or draft["existing_grant_id"] != src.snapshot["import"]["grant_id"]):
        return
    permissions = set(src.snapshot["permissions"])
    licensed = {g["source_id"] for g in brief["scope"] if g["id"] in permissions}
    if not any(g["source_id"] == original and g["id"] == draft["existing_grant_id"]
               and g["kind"] == "manual" for g in brief["scope"]):
        return
    if saved := view.get("cut_sheet"):
        return saved
    owner = await ctx.db.get(WebProject, original)
    if (not owner or owner.workspace_id != ctx.ws or owner.conversation_id != "web:" + original
            or owner.status != "completed"):
        return
    state = await ctx.db.get(ConversationState, owner.conversation_id)
    if not state or owner.last_video_id != state.payload.get("last_video_id"):
        return
    assets = select(WebAsset.rel_path).filter_by(project_id=original, kind="video")
    registered = set((await ctx.db.execute(assets)).scalars())
    try:
        return await asyncio.to_thread(_sheet, state.payload, registered, view, original, licensed)
    except (KeyError, ValueError, TypeError, AttributeError, IndexError, ArithmeticError, OSError,
            subprocess.SubprocessError, HTTPException):
        # An unavailable ordinary project never denies access to an intact independent copy.
        return


async def project(principal, pid):
    view = await canvas.project(principal, pid)
    if not view["available"] or view["variant"] != "upload":
        return view
    async with connection.get_session_factory()() as db:
        ctx = await canvas._context(db, principal)
        row = await canvas._one(ctx, project_id=pid)
        sheet = await _link(ctx, row, view)
        if not sheet:
            return view
        oid = view["order_id"]
        order = await ctx.read_orders(oid, recheck_sources=True)
        master = await canvas._one(ctx, order_id=oid, project_id=sheet["master_id"])
        if not canvas._allowed(order, row):
            raise intake._not_found()
        if (not master or not canvas._allowed(order, master) or master[1].media_sha256 != sheet["master_sha256"]
                or master[0].snapshot["permissions"] != row[0].snapshot["permissions"]
                or master[0].brief_version != row[0].brief_version):
            return view
        latest = (await db.execute(select(DeliveryVersion.version).filter_by(
            workspace_id=ctx.ws, order_id=oid).order_by(DeliveryVersion.version.desc()).limit(1))).scalar_one()
        brief, status, _ = await canvas._brief(ctx, oid)
        view["editor"] = dict(**sheet, revision=order["revision"], link_hash=catalog.digest([pid, sheet]),
                              latest=latest, editable=(view["version"] == latest and status == "confirmed"
                                                       and brief == view["brief_version"]))
    return view


def _filter(shots, adjustments, width, height):
    # Split by integer frame index, never by accumulated rounded milliseconds.
    parts = ["[0:v]split=" + str(len(shots)) + "".join(f"[s{i}]" for i in range(len(shots)))]
    for i, shot in enumerate(shots):
        chain = [f"[s{i}]trim=start_frame={shot['start_frame']}:end_frame={shot['end_frame']}", "setpts=PTS-STARTPTS"]
        if a := adjustments.get(shot["shot_id"]):
            if a.zoom > 100:
                w, h = (2 * round(v * 50 / a.zoom) for v in (width, height))
                x, y = (2 * round(d * (100 + o) / 400) for d, o in ((width-w, a.x), (height-h, a.y)))
                chain += [f"crop={w}:{h}:{x}:{y}", f"scale={width}:{height}", "setsar=1"]
            chain.append(f"eq=brightness={a.brightness/100}:contrast={a.contrast/100}:saturation={a.saturation/100}")
        parts.append(",".join(chain) + f"[o{i}]")
    parts.append("".join(f"[o{i}]" for i in range(len(shots))) + f"concat=n={len(shots)}:v=1:a=0[out]")
    return ";".join(parts)


def _render(master, sheet, adjustments, folder):
    src, dst = folder / "master.mp4", folder / "refined.mp4"
    meta = master["assets"]["final"]
    with canvas_files.read_asset(master["workspace_id"], master["order_id"], master["fingerprint"],
                                 "final", meta, 0, meta["size"]) as data, src.open("xb") as out:
        shutil.copyfileobj(data, out)
    shots = sheet["shots"]
    args = ["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-protocol_whitelist", "file",
            *canvas_source._VIDEO_ARGS, "-i", str(src), "-filter_complex_threads", "2", "-filter_complex",
            _filter(shots, adjustments, master["width"], master["height"]), "-map", "[out]", "-map", "0:a:0?",
            "-map_metadata", "-1", "-c:a", "copy", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "4",
            "-crf", "15", "-preset", "veryfast", "-r", str(FPS), "-movflags", "+faststart", str(dst)]
    subprocess.run(args, check=True, capture_output=True, timeout=180)
    _frames(dst, shots[-1]["end_frame"])
    plan = canvas_source.inspect_mp4(dst)
    if any(plan.snapshot[k] != master[k] for k in ("duration_ms", "width", "height", "has_audio")):
        raise ValueError
    saved = {**sheet, "adjustments": {k: v.model_dump() for k, v in adjustments.items()}}
    timeline = [dict(kind="shot", shot_id=s["shot_id"], start_ms=s["start_ms"], end_ms=s["end_ms"]) for s in shots]
    rows = [dict(**s, type="local", role="shot", frame_role="unknown", frame=None, audio=None, clip=None,
                 narration=None, onscreen_text=None, missing=["clip", "frame", "audio"]) for s in shots]
    plan.snapshot.update(mode="shots", title="逐镜精修", cut_sheet=saved, shots=rows, timeline=timeline,
                         fingerprint=catalog.digest(["refine", saved, plan.hashes]),
                         warnings=["按原画布切点精修，字幕随画面调整，未分离干声。"])
    return plan


async def save(principal, oid, pid, body: Refine):
    digest = catalog.digest(["refine", oid, pid, body.model_dump()])
    factory = connection.get_session_factory()
    async with factory() as db:
        ctx = await canvas._context(db, principal, body)
        if replay := await canvas._replay(ctx, oid, body.request_id, digest):
            return replay
        row = await canvas._one(ctx, order_id=oid, project_id=pid)
        if (not row or row[0].brief_version != body.brief_version or row[1].version != body.parent_version
                or row[0].snapshot["source"]["variant"] != "upload"):
            raise intake._not_found()
        target = canvas.FileInput(**body.model_dump(include=set(canvas.Target.model_fields)),
                                  parent_version=body.parent_version, grant_id=row[0].snapshot["import"]["grant_id"])
        await canvas._check(ctx, oid, target)
    parent = await project(principal, pid)
    editor = parent.get("editor")
    if not editor or not editor["editable"] or editor["link_hash"] != body.link_hash:
        raise HTTPException(409, "分镜来源或最新稿已变化，请刷新工单")
    adjustments = body.adjustments
    if (not adjustments.keys() <= {s["shot_id"] for s in editor["shots"]}
            or any(a == Adjustment() or (a.zoom == 100 and (a.x or a.y)) for a in adjustments.values())
            or not adjustments or body.model_dump()["adjustments"] == editor["adjustments"]):
        raise HTTPException(422, "请调整有效镜头，恢复全部原值可直接查看原稿")
    master = await canvas.project(principal, editor["master_id"], require_intact=True)
    sheet = {k: v for k, v in editor.items() if k not in {"revision", "link_hash", "latest", "editable"}}
    try:
        with tempfile.TemporaryDirectory(prefix="merchant-edit-") as tmp:
            async with _RENDER:
                plan = await asyncio.to_thread(_render, master, sheet, adjustments, Path(tmp))
            async with factory() as db:
                ctx = await canvas._context(db, principal, target)
                if replay := await canvas._replay(ctx, oid, body.request_id, digest):
                    return replay
                live, existing, _, proof, checked = await canvas._binding(ctx, oid, target, plan, None)
                if canvas._permissions(live, target, plan.snapshot) != row[0].snapshot["permissions"]:
                    raise HTTPException(409, "精修稿制作许可发生变化，请核对工单")
                if existing:
                    raise HTTPException(409, f"相同精修已保存在 V{existing[1].version}，请从工单打开")
            confirm = canvas.Confirm(request_id=body.request_id, preview_hash=proof)
            return await canvas.commit_plan(principal, oid, target, confirm, digest, plan, existing, checked)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise HTTPException(503, "本机合成或帧数核验失败，请检查 FFmpeg 和存储空间") from None
