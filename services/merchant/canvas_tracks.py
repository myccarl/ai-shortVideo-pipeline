"""Optional private edit tracks for local 30 fps commercial masters.

An offline producer installs a silent caption-free plate plus the two post-fader
stems. The browser gets cue intervals and rendered auditions, never raw stems.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import tempfile
import wave
from pathlib import Path
from typing import Literal

import numpy as np
import soundfile as sf
from fastapi import HTTPException
from PIL import Image, ImageDraw, ImageFont
from pydantic import Field

from services.merchant import canvas_files, canvas_sequence, canvas_source, catalog, footage
from services.merchant.contracts import Form

SAMPLES = 1600
RATE = 48000
FILES = ("plate.mp4", "voice.wav", "bed.wav")
MAX_WAV = 12 * 1024 * 1024


class Cue(Form):
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=80)


class CaptionStyle(Form):
    preset: Literal["white", "warm", "box"] = "white"
    size: int = Field(default=100, ge=50, le=200)
    x: int = Field(default=50, ge=0, le=100)
    y: int = Field(default=75, ge=0, le=100)


class Dialogue(Form):
    captions: dict[str, str] = Field(default_factory=dict, max_length=64)
    gain_db: int = Field(default=0, ge=-18, le=6)
    mute: bool = False
    # SHA of a licensed PCM WAV. The bytes are held in the private version bundle.
    take: str = Field(default="", pattern=r"^(?:[0-9a-f]{64})?$")


class Effect(Form):
    take: str = Field(pattern=r"^[0-9a-f]{64}$")
    gain_db: int = Field(default=0, ge=-48, le=6)
    offset_frames: int = Field(default=0, ge=0)


class Soundtrack(Form):
    music_db: int = Field(default=0, ge=-30, le=6)
    mute_music: bool = False
    effects: dict[str, Effect] = Field(default_factory=dict)


class Recording(Form):
    wav: str = Field(min_length=60, max_length=MAX_WAV)
    authorized: bool


def _identity(view, sheet):
    return dict(workspace=view["workspace_id"], order=view["order_id"], master=sheet["master_id"],
                sha256=sheet["master_sha256"], original=sheet["original"],
                cuts=[[s["shot_id"], s["start_frame"], s["end_frame"], s["take_sha256"]] for s in sheet.get("master_shots", sheet["shots"])])


def _folder(identity, create=False):
    return canvas_files._folder(identity["workspace"], identity["order"],
                                catalog.digest(["local-dialogue-v1", identity]), create=create)


def _intervals(items, length):
    result, end = [], 0
    if not isinstance(items, list) or len(items) > 64:
        raise ValueError
    for item in items:
        cue = Cue.model_validate(item)
        if not end <= cue.start_frame < cue.end_frame <= length:
            raise ValueError
        result.append(cue.model_dump())
        end = cue.end_frame
    return result


def _check_stem(path, count):
    with sf.SoundFile(path) as f:
        if f.format != "WAV" or f.samplerate != RATE or len(f) != count*SAMPLES or f.channels != 2:
            raise ValueError("分轨须为同长的 48 kHz 双声道 WAV")
        for data in f.blocks(blocksize=RATE):
            if not np.isfinite(data).all():
                raise ValueError("音频样本异常")


def install_music(view, source: Path):
    """Add the exact post-fader music component of a registered bed, without changing its manifest."""
    sheet = view["editor"]
    identity = _identity(view, sheet)
    root = _folder(identity)
    if not view["available"] or catalog.digest(_manifest(identity)) != sheet["tracks_hash"]:
        raise ValueError("请核对原分轨")
    digest = canvas_source._sha(source, canvas_files.MAX_UPLOAD)
    music = root / "music.wav"
    if music.exists():
        if canvas_source._sha(music) != digest:
            raise ValueError("已有不同的配乐分轨")
        return digest
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        staged = Path(tmp) / "music.wav"
        canvas_files._copy_verified(source, staged, digest)
        _check_stem(staged, sheet.get("master_shots", sheet["shots"])[-1]["end_frame"])
        staged.rename(music)
    return digest


def install(view, source: Path):
    """Local operator only. The supplied view is the authenticated master project response."""
    from services.merchant.refinement import _frames
    sheet = view["editor"]
    if (not view["available"] or view["project_id"] != sheet["master_id"] or not view["has_audio"]
            or sheet["master_sha256"] != view["media_sha256"] or sheet["fps"] != 30):
        raise ValueError("需要匹配的有声商业母版")
    identity = _identity(view, sheet)
    root = _folder(identity, True)
    count = sheet["shots"][-1]["end_frame"]
    cues = _intervals(json.loads((source / "cues.json").read_text(encoding="utf-8")), count)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        staged = Path(tmp) / "tracks"
        staged.mkdir(mode=0o700)
        hashes = {}
        for name in FILES:
            hashes[name] = canvas_source._sha(source / name, canvas_files.MAX_UPLOAD)
            canvas_files._copy_verified(source / name, staged / name, hashes[name])
        video = staged / FILES[0]
        info = canvas_source.inspect_mp4(video).snapshot
        if (info["has_audio"] or info["rotation"] or info["variable_timing"]
                or any(info[k] != view[k] for k in ("width", "height", "duration_ms"))):
            raise ValueError("净画面规格不符")
        _frames(video, count)
        for name in FILES[1:]:
            _check_stem(staged / name, count)
        meta = dict(identity=identity, hashes=hashes, cues=cues)
        (staged / "tracks.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        if root.exists():
            if _manifest(identity) != meta:
                raise ValueError("已有不同的分轨记录，拒绝覆盖")
        else:
            staged.rename(root)
    return catalog.digest(meta)


def _manifest(identity):
    with footage._private_file(_folder(identity) / "tracks.json", 256 * 1024) as f:
        meta = json.load(f)
    if meta["identity"] != identity or set(meta["hashes"]) != set(FILES):
        raise ValueError
    return meta


def attach(view, sheet):
    """Intersect cues with shots. Editing one side of a crossing never changes its neighbour."""
    try:
        identity = _identity(view, sheet)
        meta = _manifest(identity)
        # Optional post-fader music is already part of bed.wav. Leave old track manifests intact.
        music = _folder(identity) / "music.wav"
        music_hash = canvas_source._sha(music) if music.exists() else None
        if sheet.get("music_hash", music_hash) != music_hash:
            return
        digest = catalog.digest(meta)
        if sheet.get("tracks_hash", digest) != digest:
            return
        sections = sheet.get("master_shots", sheet["shots"])
        cues = _intervals(meta["cues"], sections[-1]["end_frame"])
    except (KeyError, OSError, ValueError, TypeError, HTTPException):
        return
    slots = {}
    for s in sections:
        start, end = s["start_frame"], s["end_frame"]
        rows = [dict(id=f"C{i}", start_frame=max(start, c["start_frame"]), end_frame=min(end, c["end_frame"]),
                     text=c["text"], crossing=c["start_frame"] < start or c["end_frame"] > end)
                for i, c in enumerate(cues, 1) if c["start_frame"] < end and c["end_frame"] > start]
        slots[s["shot_id"]] = rows or [dict(id="C0", start_frame=start, end_frame=end, text="", crossing=False)]
    tracks = dict(tracks_hash=digest, cues=slots)
    if music_hash:
        tracks["music_hash"] = music_hash
    return tracks


def verify(view, sheet, folder, names):
    try:
        identity = _identity(view, sheet)
        meta = _manifest(identity)
        if catalog.digest(meta) != sheet["tracks_hash"]:
            raise ValueError
        if "music.wav" in names:
            meta["hashes"]["music.wav"] = sheet["music_hash"]
        for name in names:
            canvas_files._copy_verified(_folder(identity) / name, folder / name, meta["hashes"][name])
    except (KeyError, ValueError, OSError, HTTPException):
        raise HTTPException(409, "分轨文件缺失或内容变化，请核对母版与备份") from None


def _validate_times(editor, times):
    remaining = set(times)
    for section in editor.get("master_shots", editor["shots"]):
        sid = section["shot_id"]
        previous = section["start_frame"]
        for cue in editor.get("cues", {}).get(sid, []):
            key = sid + "." + cue["id"]
            remaining.discard(key)
            for start, end in times.get(key, [(cue["start_frame"], cue["end_frame"])]):
                if not previous <= start < end <= section["end_frame"]:
                    raise HTTPException(422, "字幕须按顺序显示在原时间段内，至少一帧且不能重叠")
                previous = end
    if remaining:
        raise HTTPException(422, "请核对字幕分轨和字幕编号")


def validate(editor, body):
    edits, uploads = body.dialogue, body.recordings
    original = editor.get("dialogue", {})
    if original and "dialogue" not in body.model_fields_set:
        raise HTTPException(409, "请刷新画布后核对已保存的字幕与配音")
    sound = body.soundtrack
    saved = editor.get("soundtrack", {})
    if saved and "soundtrack" not in body.model_fields_set:
        raise HTTPException(409, "请刷新画布后核对已保存的配乐与音效")
    if (sound.music_db or sound.mute_music) and not editor.get("music_hash"):
        raise HTTPException(422, "母版未登记独立配乐")
    lengths = {s["shot_id"]: s["end_frame"] - s["start_frame"] for s in editor["shots"]}
    if editor.get("caption_times") and "caption_times" not in body.model_fields_set:
        raise HTTPException(409, "请刷新画布后核对已保存的字幕时间")
    if body.caption_times:
        _validate_times(editor, body.caption_times)
    if editor.get("caption_styles") and "caption_styles" not in body.model_fields_set:
        raise HTTPException(409, "请刷新画布后核对已保存的字幕样式")
    if body.caption_styles and (not editor.get("cues") or not body.caption_styles.keys() <= lengths.keys()):
        raise HTTPException(422, "请核对字幕分轨和镜头编号")
    for sid, fx in sound.effects.items():
        if not editor.get("cues") or fx.offset_frames >= lengths.get(sid, 0):
            raise HTTPException(422, "音效起点必须在当前镜头内")
        if "fx_" + sid in uploads:
            if not uploads["fx_" + sid].authorized:
                raise HTTPException(422, "请确认音效已获本单内部制作许可")
        elif fx.take != saved.get("effects", {}).get(sid, {}).get("take"):
            raise HTTPException(422, "音效与当前稿不匹配")
    if (not uploads.keys() <= edits.keys() | {"fx_" + sid for sid in sound.effects} or (edits and not editor.get("cues"))
            or sum(len(r.wav) for r in uploads.values()) > MAX_WAV):
        raise HTTPException(422, "请核对分轨和录音大小")
    for sid, edit in edits.items():
        if sid not in editor["cues"] or edit == Dialogue() or (edit.mute and edit.gain_db):
            raise HTTPException(422, "无效的分镜声音参数")
        slots = {s["id"]: s["text"] for s in editor["cues"][sid]}
        for key, text in edit.captions.items():
            if (key not in slots or text == slots[key] or len(text) > 32 or not text.isprintable()
                    or text != text.strip()):
                raise HTTPException(422, "请核对字幕区间，每条最多 32 个可见字符")
        if sid in uploads:
            if not edit.take or not uploads[sid].authorized:
                raise HTTPException(422, "请确认替换录音已获本单内部制作许可")
        elif edit.take and edit.take != original.get(sid, {}).get("take"):
            raise HTTPException(422, "替换录音与当前稿不匹配")


def recordings(edits, sound):
    return {**{"dub_" + sid: edit.take for sid, edit in edits.items() if edit.take},
            **{"fx_" + sid: fx.take for sid, fx in sound.effects.items()}}


def _take(parent, sid, digest, uploads, folder, samples=None):
    key = "dub_" + sid if samples is not None else sid
    try:
        if sid in uploads:
            data = base64.b64decode(uploads[sid].wav, validate=True)
        else:
            meta = parent["assets"][key]
            with canvas_files.read_asset(parent["workspace_id"], parent["order_id"], parent["fingerprint"],
                                         key, meta, 0, meta["size"]) as f:
                data = f.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError
        with wave.open(io.BytesIO(data)) as audio:
            n, channels = audio.getnframes(), audio.getnchannels()
            if (audio.getframerate() != RATE or audio.getsampwidth() != 2 or channels not in (1, 2)
                    or not n or (samples is not None and n > samples)):
                raise ValueError
            pcm = np.frombuffer(audio.readframes(n), dtype="<i2").reshape(n, channels) / 32768.
        if not pcm.any():
            raise ValueError
        (folder / (key + ".wav")).write_bytes(data)
        return pcm
    except (KeyError, ValueError, wave.Error, EOFError):
        if samples is None:
            raise HTTPException(422, "音效须为 48 kHz、16 位单声道或双声道 PCM WAV") from None
        raise HTTPException(422, f"{sid} 录音须为 48 kHz、16 位单声道或双声道 PCM WAV，时长不能超过本镜") from None


def _fade(pcm):
    ramp = np.linspace(0, 1, min(144, len(pcm)//2))[:, None]
    pcm[:len(ramp)] *= ramp
    pcm[len(pcm)-len(ramp):] *= ramp[::-1]


def mix(parent, shots, edits, uploads, folder, sound=None, cuts=None):
    """Dialogue and music use the master clock. Effects follow the current picture cuts."""
    sound = sound or Soundtrack()
    cuts = cuts or shots
    voice, bed = (sf.read(folder / name, always_2d=True)[0] for name in FILES[1:])
    for shot in shots:
        sid = shot["shot_id"]
        edit = edits.get(sid)
        if not edit:
            continue
        a, b = shot["start_frame"] * SAMPLES, shot["end_frame"] * SAMPLES
        segment = voice[a:b]
        previous = segment.copy()
        if edit.take:
            pcm = _take(parent, sid, edit.take, uploads, folder, b-a)
            _fade(pcm)
            segment[:] = 0
            segment[:len(pcm)] = pcm
        if edit.mute:
            segment[:] = 0
        elif edit.gain_db:
            segment *= 10 ** (edit.gain_db / 20)
        # Crossfade inside the shot only, so a cut through speech does not click.
        if edit.take or edit.mute or edit.gain_db:
            edge = np.linspace(0, 1, 96)[:, None]
            segment[:96] = previous[:96] * (1-edge) + segment[:96] * edge
            segment[-96:] = previous[-96:] * edge + segment[-96:] * (1-edge)
    if sound.music_db or sound.mute_music:
        music, _ = sf.read(folder / "music.wav", always_2d=True)
        gain = 0 if sound.mute_music else 10 ** (sound.music_db / 20)
        bed += music * (gain - 1)
    end = cuts[-1]["end_frame"] * SAMPLES
    mixed = (bed + voice)[:end]
    if end > len(mixed):
        mixed = np.pad(mixed, ((0, end - len(mixed)), (0, 0)))
    for shot in cuts:
        sid = shot["shot_id"]
        if fx := sound.effects.get(sid):
            start = (shot["start_frame"] + fx.offset_frames) * SAMPLES
            stop = shot["end_frame"] * SAMPLES
            pcm = _take(parent, "fx_" + sid, fx.take, uploads, folder)[:stop-start]
            _fade(pcm)
            mixed[start:start+len(pcm)] += pcm * 10 ** (fx.gain_db / 20)
    mixed = mixed[cuts[0]["start_frame"] * SAMPLES:]
    if np.abs(mixed).max() >= 1:
        raise HTTPException(422, "混音会削波，请调低旁白、配乐或音效音量")
    sf.write(folder / "mix.wav", mixed, RATE, subtype="PCM_24")


def _font(size):
    for path, index in [("/System/Library/Fonts/STHeiti Medium.ttc", 1),
                        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2), ("msyhbd.ttc", 0)]:
        try:
            return ImageFont.truetype(path, size, index=index)
        except OSError:
            continue
    raise HTTPException(503, "本机缺少中文字体，请安装 Noto Sans CJK")


def _label(file, text, w, h):
    draw = ImageDraw.Draw(image := Image.new("RGBA", (w, h)))
    size = max(8, round(w * .061))
    font = _font(size)
    width = draw.textlength(text, font=font)
    if width > w * .83:
        size = max(4, int(size * w * .83 / width))
        font = _font(size)
    offset = max(1, round(w / 360))
    draw.text((w//2, h//2), text, anchor="mm", font=font, fill="#fffaf2",
              stroke_width=offset + 1, stroke_fill="#29130b")
    draw.text((w//2, h//2), text, anchor="mm", font=font, fill="#fffaf2", stroke_width=1)
    image.save(file)


def _window(a, b, origin):
    return f"between(t,{(a-origin-.5)/30},{(b-origin-.5)/30})"


def caption_changes(shots, sheet, edits, interval=None):
    first, last = interval or (shots[0]["start_frame"], shots[-1]["end_frame"])
    for cut in sheet["shots"]:
        start, end = max(first, cut["start_frame"]), min(last, cut["end_frame"])
        if start >= end:
            continue
        if cut["shot_id"] in sheet.get("caption_styles", {}):
            # Clear the baked dialogue only inside this cut. Restyle after framing.
            yield _window(start, end, first), ""
            continue
        for section in shots:
            sid = section["shot_id"]
            captions = edits[sid].captions if sid in edits else {}
            for cue in sheet.get("cues", {}).get(sid, []):
                spans = sheet.get("caption_times", {}).get(sid + "." + cue["id"])
                if spans is None and cue["id"] not in captions:
                    continue
                # For a trim keep the original glyphs, including any part across a new cut.
                a, b = max(start, cue["start_frame"]), min(end, cue["end_frame"])
                visible = [(max(start, lo), min(end, hi)) for lo, hi in (spans or [(a, b)])
                           if max(start, lo) < min(end, hi)]
                if cue["id"] not in captions and all(a <= lo and hi <= b for lo, hi in visible):
                    for lo, hi in visible:
                        if a < lo:
                            yield _window(a, lo, first), ""
                        a = hi
                    if a < b:
                        yield _window(a, b, first), ""
                    continue
                if spans and a < b:
                    yield _window(a, b, first), ""
                for lo, hi in visible:
                    yield _window(lo, hi, first), captions.get(cue["id"], cue["text"])


def overlays(shots, sheet, edits, folder, width, height, args, seek):
    """Substitute real clean frames only for edited cue intervals; retain all other baked titles."""
    changes = list(caption_changes(shots, sheet, edits))
    if not changes:
        return "", "[0:v]"
    args.extend([*seek, "-protocol_whitelist", "file", *canvas_source._VIDEO_ARGS, "-i", str(folder / "plate.mp4")])
    windows = "+".join(c[0] for c in changes)
    chain = f"[0:v][1:v]overlay=enable='{windows}':shortest=1[clean];"
    labels, output = draw_captions(args, "[clean]", changes, folder, width, height)
    return chain + labels, output


def draw_captions(args, last, changes, folder, width, height):
    chain = ""
    stream = args.count("-i")
    line_h = max(8, 2 * round(height * .04))
    for window, text in changes:
        if not text:
            continue
        image = folder / f"text{stream}.png"
        _label(image, text, width, line_h)
        args.extend(["-i", str(image)])
        layer = f"[label{stream}]"
        chain += f"{last}[{stream}:v]overlay=0:{round(.75*height-line_h/2)}:enable='{window}'{layer};"
        last = layer
        stream += 1
    return chain, last


def _styled_label(text, style, w, h):
    """Return a tight RGBA label and its on-screen origin. Fit long lines and keep the edges visible."""
    box = style.preset == "box"
    size = max(4, round(w * .061 * style.size / 100))
    font = _font(size)
    pad = max(2, round(size * (.24 if box else .1)))
    stroke = 0 if box else max(1, round(size * .065))
    bounds = font.getbbox(text, stroke_width=stroke)
    width, height = bounds[2]-bounds[0]+2*pad, bounds[3]-bounds[1]+2*pad
    label = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(label)
    if box:
        draw.rounded_rectangle((0, 0, width-1, height-1), radius=pad, fill=(0, 0, 0, 168))
    pos = (pad-bounds[0], pad-bounds[1])
    fill = "#ffda68" if style.preset == "warm" else "#ffffff"
    draw.text(pos, text, font=font, stroke_width=stroke, stroke_fill="#24130a", fill=fill)
    if size >= 40:
        draw.text(pos, text, font=font, stroke_width=1, fill=fill)
    label.thumbnail((max(1, round(w*.94)), h), Image.Resampling.LANCZOS)
    x = max(0, min(w-label.width, round(w*style.x/100-label.width/2)))
    y = max(0, min(h-label.height, round(h*style.y/100-label.height/2)))
    return label, x, y


def styled_captions(args, shots, sheet, edits, styles, folder, w, h):
    graph, last = "", "[out]"
    origin = shots[0]["start_frame"]
    for shot in shots:
        style = styles.get(shot["shot_id"])
        if not style:
            continue
        for cue in canvas_sequence.cues(sheet, shot, edits):
            if not cue["text"]:
                continue
            stream = args.count("-i")
            file = folder / f"text{stream}.png"
            label, x, y = _styled_label(cue["text"], style, w, h)
            label.save(file)
            args.extend(["-i", str(file)])
            window = _window(cue["start_frame"], cue["end_frame"], origin)
            layer = f"[label{stream}]"
            graph += f";{last}[{stream}:v]overlay={x}:{y}:enable='{window}'{layer}"
            last = layer
    return graph, last
