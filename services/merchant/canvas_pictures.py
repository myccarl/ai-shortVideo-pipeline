"""Private, local camera moves and replacement takes for registered commercial edits."""
from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from PIL import Image, ImageOps
from pydantic import Field

from services.merchant import canvas_files, canvas_sequence, canvas_source, canvas_tracks, catalog, footage
from services.merchant.contracts import Form

FPS = 30
MAX_INPUT = 24 * 1024**2
MOVIES = ("background.mp4", "titles.mov", "marks.mov")


class Picture(Form):
    source: Literal["original", "photo", "image", "video"]
    motion: Literal["still", "push", "pull", "left", "right"]
    amount: int = Field(ge=0, le=25)
    zoom: int = Field(ge=100, le=135)
    x: int = Field(ge=-100, le=100)
    y: int = Field(ge=-100, le=100)
    start_ms: int = Field(ge=0, le=600000)
    digest: str = Field(pattern=r"^(?:[a-f0-9]{64})?$")


class Media(Form):
    data: str = Field(min_length=4, max_length=MAX_INPUT * 4 // 3)
    authorized: bool


def _identity(view, sheet):
    return dict(**canvas_tracks._identity(view, sheet), tracks=sheet["tracks_hash"])


def _folder(identity, create=False):
    return canvas_files._folder(identity["workspace"], identity["order"],
                                catalog.digest(["pictures-v1", identity]), create=create)


def _manifest(identity):
    with footage._private_file(_folder(identity) / "pictures.json", 256*1024) as f:
        meta = json.load(f)
    if meta["identity"] != identity or not set(MOVIES) <= meta["hashes"].keys():
        raise ValueError
    return meta


def _photo(path, dest=None):
    try:
        with Image.open(path, formats=["JPEG", "PNG"]) as im:
            if min(im.size) < 2 or im.width * im.height > 24000000 or getattr(im, "is_animated", False):
                raise ValueError
            im.load()
            if dest:
                ImageOps.exif_transpose(im).convert("RGB").save(dest, "PNG")
    except (OSError, Image.DecompressionBombError, ValueError):
        raise HTTPException(422, "请选择有效的 JPG 或 PNG 静态图片，最多 2400 万像素") from None


def install(view, source: Path, photos: dict[str, str]):
    """Offline producer supplies the original timeline, two transparent title passes and ledger hashes."""
    from services.merchant.refinement import _frames
    sheet = view["editor"]
    if not view["available"] or not sheet["editable"] or sheet["fps"] != FPS or not sheet.get("cues"):
        raise ValueError("需要已登记字幕分轨的最新工作稿")
    identity = _identity(view, sheet)
    root = _folder(identity, True)
    count = sheet["shots"][-1]["end_frame"]
    if not photos.keys() <= {s["source_id"] for s in sheet["shots"] if s.get("source_id")}:
        raise ValueError("原图未绑定本单分镜")
    hashes = {}
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        staged = Path(tmp) / "pictures"
        staged.mkdir(mode=0o700)
        for digest in set(photos.values()):
            if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise ValueError
            name = digest + ".jpg"
            canvas_files._copy_verified(source / name, staged / name, digest)
            _photo(staged / name)
            hashes[name] = digest
        for name in MOVIES:
            path = staged / name
            hashes[name] = canvas_source._sha(source / name, canvas_files.MAX_UPLOAD)
            canvas_files._copy_verified(source / name, path, hashes[name])
            _frames(path, count)
            info = json.loads(subprocess.check_output([
                "ffprobe", "-v", "error", "-protocol_whitelist", "file", *canvas_source._VIDEO_ARGS,
                "-show_entries", "stream=codec_name,width,height,pix_fmt", "-of", "json", str(path)], timeout=15))
            stream, = info["streams"]
            if (stream["width"] != view["width"] or stream["height"] != view["height"]
                    or (stream["codec_name"], stream["pix_fmt"]) !=
                    (("h264", "yuv420p") if name == MOVIES[0] else ("qtrle", "argb"))):
                raise ValueError("原画面或透明图层与母版规格不符")
        meta = dict(identity=identity, hashes=hashes, photos=photos)
        (staged / "pictures.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        if root.exists():
            if _manifest(identity) != meta:
                raise ValueError("已有不同的画面素材，不可覆盖")
        else:
            staged.rename(root)
    return catalog.digest(meta)


def attach(view, sheet):
    if not sheet.get("tracks_hash"):
        return
    try:
        meta = _manifest(_identity(view, sheet))
        digest = catalog.digest(meta)
        if sheet.get("pictures_hash", digest) != digest:
            return
        return dict(pictures_hash=digest, photo_origins=[s["shot_id"] for s in sheet.get("master_shots", sheet["shots"])
                    if s.get("source_id") in meta["photos"]], photo_shots=[s["shot_id"] for s in sheet["shots"]
                    if s.get("source_id") in meta["photos"]])
    except (KeyError, ValueError, OSError, TypeError, HTTPException):
        return


def validate(editor, body):
    pictures, media = body.pictures, body.media
    previous = editor.get("pictures", {})
    if previous and "pictures" not in body.model_fields_set:
        raise HTTPException(409, "请刷新画布后核对已采用的镜头")
    if (not media.keys() <= pictures.keys() or sum(len(m.data) for m in media.values()) > MAX_INPUT * 4 // 3
            or not pictures.keys() <= {s["shot_id"] for s in editor["shots"]}
            or (pictures and not editor.get("pictures_hash"))):
        raise HTTPException(422, "请核对镜头、画面分轨和替换文件大小")
    for sid, p in pictures.items():
        external = p.source in ("image", "video")
        if (external != bool(p.digest) or (p.motion == "still") != (p.amount == 0)
                or (p.start_ms and p.source != "video")
                or (p.source == "photo" and sid not in editor["photo_shots"])
                or (p.source == "original" and p.motion == "still" and p.zoom == 100)):
            raise HTTPException(422, "请核对原图、取景和运镜参数")
        if sid in media:
            if not external or not media[sid].authorized:
                raise HTTPException(422, "请确认替换画面在本单内部制作许可范围内")
        elif external and p.model_dump() != previous.get(sid):
            raise HTTPException(422, "更改导入镜头时请重新选择已获许可的文件")


def _motion(p, w, h, count, photo):
    # Sample a smoothstep trajectory at frame centres, with no freeze or speed change.
    t = f"(on/{max(1, count-1)})"
    ease = f"({t}*{t}*(3-2*{t}))"
    z, x, y = str(p.zoom/100), str((p.x+100)/200), str((p.y+100)/200)
    if p.motion in ("push", "pull"):
        curve = ease if p.motion == "push" else f"(1-{ease})"
        z += f"+{p.amount/100}*{curve}"
    elif p.motion in ("left", "right"):
        z += f"+{p.amount/100}"
        x = ease if p.motion == "right" else f"(1-{ease})"
    # Oversample before zoompan to avoid staircase motion on a slow push.
    factor = 1 if p.motion == "still" else 3 if photo else 2
    a, b = w * factor, h * factor
    return (f"crop='min(iw,ih*{w}/{h})':'min(ih,iw*{h}/{w})':"
            f"(iw-ow)*{(p.x+100)/200}:(ih-oh)*{(p.y+100)/200}:exact=1,"
            f"scale={a}:{b}:flags=lanczos,"
            "format=yuv444p,"
            f"zoompan=z='{z}':x='(iw-iw/zoom)*{x}':y='(ih-ih/zoom)*{y}':"
            f"d={count if photo else 1}:s={w}x{h}:fps={FPS},setsar=1")


def _generate(p, shot, source, dest, w, h):
    from services.merchant.refinement import _frames
    count = shot["end_frame"] - shot["start_frame"]
    photo = p.source in ("photo", "image")
    if photo:
        normalized = dest.with_suffix(".png")
        _photo(source, normalized)
        inputs = ["-i", str(normalized)]
        before = ""
    else:
        start = shot.get("source_frame", shot["start_frame"])/FPS if p.source == "original" else p.start_ms/1000
        if p.source == "video":
            try:
                info = footage._probe(source)
            except (ValueError, KeyError, ArithmeticError, subprocess.CalledProcessError):
                raise HTTPException(422, "请选用可解码的 H.264 视频") from None
            if info["duration_ms"] < p.start_ms + count * 1000 // FPS:
                raise HTTPException(422, "所选视频区间短于本镜")
        inputs = ["-ss", str(start), *canvas_source._VIDEO_ARGS, "-i", str(source)]
        available = shot.get("source_end", shot["end_frame"]) - round(start * FPS) if p.source == "original" else count
        before = f"fps={FPS},trim=end_frame={min(count, available)},tpad=stop_mode=clone:stop={max(0, count-available)},"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
                    *inputs, "-an", "-map_metadata", "-1", "-filter_threads", "2", "-vf",
                    before + _motion(p, w, h, count, photo), "-frames:v", str(count),
                    "-c:v", "libx264", "-threads", "4", "-crf", "13", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", "-colorspace", "bt709", str(dest)],
                   timeout=120, capture_output=True, check=True)
    _frames(dest, count)


def prepare(parent, sheet, shots, body, folder):
    """Return normalized silent takes. Carried takes always use the exact adopted bytes."""
    selected = [s for s in shots if s["shot_id"] in body.pictures]
    joined = canvas_sequence.transition_shots(shots)
    moved = any(s["shot_id"] not in body.pictures and (needs_source(s) or s["shot_id"] in joined) for s in shots)
    if not selected and not moved:
        return {}
    identity = _identity(parent, sheet)
    try:
        meta = _manifest(identity)
    except (OSError, ValueError, KeyError, HTTPException):
        raise HTTPException(409, "画面分轨缺失，请核对母版与备份") from None
    if catalog.digest(meta) != sheet["pictures_hash"]:
        raise HTTPException(409, "画面分轨已变化，请刷新画布")

    def private(name):
        dest = folder / name
        if not dest.exists():
            try:
                canvas_files._copy_verified(_folder(identity) / name, dest, meta["hashes"][name])
            except (KeyError, OSError, HTTPException):
                raise HTTPException(409, "画面素材缺失或内容变化，请核对母版与备份") from None
        return dest

    private("titles.mov")
    if moved:
        private("background.mp4")
    if body.caption_times or body.caption_styles or any(d.captions for d in body.dialogue.values()):
        private("marks.mov")
    previous = {s["shot_id"]: s for s in parent["editor"]["shots"]}
    result = {}
    for shot in selected:
        sid = shot["shot_id"]
        p = body.pictures[sid]
        key = "picture_" + sid
        dest = folder / (key + ".mp4")
        if p.model_dump() == sheet.get("pictures", {}).get(sid) and sid not in body.media:
            old = previous[sid]
            count = shot["end_frame"] - shot["start_frame"]
            if count == old["end_frame"] - old["start_frame"] and (
                    p.source != "original" or shot.get("source_frame") == old.get("source_frame")):
                canvas_files.copy_asset(parent, key, dest)
                result[sid] = dest
                continue
            if p.source in ("image", "video"):
                # Imported originals are private to the upload. Resize the frozen take.
                prior = folder / ("prior_" + sid + ".mp4")
                canvas_files.copy_asset(parent, key, prior)
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(prior), "-an",
                                "-vf", "tpad=stop_mode=clone:stop=-1", "-frames:v", str(count),
                                "-c:v", "libx264", "-preset", "veryfast", "-crf", "13", str(dest)],
                               timeout=120, check=True, capture_output=True)
                result[sid] = dest
                continue
        if p.source == "original":
            source = private("background.mp4")
        elif p.source == "photo":
            source = private(meta["photos"][shot["source_id"]] + ".jpg")
        else:
            source = folder / ("input_" + sid + ".mp4" if p.source == "video" else "input_" + sid + ".img")
            try:
                data = base64.b64decode(body.media[sid].data, validate=True)
                if hashlib.sha256(data).hexdigest() != p.digest:
                    raise ValueError
            except ValueError:
                raise HTTPException(422, "替换画面与选定文件不一致") from None
            source.write_bytes(data)
        _generate(p, shot, source, dest, parent["width"], parent["height"])
        result[sid] = dest
    return result


def needs_source(shot):
    return "source_frame" in shot and (shot["start_frame"] != shot["source_frame"]
                                       or shot["end_frame"] > shot["source_end"])


def layers(args, shots, sheet, takes, edits, folder, w, h):
    """Composite the original transparent titles at the original times, after camera movement."""
    inputs, graph = {}, []
    sections = sheet.get("master_shots", sheet["shots"])
    joined = canvas_sequence.transition_shots(shots)
    clean = {}
    for shot in shots:
        sid = shot["shot_id"]
        if sid not in takes and not needs_source(shot) and sid not in joined:
            continue
        start, end = shot["start_frame"], shot["end_frame"]
        count = end - start
        i = args.count("-i")
        picture = f"[{i}:v]"
        if sid in takes:
            args += ["-threads", "1", "-i", str(takes[sid])]
        else:
            actual = min(count, shot["source_end"] - shot["source_frame"])
            args += ["-threads", "1", "-ss", str(shot["source_frame"]/FPS), "-i", str(folder / "background.mp4")]
            graph.append(f"{picture}trim=end_frame={actual},setpts=PTS-STARTPTS,"
                         f"tpad=stop_mode=clone:stop={count-actual}[{sid}base]")
            picture = f"[{sid}base]"
        clean[sid] = picture
    canvas_sequence.transitions(graph, shots, clean, FPS)
    for shot in shots:
        sid = shot["shot_id"]
        if sid not in clean:
            continue
        picture = clean[sid]
        start, end = shot["start_frame"], shot["end_frame"]
        count = end - start
        if start >= sections[-1]["end_frame"]:
            inputs[sid] = picture
            continue
        i = args.count("-i")
        seek = ["-threads", "1", "-ss", str(start/FPS), "-t", str(count/FPS)]
        args += [*seek, "-i", str(folder / "titles.mov")]
        changes = list(canvas_tracks.caption_changes(sections, sheet, edits, (start, end)))
        full = f"[{sid}full]"
        titles = f"{picture}[{i}:v]overlay=eof_action=pass"
        if not changes:
            graph.append(titles + full)
            inputs[sid] = full
            continue
        args += [*seek, "-i", str(folder / "marks.mov")]
        windows = "+".join(window for window, _ in changes)
        graph.append(f"{titles}:enable='not({windows})'{full}")
        active = f"[{sid}marked]"
        graph.append(f"{full}[{i+1}:v]overlay=eof_action=pass:enable='{windows}'{active}")
        labels, inputs[sid] = canvas_tracks.draw_captions(args, active, changes, folder, w, h)
        if labels:
            graph.append(labels.rstrip(";"))
    return "".join(part + ";" for part in graph), inputs
