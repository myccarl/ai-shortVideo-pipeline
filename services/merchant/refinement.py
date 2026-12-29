"""Link a registered local edit to an identical commercial master, without mutating either."""
from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Annotated

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select

from db import connection
from db.models import ConversationState, DeliveryVersion, WebAsset, WebProject
from services.generation import graph
from services.generation.web_notifier import resolve_output_relative_path, resolve_safe_asset_path
from services.merchant import canvas, canvas_files, canvas_pictures, canvas_sequence, canvas_source, canvas_tracks, catalog, intake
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


FramePair = Annotated[list[int], Field(min_length=2, max_length=2)]


class Refine(canvas.Target):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{8,64}$")
    parent_version: int = Field(ge=1, lt=2**31-1)
    link_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    sequence: list[canvas_sequence.Slot] | None = Field(default=None, min_length=1, max_length=MAX_SHOTS)
    adjustments: dict[str, Adjustment] = Field(max_length=MAX_SHOTS)
    caption_times: dict[str, Annotated[list[FramePair], Field(min_length=1, max_length=MAX_SHOTS)]] = Field(default_factory=dict)
    caption_styles: dict[str, canvas_tracks.CaptionStyle] = Field(default_factory=dict, max_length=MAX_SHOTS)
    dialogue: dict[str, canvas_tracks.Dialogue] = Field(default_factory=dict, max_length=MAX_SHOTS)
    pictures: dict[str, canvas_pictures.Picture] = Field(default_factory=dict, max_length=MAX_SHOTS)
    media: dict[str, canvas_pictures.Media] = Field(default_factory=dict, max_length=MAX_SHOTS)
    soundtrack: canvas_tracks.Soundtrack = Field(default_factory=canvas_tracks.Soundtrack)
    recordings: dict[str, canvas_tracks.Recording] = Field(default_factory=dict, max_length=2*MAX_SHOTS)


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
        tracks = await asyncio.to_thread(canvas_tracks.attach, view, sheet)
        if tracks:
            sheet = {**sheet, **tracks}
        elif any(sheet.get(k) for k in ("dialogue", "caption_styles", "caption_times", "soundtrack", "music_hash")):
            # Do not allow a later picture edit to silently discard the voice or titles.
            return view
        pictures = await asyncio.to_thread(canvas_pictures.attach, view, sheet)
        if pictures:
            sheet = {**sheet, **pictures}
        elif sheet.get("pictures") or sheet.get("master_shots"):
            return view
        view["editor"] = dict(**sheet, revision=order["revision"], link_hash=catalog.digest([pid, sheet]),
                              latest=latest, editable=(view["version"] == latest and status == "confirmed"
                                                       and brief == view["brief_version"]))
    return view


def _filter(shots, adjustments, width, height, source="[0:v]", replacements=None):
    # Split by integer frame index, never by accumulated rounded milliseconds.
    parts = [source + "split=" + str(len(shots)) + "".join(f"[s{i}]" for i in range(len(shots)))]
    for i, shot in enumerate(shots):
        offset = shots[0]["start_frame"]
        a, b = shot["start_frame"] - offset, shot["end_frame"] - offset
        replacement = (replacements or {}).get(shot["shot_id"])
        if replacement:
            parts.append(f"[s{i}]nullsink")
            chain = [replacement + "setpts=PTS-STARTPTS"]
        else:
            chain = [f"[s{i}]trim=start_frame={a}:end_frame={b}", "setpts=PTS-STARTPTS"]
        if a := adjustments.get(shot["shot_id"]):
            if a.zoom > 100:
                w, h = (2 * round(v * 50 / a.zoom) for v in (width, height))
                x, y = (2 * round(d * (100 + o) / 400) for d, o in ((width-w, a.x), (height-h, a.y)))
                chain += [f"crop={w}:{h}:{x}:{y}", f"scale={width}:{height}", "setsar=1"]
            chain.append(f"eq=brightness={a.brightness/100}:contrast={a.contrast/100}:saturation={a.saturation/100}")
        parts.append(",".join(chain) + f"[o{i}]")
    parts.append("".join(f"[o{i}]" for i in range(len(shots))) + f"concat=n={len(shots)}:v=1:a=0[out]")
    return ";".join(parts)


def _render(master, sheet, body, folder, parent, audition):
    adjustments, edits = body.adjustments, body.dialogue
    src, dst = folder / "master.mp4", folder / "refined.mp4"
    # After a recut the video and the speech sections no longer share cut points.
    window = None
    join = audition.startswith("join-")
    if audition and audition != "all":
        sid = audition.removeprefix("join-")
        for i, shot in enumerate(sheet["shots"]):
            if shot["shot_id"] == sid:
                if not join:
                    window = shot
                elif i + 1 < len(sheet["shots"]):
                    window = dict(start_frame=shot["start_frame"], end_frame=sheet["shots"][i+1]["end_frame"])
                break
        if not window:
            raise intake._not_found()
    direct = window is not None and not join and "master_shots" not in sheet
    canvas_files.copy_asset(master, "final", src)
    shots = [window] if direct else sheet["shots"]
    sections = sheet.get("master_shots", shots)
    count = shots[-1]["end_frame"] - shots[0]["start_frame"]
    selected = {s["shot_id"]: edits[s["shot_id"]] for s in sections if s["shot_id"] in edits}
    sound = body.soundtrack
    soundtrack = sound.model_dump() if sound != canvas_tracks.Soundtrack() else {}
    same_cuts = sheet["shots"] == parent["editor"]["shots"]
    # Sound-only changes should keep the exact encoded picture, including existing transitions.
    dialogue = {k: v.model_dump() for k, v in edits.items()}
    same_dialogue = dialogue == sheet.get("dialogue", {})
    previous_times = sheet.pop("caption_times", {})
    times = body.caption_times
    if times:
        sheet["caption_times"] = times
    previous_styles = sheet.pop("caption_styles", {})
    styles = {k: v.model_dump() for k, v in body.caption_styles.items()}
    if styles:
        sheet["caption_styles"] = styles
    copy_picture = (not window and same_cuts and not body.media and styles == previous_styles
                    and times == previous_times
                    and {k: v.model_dump() for k, v in adjustments.items()} == sheet["adjustments"]
                    and {k: v.model_dump() for k, v in body.pictures.items()} == sheet.get("pictures", {})
                    and same_dialogue)
    audio = bool(soundtrack) or any(d.gain_db or d.mute or d.take for d in selected.values())
    takes = canvas_pictures.prepare(parent, sheet, shots, body, folder)
    reuse_audio = (audio and (same_cuts or not sound.effects) and soundtrack == sheet.get("soundtrack", {})
                   and parent["duration_ms"] == round(count * 1000 / FPS) and not audition and not body.recordings
                   and same_dialogue)
    if reuse_audio:
        audio = False
    regular = {sid: edit for sid, edit in selected.items() if sid not in takes or "master_shots" in sheet}
    text = not copy_picture and (bool(styles or times) or any(d.captions for d in regular.values()))
    if audio or text:
        names = (["plate.mp4"] if text else []) + (["voice.wav", "bed.wav"] if audio else [])
        if audio and (sound.music_db or sound.mute_music):
            names.append("music.wav")
        canvas_tracks.verify(master, sheet, folder, names)
    seek = ["-ss", str(shots[0]["start_frame"]/FPS), "-t", str(count/FPS)] if direct else []
    args = ["ffmpeg", "-v", "error", "-xerror", "-nostdin", *seek, "-protocol_whitelist", "file",
            *canvas_source._VIDEO_ARGS, "-i", str(src)]
    w, h = master["width"], master["height"]
    if not copy_picture:
        prefix, source = canvas_tracks.overlays(sections, sheet, regular, folder, w, h, args, seek)
        layers, replacements = canvas_pictures.layers(args, shots, sheet, takes, selected, folder, w, h)
    picture = "0:v:0"
    track = "0:a:0?"
    if copy_picture or reuse_audio:
        prior = folder / "previous.mp4"
        canvas_files.copy_asset(parent, "final", prior)
        prior_index = args.count("-i")
        args += ["-i", str(prior)]
        if copy_picture:
            picture = f"{prior_index}:v:0"
    if audio:
        canvas_tracks.mix(parent, sections, selected, body.recordings, folder, sound, shots)
        track = str(args.count("-i")) + ":a:0"
        args += ["-i", str(folder / "mix.wav")]
    elif reuse_audio:
        # Keep the exact parent mix and any voice takes needed for future edits.
        for key in canvas_tracks.recordings(selected, sound):
            canvas_files.copy_asset(parent, key, folder / (key + ".wav"))
        track = f"{prior_index}:a:0"
    if copy_picture or (not audition and not text and not adjustments and not takes and "master_shots" not in sheet):
        args += ["-map", picture, "-c:v", "copy"]
    else:
        captions, output = canvas_tracks.styled_captions(args, shots, sheet, dialogue, body.caption_styles, folder, w, h)
        args += ["-filter_complex_threads", "2", "-filter_complex",
                 prefix + layers + _filter(shots, adjustments, w, h, source, replacements) + captions, "-map", output,
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "4",
                 "-crf", "15", "-preset", "veryfast", "-r", str(FPS)]
    if window and not direct:
        count = window["end_frame"] - window["start_frame"]
        args += ["-ss", str(window["start_frame"]/FPS), "-t", str(count/FPS)]
    resize_audio = master["has_audio"] and not reuse_audio and "master_shots" in sheet and (
        shots[-1]["end_frame"] != sections[-1]["end_frame"])
    if resize_audio:
        samples = shots[-1]["end_frame"] * canvas_tracks.SAMPLES
        args += ["-af", f"apad=whole_len={samples},atrim=end_sample={samples}"]
    args += ["-map", track, "-map_metadata", "-1", "-c:a"]
    args += ["aac", "-b:a", "192k"] if audio or audition or resize_audio else ["copy"]
    args += ["-movflags", "+faststart", str(dst)]
    subprocess.run(args, check=True, capture_output=True, timeout=180)
    _frames(dst, count)
    plan = canvas_source.inspect_mp4(dst)
    if (plan.snapshot["duration_ms"] != round(count * 1000 / FPS)
            or any(plan.snapshot[k] != master[k] for k in ("width", "height", "has_audio"))):
        raise ValueError
    if audition:
        return dst.read_bytes()
    saved = {**sheet, "adjustments": {k: v.model_dump() for k, v in adjustments.items()}}
    if "pictures_hash" in saved:
        saved["pictures"] = {k: v.model_dump() for k, v in body.pictures.items()}
        for sid, file in takes.items():
            key = "picture_" + sid
            plan.files[key] = file
            plan.hashes[key] = canvas_source._sha(file)
            plan.snapshot["dependencies"].append(key)
    saved.pop("soundtrack", None)
    if soundtrack:
        saved["soundtrack"] = soundtrack
    if "cues" in saved:
        saved["dialogue"] = dialogue
        for key, digest in canvas_tracks.recordings(edits, sound).items():
            plan.files[key] = folder / (key + ".wav")
            plan.hashes[key] = digest
            plan.snapshot["dependencies"].append(key)
    timeline = [dict(kind="shot", shot_id=s["shot_id"], start_ms=s["start_ms"], end_ms=s["end_ms"]) for s in shots]
    rows = [dict(**s, type="local", role="shot", frame_role="unknown", frame=None, audio=None, clip=None,
                 narration=None, onscreen_text=None, missing=["clip", "frame", "audio"]) for s in shots]
    for row in rows:
        sid = row["shot_id"]
        if sid in takes:
            key = "picture_" + sid
            row.update(clip=key, clip_method="local_motion", source_status={"clip": "verified"},
                       missing=["frame", "audio"], picture=saved["pictures"][sid],
                       picture_sha256=plan.hashes[key], clip_duration_ms=row["duration_ms"])
        if "cues" in saved:
            edit = saved["dialogue"].get(sid, {})
            row["caption_cues"] = canvas_sequence.cues(saved, row, saved["dialogue"])
            row["onscreen_text"] = "\n".join(c["text"] for c in row["caption_cues"] if c["text"])
            row["onscreen_status"] = "derived"
            if "master_shots" in sheet:
                active = [s for s in sections if s["start_frame"] < row["end_frame"]
                          and s["end_frame"] > row["start_frame"]]
                row["voice_sections"] = [s["shot_id"] for s in active]
                row["script_narration"] = " / ".join(s["script_narration"] for s in active if s["script_narration"])
            else:
                row["voice_edit"] = edit
    plan.snapshot.update(mode="shots", title="逐镜精修", cut_sheet=saved, shots=rows, timeline=timeline,
                         fingerprint=catalog.digest(["refine", saved, plan.hashes]),
                         warnings=["音效随画面移动，字幕、旁白和配乐保持原时间，请核对混音。" if soundtrack else
                                   "已调整画面时间线，字幕和声音保持原时间，请核对衔接。" if "master_shots" in sheet else
                                   "已按分轨精修，请复核字幕、口播和音量。" if edits else
                                   "按原画布切点精修，字幕随画面调整。"])
    return plan


async def save(principal, oid, pid, body: Refine, *, audition=""):
    # Keep old picture-only request receipts replayable. Do not serialize voice bytes into the digest payload.
    request = body.model_dump(exclude={"recordings", "media"}, exclude_none=True)
    if body.soundtrack == canvas_tracks.Soundtrack():
        request.pop("soundtrack")
    if not body.pictures and not body.media:
        request.pop("pictures")
    elif body.media:
        request["media"] = {k: [m.authorized, catalog.digest(m.data)] for k, m in body.media.items()}
    if not body.caption_times:
        request.pop("caption_times")
    if not body.caption_styles:
        request.pop("caption_styles")
    if not body.dialogue and not body.recordings:
        request.pop("dialogue")
    elif body.recordings:
        request["recordings"] = {k: [r.authorized, catalog.digest(r.wav)] for k, r in body.recordings.items()}
    digest = catalog.digest(["refine", oid, pid, request])
    factory = connection.get_session_factory()
    async with factory() as db:
        ctx = await canvas._context(db, principal, body)
        if not audition and (replay := await canvas._replay(ctx, oid, body.request_id, digest)):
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
    previous = editor
    editor = canvas_sequence.arrange(previous, body.sequence)
    reordered = previous is not editor
    if reordered and not audition and editor["shots"][-1]["end_ms"] > row[2]["timeline"]["limit_ms"]:
        raise HTTPException(422, "成片超过工单约定时长，请先重新核对")
    adjustments = body.adjustments
    canvas_tracks.validate(editor, body)
    canvas_pictures.validate(editor, body)
    unchanged = not reordered and all(request.get(key, {}) == editor.get(key, {})
                                     for key in ("adjustments", "dialogue", "pictures", "soundtrack", "caption_styles", "caption_times"))
    original = not (request.get("soundtrack") or adjustments or body.dialogue or body.pictures
                    or body.caption_styles or body.caption_times or editor.get("master_shots"))
    if (not adjustments.keys() <= {s["shot_id"] for s in editor["shots"]}
            or any(a == Adjustment() or (a.zoom == 100 and (a.x or a.y)) for a in adjustments.values())
            or (not audition and (unchanged or original))):
        raise HTTPException(422, "请调整有效镜头，恢复全部原值可直接查看原稿")
    master = await canvas.project(principal, editor["master_id"], require_intact=True)
    sheet = {k: v for k, v in editor.items() if k not in {"revision", "link_hash", "latest", "editable"}}
    try:
        with tempfile.TemporaryDirectory(prefix="merchant-edit-") as tmp:
            async with _RENDER:
                plan = await asyncio.to_thread(_render, master, sheet, body, Path(tmp), parent, audition)
            if audition:
                await canvas.project(principal, pid, require_intact=True)
                async with factory() as db:
                    ctx = await canvas._context(db, principal, target)
                    await canvas._check(ctx, oid, target)
                return plan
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
