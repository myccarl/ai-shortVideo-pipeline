"""Read-only evidence for transferring one exact Web e-commerce render to the canvas.

All the subprocess and digest work is synchronous. Call inspect_job/inspect_mp4
in a worker thread. For confirmation, hold source_lock across inspection,
copying, recheck and the DB commit. The same shared job lock nests without blocking.
"""
from __future__ import annotations

import hashlib
import json
import math
import subprocess
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from fastapi import HTTPException
from PIL import Image

from pipeline.ecommerce_video.receipt import overlay_copy, price_label
from services.ecom import web_jobs
from services.ecom.offer_card import FADE_SEC
from services.merchant import canvas_files, catalog, footage

source_lock = web_jobs.job_lock
_FADE = round(1000 * FADE_SEC)
_FRAME = 42  # tolerance for one rounded frame at 24 fps
_KINDS = {"frame": "首帧", "clip": "原镜", "audio": "干声"}
_VIDEO_ARGS = ["-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
_PROBE_ERRORS = (ValueError, KeyError, OverflowError, TypeError, IndexError, OSError, subprocess.SubprocessError,
                 Image.DecompressionBombError, SyntaxError, ArithmeticError)


@dataclass(frozen=True)
class SourcePlan:
    snapshot: dict
    files: dict[str, Path]
    hashes: dict[str, str]
    # Local-only evidence. A missing source appearing before commit must
    # invalidate the preview just as a formerly valid clip disappearing does.
    unavailable: dict[str, str | None] = field(default_factory=dict, repr=False)


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _number(value) -> bool:
    return type(value) in (float, int) and 0 <= value < 1e7 and math.isfinite(value)


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _metadata(base: Path, name: str) -> tuple[dict, str | None]:
    path = base / name
    if not path.exists() and not path.is_symlink():
        return {}, None
    try:
        with footage._private_file(path, 8 * 1024**2) as f:
            raw = f.read()
        if not raw.strip() and name == "manifest.json":
            return {}, hashlib.sha256(raw).hexdigest()
        doc = json.loads(raw)
        if not isinstance(doc, dict):
            raise ValueError
        return doc, hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError, RecursionError):
        raise HTTPException(409, "带货作业记录缺失、损坏或正在更新") from None


def _file(base: Path, value) -> Path | None:
    """Resolve only recorded output-root or job-local paths, never by basename."""
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    if ".." in path.parts or "\0" in value:
        raise HTTPException(409, "来源文件路径无效")
    # A configured relative output_dir is recorded relative to the process cwd.
    # Resolve that prefix alone: on macOS /tmp can itself be a symlink.
    try:
        path = base / path.relative_to(web_jobs.jobs_root() / base.name)
    except ValueError:
        if not path.is_absolute():
            path = base / path
    try:
        relative = path.relative_to(base)
    except ValueError:
        raise HTTPException(409, "来源文件不属于该带货作业") from None
    current = base
    for stem in relative.parts:
        current /= stem
        if current.is_symlink():
            raise HTTPException(409, "来源文件不可使用符号链接")
    if not current.is_file():
        return None
    if current.stat().st_nlink != 1:
        raise HTTPException(409, "来源文件有多个硬链接")
    return current


def _track(path: Path, *, audio: bool = False, verify_frames: bool = False) -> dict:
    """Read actual stream durations. Inspect presentation timestamps, not average fps."""
    args = ["ffprobe", "-v", "error", "-protocol_whitelist", "file"]
    if audio:
        fmt = {".wav": "wav", ".mp3": "mp3", ".m4a": "mov", ".aac": "aac"}.get(path.suffix.lower())
        if not fmt:
            raise ValueError
        args += _VIDEO_ARGS if fmt == "mov" else ["-f", fmt]
    else:
        args += _VIDEO_ARGS
    fields = "stream=index,codec_type,duration_ts,time_base,nb_frames,start_pts"
    if verify_frames:
        args += ["-count_frames"]
        fields += ",nb_read_frames"
    if not audio:
        fields += ":packet=stream_index,pts,duration"
    if verify_frames:
        args += ["-select_streams", "a:0" if audio else "v:0"]
    else:
        fields += ":format=start_time,duration"
    args += ["-show_entries", fields, "-of", "json", str(path)]
    result = subprocess.run(args, check=True, timeout=60 if verify_frames else 20, capture_output=True)
    if result.stderr:
        raise ValueError
    info = json.loads(result.stdout)
    streams = info["streams"]
    stream = next((s for s in streams if s["codec_type"] == ("audio" if audio else "video")), None)
    if stream is None:
        raise ValueError
    step = Fraction(stream["time_base"]) * 1000
    duration = round(int(stream["duration_ts"]) * step)
    if not 0 < duration <= footage.MAX_SECONDS * 1000:
        raise ValueError
    variable = False
    if verify_frames and not int(stream["nb_read_frames"]):
        raise ValueError
    if not audio:
        packets = [p for p in info["packets"] if p["stream_index"] == stream["index"]]
        pts = sorted(int(p["pts"]) for p in packets)
        deltas = [b - a for a, b in zip(pts, pts[1:])]
        if (not deltas or len(pts) != int(stream.get("nb_frames", len(pts)))
                or verify_frames and int(stream["nb_read_frames"]) != len(pts)):
            raise ValueError
        # Permit fractional frame periods encoded with alternate neighboring ticks.
        # FFmpeg VFR files with B-frames can report decode duration shorter
        # than the last visible frame. Retain the entire presentation interval.
        last = max(packets, key=lambda p: int(p["pts"]))
        if int(last["pts"]) * step >= duration:
            duration = round((int(last["pts"]) + int(last["duration"])) * step)
            if not 0 < duration <= footage.MAX_SECONDS * 1000:
                raise ValueError
        span = pts[-1] - pts[0]
        variable = (min(deltas) <= 0 or max(deltas) - min(deltas) > 1 or pts[0] != 0
                    or any(abs(pts[i] * len(deltas) - i * span) > len(deltas) for i in range(len(pts))))
        if not verify_frames:
            # Whole-film transfer keeps every track, unlike trim-capable raw
            # footage. Do not accept a short picture with a long AAC tail.
            fmt = info["format"]
            end = (Fraction(fmt["duration"]) + max(0, Fraction(fmt.get("start_time", "0")))) * 1000
            for a in streams:
                if a["codec_type"] == "audio":
                    ticks = max(0, int(a.get("start_pts", 0))) + int(a["duration_ts"])
                    end = max(end, ticks * Fraction(a["time_base"]) * 1000)
            tolerance = min(_FRAME, math.ceil(step * span / len(deltas)))
            if end > duration + tolerance:
                raise HTTPException(422, "音轨或容器时长超出视频一帧以上，请对齐成片后重新预检")
    return {"duration_ms": duration, "variable_timing": variable}


def _final(path: Path, limit: int, *, web=False):
    try:
        with footage._private_file(path, limit) as file:
            result = footage._probe(path, allow_444=True) if web else footage._probe(path)
            if result["mime"] != "video/mp4":
                raise ValueError
            result.update(_track(path))
            return result, hashlib.file_digest(file, "sha256").hexdigest()
    except FileNotFoundError:
        raise HTTPException(503, "本机缺少 FFmpeg 或 FFprobe，不能核验成片") from None
    except _PROBE_ERRORS:
        raise HTTPException(422, "成片必须是可完整解码的 H.264 MP4，可选 AAC 音轨，最长 10 分钟") from None


def _whole(ms: int):
    return [{"kind": "unknown", "start_ms": 0, "end_ms": ms, "estimated": False}]


def inspect_mp4(path: Path) -> SourcePlan:
    info, sha = _final(path, canvas_files.MAX_UPLOAD)
    return SourcePlan({
        **info, "job_id": "", "title": "授权成片", "mode": "whole", "variant": "upload",
        "final": "final", "cover": None, "has_card": False, "has_brand": False, "brand": None,
        "charge_ref": None, "shots": [], "timeline": _whole(info["duration_ms"]),
        "fingerprint": catalog.digest(["upload", sha]), "dependencies": ["final"],
        "warnings": ["仅有成片，按原片时间整片审阅，无法核实分镜与独立音轨"],
    }, {"final": path}, {"final": sha})


def _sha(path: Path, limit=canvas_files.MAX_FILE):
    with footage._private_file(path, limit) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _unavailable_sha(path):
    if path is None:
        return None
    return _sha(path) if path.stat().st_size else ""


class _Evidence:
    def __init__(self, base: Path, final: Path, sha: str):
        self.base = base
        self.files = {"final": final}
        self.hashes = {"final": sha}
        self.warnings = []
        self.tracks = {}
        self._cache = {}
        self.unavailable = {}
        self.expected = {}
        self.mismatch = set()

    def media(self, key, value, kind, *, label=None):
        path = _file(self.base, value)
        if path is not None:
            try:
                # The upload, clean image and first frame may be the exact same object.
                if (path, kind) not in self._cache:
                    track = {}
                    with footage._private_file(path, canvas_files.MAX_FILE) as file:
                        if kind == "image":
                            with Image.open(path, formats=("JPEG", "PNG", "WEBP")) as image:
                                image.load()
                        elif kind in ("audio", "video"):
                            track = _track(path, audio=kind == "audio", verify_frames=True)
                        sha = hashlib.file_digest(file, "sha256").hexdigest()
                    self._cache[path, kind] = (sha, track)
                sha, track = self._cache[path, kind]
                if key in self.expected and self.expected[key] != sha:
                    # Preserve the original movie, never link a substitute to the take.
                    self.unavailable[value] = sha
                    self.mismatch.add(key)
                    self.warnings.append(f"{label or key} 与合成时的文件摘要不符，未绑定该素材")
                    return None
                self.hashes[key], self.tracks[key] = sha, track
                self.files[key] = path
                return key
            except _PROBE_ERRORS:
                pass
        if isinstance(value, str) and value:
            self.unavailable[value] = _unavailable_sha(path)
        if label:
            self.warnings.append(f"{label}缺失或无法核验，依赖它的操作已锁定")
        return None

    def length(self, key):
        return self.tracks.get(key, {}).get("duration_ms")

    def variable(self, key):
        return self.tracks.get(key, {}).get("variable_timing", False)

    def status(self, key):
        if key not in self.hashes:
            return "mismatch" if key in self.mismatch else "missing"
        return "verified" if key in self.expected else "unverified"

    def layers(self, state, manifest):
        profile = _object(manifest.get("profile"))
        for group, values in (("upload", state.get("image_paths")),
                              ("input", _object(manifest.get("input")).get("image_paths")),
                              ("clean", profile.get("clean_images")), ("ref", profile.get("ref_images"))):
            if isinstance(values, list):
                for idx, value in enumerate(values):
                    self.media(f"{group}.{idx}", value, "image", label=f"商品图 {group}.{idx}")
        self.media("voice_track", "post/voice.wav", "audio")
        if not self.expected or "subtitles" in self.expected:
            self.media("subtitles", "post/subtitles.ass", "text")


def _receipt(ev, manifest, report, *, original_sha, branded):
    """Validate the link to the original before interpreting any per-shot receipts."""
    result = _object(manifest.get("result"))
    if "render_evidence" not in result and "render_evidence" not in report:
        return []
    receipt = _object(result.get("render_evidence", report.get("render_evidence")))
    if (receipt.get("version") != 1 or report.get("render_evidence", receipt) != receipt
            or not original_sha or receipt.get("original_sha256") != original_sha):
        raise HTTPException(409, "合成记录与原片不符，请核对源作业")
    rows = receipt.get("shots")
    if not isinstance(rows, list) or not rows:
        raise HTTPException(409, "合成记录缺失分镜，请核对源作业")
    ev.expected["original_cover" if branded else "cover"] = receipt.get("cover_sha256")
    tracks = _object(receipt.get("tracks"))
    ev.expected["voice_track"] = tracks.get("voice_track")
    if "subtitles" in tracks:
        ev.expected["subtitles"] = tracks["subtitles"]
    script = _object(manifest.get("script")).get("shots")
    checked = []
    for i, row in enumerate(rows, 1):
        media = _object(_object(row).get("media"))
        labels = _object(_object(row).get("labels"))
        if (type(_object(row).get("index")) is not int
                or any(not isinstance(labels.get(k), str) for k in ("title", "sticker", "price", "note", "cta"))):
            raise HTTPException(409, "合成分镜与叠字记录不完整，请核对源作业")
        voice = _object(row.get("voice"))
        if voice and voice.get("audio_sha256") != media.get("audio"):
            raise HTTPException(409, "合成干声与配音记录不符，请核对源作业")
        # The composition links dry audio and TTS input even if the separate
        # WAV, the timeline, or the brand's tail layer is no longer available.
        text = None
        if voice.get("text_sha256") and media.get("audio"):
            for candidates in (script, report.get("shots")):
                if isinstance(candidates, list) and i <= len(candidates):
                    text = _object(candidates[i - 1]).get("narration")
                    if text is not None:
                        break
            if not isinstance(text, str) or hashlib.sha256(text.encode()).hexdigest() != voice["text_sha256"]:
                raise HTTPException(409, f"S{i} 旁白与实际配音文本不符，请核对源作业")
        checked.append({**row, "verified_narration": text})
        for key in (*_KINDS, "part", "overlay"):
            ev.expected[f"S{i}.{key}"] = media.get(key)
    return checked


def _legacy_labels(manifest, row, first):
    """Use only explicit historic renderer inputs. No modern product or shopping defaults."""
    product = _object(manifest.get("input"))
    script = _object(manifest.get("script"))
    if not _text(row.get("type")) or first and not isinstance(script.get("hook_title"), str):
        return {}
    if row["type"] == "cta":
        if not all(isinstance(product.get(k), str) for k in ("price", "price_note", "cta_text")):
            return {}
    elif not isinstance(row.get("onscreen_text"), str) and not (first and script.get("hook_title")):
        return {}
    return overlay_copy(first=first, hook_title=_text(script.get("hook_title")), shot_type=row["type"],
                        onscreen_text=_text(row.get("onscreen_text")), price=_text(product.get("price")),
                        price_note=_text(product.get("price_note")), cta_text=_text(product.get("cta_text")))


def _body_copy(records, manifest):
    if records:
        labels = [r["labels"] for r in records]
        status = "verified"
    else:
        rows = _object(manifest.get("script")).get("shots")
        product = _object(manifest.get("input"))
        labels, status = [], "derived" if isinstance(rows, list) and rows else "unknown"
        for i, row in enumerate(rows if isinstance(rows, list) else []):
            current = _legacy_labels(manifest, _object(row), i == 0)
            if not current and _object(row).get("type") == "cta":
                # A missing note cannot erase a known price or shopping prompt.
                # Missing values stay blank, never insert today's shopping default.
                current = overlay_copy(first=False, hook_title="", shot_type="cta", onscreen_text="",
                                       price=_text(product.get("price")), price_note=_text(product.get("price_note")),
                                       cta_text=_text(product.get("cta_text")))
                status = "unknown"
            labels.append(current)
        if not all(labels):
            status = "unknown"
    offers = [{**{k: _text(r.get(k)) for k in ("price", "note", "cta")},
               "status": "verified" if records else "derived"} for r in labels if r.get("price") or r.get("cta")]
    empty = {"price": "", "note": "", "cta": "", "status": status}
    lines = [line for r in labels if r for line in _lines(r)]
    # These are facts about the selected film. They do not grant permission
    # to edit a shot or attest that a standalone track is still intact.
    texts = []
    for i, label in enumerate(labels):
        record = records[i] if records else {}
        texts.append({
            **label, "shot_id": f"S{i+1}", "status": "verified" if record else "derived",
            "narration": record.get("verified_narration"),
            "subtitle": _text(record.get("subtitle_text")),
            "has_voice": bool(_object(record.get("media")).get("audio")),
        })
    return {"body_offer": {**offers[0], "status": status} if offers else empty,
            "body_offers": offers, "body_lines": lines, "body_texts": texts}


def _lines(labels):
    return list(filter(None, (labels["title"], labels["sticker"], price_label(labels), labels["cta"])))


def _voice_params(record):
    voice = _object(record.get("voice"))
    speed = voice.get("speed")
    return {
        "voice": _text(voice.get("voice")) or None, "voice_type": _text(voice.get("voice_type")) or None,
        "speed": speed if _number(speed) and speed > 0 else None,
        "style": voice.get("style") if isinstance(voice.get("style"), str) else None,
        "voice_source": voice.get("source") if voice.get("source") in ("synthesized", "reused") else "unknown",
    }


def _words(shot: dict):
    words = shot.get("word_timestamps")
    if not isinstance(words, list):
        return []
    return [{"word": w["word"], "start_ms": w["start_ms"], "end_ms": w["end_ms"]} for w in words
            if isinstance(w, dict) and _text(w.get("word")) and _number(w.get("start_ms"))
            and _number(w.get("end_ms")) and w["end_ms"] > w["start_ms"]]


def _boundaries(ev, manifest, report, main_ms):
    """Check the order and recorded assembly timeline against the actual primary video."""
    rows = _object(manifest.get("script")).get("shots")
    result = _object(manifest.get("result"))
    timing = result.get("timeline") or report.get("timeline")
    if (not isinstance(rows, list) or not rows or not isinstance(timing, list)
            or len(rows) != len(timing) or not main_ms
            or (result.get("timeline") and report.get("timeline") and timing != report["timeline"])):
        return []
    if result.get("video") and _file(ev.base, result["video"]) != _file(ev.base, report.get("video")):
        return []
    summary = report.get("shots")
    if summary and (not isinstance(summary, list) or len(summary) != len(rows)):
        return []
    stops, used = [], set()
    for i, (shot, t) in enumerate(zip(rows, timing)):
        index = _object(shot).get("index")
        if (type(index) is not int or not 0 <= index <= 99999 or index in used
                or _object(t).get("shot") != index or not _number(t.get("start"))
                or not _number(t.get("duration")) or not t["duration"]):
            return []
        if summary:
            r = _object(summary[i])
            if any(key in r and shot.get(key) != r[key] for key in ("index", "type", "role", "narration")):
                return []
        used.add(index)
        start, duration = round(1000 * t["start"]), round(1000 * t["duration"])
        if duration < 1 or abs(start - (stops[-1] if stops else 0)) > 1:
            return []
        stops.append(start + duration)
    # Some releases round the nominal times to individual encoded frames.
    parts = [ev.media(f"S{i+1}.part", f"post/part{i:02}.mp4", "video") for i in range(len(rows))]
    durations = [ev.length(p) for p in parts]
    if any(ev.variable(p) for p in parts):
        return []
    measured = all(durations)
    if measured:
        if any(abs(d - round(t["duration"] * 1000)) > _FRAME for d, t in zip(durations, timing)):
            return []
        stops = []
        for d in durations:
            stops.append((stops[-1] if stops else 0) + d)
    if abs(stops[-1] - main_ms) > _FRAME or (len(stops) > 1 and stops[-2] >= main_ms):
        return []
    stops[-1] = main_ms
    return [(row, start, end, not measured) for row, start, end in zip(rows, [0, *stops], stops)]


def _clip_inputs(ev, sid, record, statuses):
    """A composition proves which files existed. Only a matching take can prove their use."""
    receipt = _object(record.get("clip_receipt"))
    method = receipt.get("method")
    refs = _object(receipt.get("references"))
    if (method not in ("image_to_video", "ken_burns", "references")
            or statuses["clip"] != "verified"
            or receipt.get("clip_sha256") != ev.hashes.get(f"{sid}.clip")
            or method == "references" and not refs):
        method, refs = "unknown", {}
    references = [key for key, sha in refs.items() if key.startswith(("ref.", "clean.", "input."))
                  and key in ev.hashes and ev.hashes[key] == sha]
    if len(references) != len(refs):
        ev.warnings.append(f"{sid} 生成原镜的参考图缺失或已变化，未关联该参考图")

    role = "unknown"
    if record.get("frame_regenerated") is True:
        role = "regenerated"
        ev.warnings.append(f"{sid} 续跑补生图未用于已有原镜，不能作为已选首帧")
    elif method == "references":
        if statuses["frame"] == "verified" and receipt.get("backup_sha256") == ev.hashes[f"{sid}.frame"]:
            role = "backup"
        ev.warnings.append(f"{sid} 原镜仅使用商品参考图，备用图未用作首帧")
    elif method != "unknown" and statuses["frame"] == "verified":
        if receipt.get("first_frame_sha256") == ev.hashes[f"{sid}.frame"]:
            role = "first_frame"
        else:
            statuses["frame"] = "mismatch"
            ev.warnings.append(f"{sid} 合成留图与生成原镜时的首帧不符，未绑定首帧")
    elif method == "unknown" and statuses["frame"] == "verified":
        ev.warnings.append(f"{sid} 缺失与原镜匹配的首帧生成凭据，不能确认选用")
    if role != "first_frame" and statuses["frame"] == "verified":
        statuses["frame"] = "unverified"
    return {"clip_method": method, "frame_role": role, "reference_images": references,
            "references_verified": method != "unknown" and len(references) == len(refs)}


def _shots(ev, manifest, report, main_ms, records):
    shots = []
    boundaries = _boundaries(ev, manifest, report, main_ms)
    if records and ([r["index"] for r in records] != [row["index"] for row, *_ in boundaries]):
        return []
    if boundaries and not records:
        ev.warnings.append("历史合成时的逐镜摘要缺失，素材归属未核实，时间精度不代表原镜已核实；屏幕字仅按留存参数推导")
    seen_clips = {}
    for i, (row, start, end, estimated) in enumerate(boundaries):
        sid = f"S{i+1}"
        record = records[i] if records else {}
        labels = record["labels"] if record else _legacy_labels(manifest, row, i == 0)
        words = _lines(labels) if labels else []
        linked = {}
        for key, kind in (("clip", "video"), ("frame", "image"), ("audio", "audio")):
            linked[key] = ev.media(f"{sid}.{key}", row.get(key + "_path"), kind, label=f"{sid} {_KINDS[key]}")
        if not records and linked["clip"]:
            sha = ev.hashes[linked["clip"]]
            if sha in seen_clips:
                ev.warnings.append(f"{sid} 与 {seen_clips[sha]} 的原镜内容相同，合成凭据缺失，无法确认是否复用")
            seen_clips.setdefault(sha, sid)
        overlay = ev.media(f"{sid}.overlay", f"post/overlay{i:02}.png", "image")
        statuses = {k: ev.status(f"{sid}.{k}") for k in (*_KINDS, "part", "overlay")}
        inputs = _clip_inputs(ev, sid, record, statuses)
        missing = [key for key, value in linked.items() if not value]
        # Preserve the job-local image as an unpicked attachment and keep
        # historic media keys stable. A missing file and a backup are distinct.
        if inputs["frame_role"] != "first_frame":
            linked["frame"] = None
        narration = record.get("verified_narration")
        script_narration = _text(row.get("narration")) or None
        if record and script_narration and not narration:
            ev.warnings.append(f"{sid} 复用干声缺失原始配音文本凭据，旁白未核实")
        clip_ms, duration = ev.length(linked["clip"]), end - start
        variable = ev.variable(linked["clip"])
        if variable:
            ev.warnings.append(f"{sid} 原镜为可变帧率，保留原镜和成片位置，无法精确判断裁补帧")
        shot = {
            "shot_id": sid, "index": row["index"], "start_ms": start, "end_ms": end,
            "type": _text(row.get("type")), "role": _text(row.get("role")), "duration_ms": duration,
            "narration": narration, "script_narration": script_narration,
            "script_onscreen_text": _text(row.get("onscreen_text")) or None,
            "onscreen_text": "\n".join(filter(None, words)) or None,
            "onscreen_status": "verified" if record else "derived" if labels else "unknown",
            "source_verified": inputs["references_verified"] and all(v == "verified" for v in statuses.values()),
            **inputs,
            "source_status": statuses, **_voice_params(record),
            "scene_summary": _text(row.get("scene_prompt")), "camera": _text(row.get("camera")),
            "fallback": _text(row.get("fallback")), "word_timestamps": _words(row),
            "word_timing_verified": False, "part": f"{sid}.part" if f"{sid}.part" in ev.files else None,
            "overlay": overlay,
            **linked, "missing": missing,
            "audio_duration_ms": ev.length(linked["audio"]), "clip_duration_ms": clip_ms,
            "freeze_ms": max(0, duration - clip_ms) if clip_ms and not variable else None,
            "trim_ms": max(0, clip_ms - duration) if clip_ms and not variable else None,
            "variable_timing": variable, "estimated": estimated or not clip_ms or variable,
        }
        shots.append(shot)
    return shots


def _timeline(shots, main_ms, card_ms, end):
    """Non-overlapping, half-open ranges in final media time, including crossfades."""
    spans = []

    def add(kind, a, b, *, sid=None, estimated=False):
        if a < b:
            spans.append(dict(kind=kind, start_ms=a, end_ms=b, estimated=estimated,
                              **({"shot_id": sid} if sid else {})))

    cut = main_ms - _FADE if card_ms else main_ms
    if not shots:
        add("unknown", 0, cut)
        add("mixed", cut, main_ms)
    for shot in shots:
        a, b = shot["start_ms"], shot["end_ms"]
        freeze_at = b - (shot["freeze_ms"] or 0)
        flags = dict(sid=shot["shot_id"], estimated=shot["estimated"])
        add("shot", a, min(freeze_at, cut), **flags)
        add("freeze", freeze_at, min(b, cut), **flags)
        add("mixed", max(a, cut), b, **flags)
    add("card", main_ms, card_ms or main_ms)
    add("brand", card_ms or main_ms, end)
    return spans


def _kit_digest(ws, kit_id):
    live = catalog.sources(ws, {kit_id}).get(kit_id) if kit_id else None
    return live["digest"] if live and live["kind"] == "brand" else None


def _brand(ev, ws, brand):
    kit_id = _text(brand.get("kit_id"))
    config = _object(brand.get("config"))
    # An old job may only have the rendered layers and a current mutable
    # library entry. Do not present the latter as the original configuration.
    if not config:
        ev.warnings.append("历史品牌参数不完整，保留实际成片，不套用当前品牌配置")
    folder = ev.files["final"].parent / "brand"
    logo = brand.get("has_logo", config.get("has_logo"))
    if logo is not False:
        ev.media("brand.logo", str(folder / "logo_layer.png"), "image", label="品牌标志图层" if logo else None)
    if config.get("end_card", True):
        ev.media("brand.end", str(folder / "end_card.png"), "image",
                 label="独立品牌片尾图层" if config.get("end_card") else None)
    return {
        "kit_id": kit_id, "kit_name": _text(brand.get("kit_name")),
        "has_logo": logo if type(logo) is bool else None,
        "config": {k: config[k] for k in ("name", "color", "slogan", "logo_position", "logo_scale",
                   "logo_opacity", "end_card", "end_card_sec") if k in config
                   and (type(config[k]) in (str, bool) or _number(config[k]))},
        "current_kit_digest": _kit_digest(ws, kit_id),
        "render_digest": _text(brand.get("render_digest")) or None,
        "logo_sha256": _text(brand.get("logo_sha256")) or None,
    }


def _card(card):
    spec = _object(card.get("spec"))
    meta = {k: _text(spec.get(k)) for k in ("name", "price", "note", "cta")}
    meta["name"] = _text(card.get("render_name")) or meta["name"]
    points = spec.get("points")
    meta["points"] = [{"key": _text(p.get("key")), "text": _text(p.get("text"))}
                      for p in points if isinstance(p, dict)] if isinstance(points, list) else []
    return meta


def _variants(base, report, card, brand):
    return {
        "original": _file(base, report.get("video")),
        "card": _file(base, card.get("video")) if card.get("status") == "done" else None,
        "branded": _file(base, brand.get("video")),
    }


def reject_known_upload(ws: str, job_ids: set[str], plan: SourcePlan) -> None:
    """An exact match must use the Web route and its structured permission checks."""
    digest = plan.hashes["final"]
    try:
        size = plan.files["final"].stat().st_size
    except OSError:
        raise HTTPException(409, "上传文件发生变化，请重新核对") from None
    for job_id in sorted(j for j in job_ids if j.startswith("web-") and web_jobs.JOB_ID_RE.fullmatch(j)):
        try:
            with source_lock(job_id) as base:
                state, _ = _metadata(base, "web_job.json")
                if (state.get("workspace_id"), state.get("source"), state.get("job_id")) != (ws, "web", job_id):
                    continue
                report, _ = _metadata(base, "report.json")
                card, brand = _object(state.get("offer_card")), _object(state.get("branded"))
                recorded = {layer.get(key) for layer in (report, card, brand)
                            for key in ("video_sha256", "base_sha256")}
                recorded.update(state.get("retired_video_hashes", []))
                manifest, _ = _metadata(base, "manifest.json")
                for doc in (report, _object(manifest.get("result"))):
                    recorded.add(_object(doc.get("render_evidence")).get("original_sha256"))
                paths = _variants(base, report, card, brand)
                if digest in recorded or any(_sha(p) == digest for p in paths.values()
                                             if p and p.stat().st_size == size):
                    raise HTTPException(409, "此文件与本单带货作业一致，请从对应带货任务选择版本并核对许可")
        except HTTPException as exc:
            if exc.status_code != 404:  # A manual reference need not exist as a local job.
                raise
        except (OSError, ValueError, TypeError):
            raise HTTPException(409, "带货作业来源无法核实，请核对原件") from None


def _derived_media(ev, card, brand, has_card, has_brand):
    """Only check the chain of the selected version, never a sibling output."""
    if has_brand:
        for key, field in (("cover", "cover_sha256"), ("brand.logo", "logo_layer_sha256"),
                           ("brand.end", "end_card_sha256")):
            if field in brand:
                ev.expected[key] = brand[field]
    if has_card:
        if card.get("render_spec", card.get("spec")) != card.get("spec"):
            raise HTTPException(409, "当前价格卡与实际渲染记录不符，请重新核对")
        if "card_sha256" in card:
            ev.expected["card"] = card["card_sha256"]
    for row, layer, key, parent in (
        (card if has_card else {}, "加卡版", "card_video" if has_brand else "final", "original"),
        (brand if has_brand else {}, "品牌版", "final", "card_video" if has_card else "original"),
    ):
        if not row:
            continue
        if "video_sha256" not in row and "base_sha256" not in row:
            ev.warnings.append(f"历史{layer}合成摘要缺失，请人工核实成片与底片是否一致")
        elif ((key in ev.hashes and row.get("video_sha256") != ev.hashes[key])
              or (parent in ev.hashes and row.get("base_sha256") != ev.hashes[parent])):
            raise HTTPException(409, f"{layer}与合成时的成片或底片不符，请重新核对")


def _inspect(ws, job_id, variant, base):
    state, state_sha = _metadata(base, "web_job.json")
    if (not ws or state.get("workspace_id") != ws or state.get("source") != "web"
            or state.get("job_id") != job_id):
        raise HTTPException(404, "未找到有明确工作区归属的 Web 带货作业")
    card, brand = _object(state.get("offer_card")), _object(state.get("branded"))
    if (state.get("status") != "done" or state.get("resumable") or state.get("brand_pending")
            or card.get("status") in ("waiting", "rendering", "running", "queued")
            or web_jobs.is_running(job_id) or web_jobs.is_card_busy(job_id)):
        raise HTTPException(409, "作业尚未完成，或换卡、套品牌尚未结束")
    report, report_sha = _metadata(base, "report.json")
    manifest, manifest_sha = _metadata(base, "manifest.json")
    if any(doc.get("job_id", job_id) != job_id or doc.get("workspace_id", ws) != ws
           for doc in (manifest, report)):
        raise HTTPException(409, "带货作业记录归属不一致")
    variants = _variants(base, report, card, brand)
    selected = variants[variant]
    if not selected or list(variants.values()).count(selected) != 1:
        raise HTTPException(409, "指定版本成片缺失或版本标识冲突，请重新选择，不会自动回退")
    info, sha = _final(selected, canvas_files.MAX_FILE, web=True)
    ev = _Evidence(base, selected, sha)
    if "444" in info["pixel_format"]:
        ev.warnings.append("历史成片为 H.264 4:4:4，部分浏览器可能无法直接播放，保留原稿不转码")
    spec = _object(state.get("spec"))
    has_brand = variant == "branded"
    base_variant = brand.get("base_variant", "card" if card.get("video") else "original")
    has_card = variant == "card" or (has_brand and base_variant == "card")
    if has_card and card.get("status") != "done":
        raise HTTPException(409, "价格卡来源与所选版本不一致，请先核对")
    original = "final" if variant == "original" else ev.media("original", report.get("video"), "video", label="原片")
    if has_brand and has_card:
        ev.media("card_video", card.get("video"), "video", label="加卡版底片")
    _derived_media(ev, card, brand, has_card, has_brand)
    # A selected derivative can still prove its original through the recorded
    # digest chain if the intermediate movie is missing.
    original_sha = sha
    for layer in (brand if has_brand else None, card if has_card else None):
        if layer and original_sha:
            original_sha = layer.get("base_sha256") if layer.get("video_sha256") == original_sha else None
    records = _receipt(ev, manifest, report, original_sha=original_sha or ev.hashes.get(original), branded=has_brand)
    kit = _brand(ev, ws, brand) if has_brand else None
    cover = ev.media("cover", (brand if has_brand else report).get("cover"), "image", label="所选版本封面")
    if has_brand:
        ev.media("original_cover", report.get("cover"), "image")
    ev.layers(state, manifest)
    end = info["duration_ms"]
    main_ms = end if variant == "original" else ev.length(original)
    card_ms = None
    if has_card:
        card_ms = end if variant == "card" else ev.length("card_video")
        card_len = ev.length(ev.media("card", "offer_card/card.mp4", "video", label="独立价格卡"))
    # Do not infer shot boundaries from narration, a frame count / average
    # FPS, current brand settings or an assumed duration for a missing card.
    variable = info["variable_timing"] or any(ev.variable(k) for k in ("original", "card_video", "card"))
    reliable = main_ms and not variable
    if has_card:
        reliable = (reliable and card_ms and main_ms > _FADE and card_ms >= main_ms and card_len
                    and abs(main_ms + card_len - _FADE - card_ms) <= _FRAME)
    if has_brand:
        extra = end - (card_ms or main_ms or 0)
        config = kit["config"]
        if extra < 0 or extra and "brand.end" not in ev.files:
            reliable = False
        if config.get("end_card") and _number(config.get("end_card_sec")):
            reliable = reliable and abs(config["end_card_sec"] * 1000 - extra) <= _FRAME
    shots = _shots(ev, manifest, report, main_ms, records) if reliable else []
    timeline = _timeline(shots, main_ms, card_ms, end) if reliable else _whole(end)
    if not shots:
        ev.warnings.append("成片为可变帧率或时间映射缺少依据，仅按整片时间审阅，不推断分镜"
                           if variable else "分镜时间依据不足，仅可整片审阅")
    elif any(s["estimated"] for s in shots):
        ev.warnings.append("部分分镜依据合成记录标记，估算边界不能用于精确裁切")
    if records:
        params = [_voice_params(record) for record in records]
        voice = params[0]["voice"] if all(r["voice"] == params[0]["voice"] for r in params) else None
        speed = params[0]["speed"] if all(r["speed"] == params[0]["speed"] for r in params) else None
        if len({(r["voice"], r["speed"]) for r in params}) > 1:
            ev.warnings.append("各镜头的配音参数不一致，请逐镜核对")
    else:
        voice = _text(manifest.get("voice")) or _text(spec.get("voice")) or None
        speed = manifest.get("voice_speed", spec.get("voice_speed"))
        speed = speed if _number(speed) and speed > 0 else None
    script = _object(manifest.get("script")).get("shots")
    missing_voice = (any(not r["voice"] or r["speed"] is None for r in params) if records
                     else not voice or speed is None)
    if isinstance(script, list) and missing_voice:
        if any(_object(s).get("narration") or _object(s).get("audio_path") for s in script):
            ev.warnings.append("历史口播未完整记录音色或语速，缺失参数保留为未知，不套用当前配置")
    image_hashes = state.get("product_image_hashes")
    if not isinstance(image_hashes, list) or not all(isinstance(h, str) for h in image_hashes):
        image_hashes = []
    snapshot = {
        **info, "job_id": job_id, "product_id": _text(spec.get("product_id")) or None,
        "product_digest": _text(state.get("product_digest")) or None, **_body_copy(records, manifest),
        "product_image_hashes": image_hashes,
        "title": _text(spec.get("title")) or job_id,
        "production_title": _text(_object(manifest.get("input")).get("title")) or None,
        "card_status": "verified" if has_card and card.get("render_spec") and card.get("video_sha256") else "derived",
        "variant": variant, "mode": "shots" if shots else "whole", "final": "final", "cover": cover,
        "has_brand": has_brand, "has_card": has_card, "brand": kit, "card": _card(card) if has_card else None,
        "available_variants": [k for k, p in variants.items() if p],
        "voice": voice, "voice_key": voice, "speed": speed,
        "shots": shots, "timeline": timeline, "warnings": ev.warnings,
        "charge_ref": {"kind": "ecom", "ref_id": job_id, "verified": False},
        "metadata_sha256": {"state": state_sha, "report": report_sha, "manifest": manifest_sha},
        "dependencies": list(ev.files),
    }
    # A preview binds the entire snapshot, including Web state and live kit
    # drift. An existing baseline is identified only by its actual sources.
    # Updating a sibling's price card must not mint a new version of the original.
    snapshot["fingerprint"] = catalog.digest({
        "workspace": ws, "job": job_id, "variant": variant, "product": snapshot["product_id"],
        **{k: snapshot[k] for k in ("product_digest", "product_image_hashes") if snapshot[k]},
        "manifest": manifest_sha, "report": report_sha, "media": ev.hashes,
        "voice": voice, "speed": speed, "card": snapshot["card"],
        "brand": {k: kit[k] for k in ("kit_id", "kit_name", "has_logo", "config", "render_digest", "logo_sha256")
                  if k not in ("render_digest", "logo_sha256") or kit[k]} if kit else None,
    })
    return SourcePlan(snapshot, ev.files, ev.hashes, ev.unavailable)


def inspect_job(workspace_id: str, job_id: str, variant: str) -> SourcePlan:
    if variant not in ("original", "card", "branded"):
        raise HTTPException(422, "请选择原片、加卡版或品牌版")
    with source_lock(job_id) as base:
        try:
            return _inspect(workspace_id, job_id, variant, base)
        except (ValueError, OSError, RecursionError):
            raise HTTPException(409, "作业来源发生变化，请重新预检") from None


def recheck(plan: SourcePlan) -> None:
    """Revalidate the exact inspected inputs before binding, with no decoder under the DB lock."""
    s = plan.snapshot
    try:
        if "rebuild" in s:
            # Local recuts use frozen assets and new outputs, never mutable Web job paths.
            if any(_sha(path) != plan.hashes[key] for key,path in plan.files.items()):
                raise ValueError
            return
        if s["variant"] == "upload":
            if _sha(plan.files["final"], canvas_files.MAX_UPLOAD) != plan.hashes["final"]:
                raise ValueError
            return
        with source_lock(s["job_id"]) as base:
            if web_jobs.is_running(s["job_id"]) or web_jobs.is_card_busy(s["job_id"]):
                raise ValueError
            checked = {}
            for key, path in plan.files.items():
                if path not in checked:
                    if _file(base, str(path)) != path:
                        raise ValueError
                    checked[path] = _sha(path)
                if checked[path] != plan.hashes[key]:
                    raise ValueError
            for value, sha in plan.unavailable.items():
                if _unavailable_sha(_file(base, value)) != sha:
                    raise ValueError

            state, state_sha = _metadata(base, "web_job.json")
            report, report_sha = _metadata(base, "report.json")
            _, manifest_sha = _metadata(base, "manifest.json")
            if s["metadata_sha256"] != {"state": state_sha, "report": report_sha, "manifest": manifest_sha}:
                raise ValueError
            variants = _variants(base, report, _object(state.get("offer_card")), _object(state.get("branded")))
            if (variants[s["variant"]] != plan.files["final"]
                    or [k for k, path in variants.items() if path] != s["available_variants"]):
                raise ValueError
            kit = s["brand"]
            if kit and _kit_digest(state["workspace_id"], kit["kit_id"]) != kit["current_kit_digest"]:
                raise ValueError
    except (HTTPException, KeyError, ValueError, OSError, RecursionError):
        raise HTTPException(409, "绑定前成片或来源资料发生变化，请重新预检") from None
