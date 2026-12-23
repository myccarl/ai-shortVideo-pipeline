"""Local, deterministic scene assembly. Script windows never become video cuts."""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

from config.settings import get_settings
from layers.L5_postprod.captions import _ffmpeg_has_filter
from services.generation import scene_graph as sg, scene_store as store
from services.generation.fakes import _synthesize_speech_like_tts
from services.generation.web_notifier import resolve_safe_asset_path


class AlignmentError(ValueError):
    pass


class DurationMismatch(AlignmentError):
    def __init__(self, measured, message="视频实测时长偏差过大，仅保留预览"):
        super().__init__(message)
        self.measured = measured


def source(media, assets):
    asset = assets.get(media["asset_id"])
    if not asset:
        raise AlignmentError("素材不属于当前项目")
    try:
        path = resolve_safe_asset_path(asset.rel_path)
        digest = store._hash(path)
    except (OSError, ValueError) as exc:
        raise AlignmentError("素材文件不可用") from exc
    if digest != media["sha256"]:
        raise AlignmentError("素材内容与选用版本不符")
    return path


def probe(path: Path, expected: float, *, silent=False, final=False) -> float:
    info = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)], timeout=30
        )
    )
    streams = info["streams"]
    video = [s for s in streams if s["codec_type"] == "video"]
    audio = [s for s in streams if s["codec_type"] == "audio"]
    if (
        len(video) != 1
        or not video[0].get("width")
        or "mp4" not in info["format"]["format_name"]
        or (silent and audio)
        or (final and len(audio) != 1)
    ):
        raise AlignmentError("媒体格式或音轨不符")
    duration = float(video[0].get("duration", 0))
    if not math.isfinite(duration) or duration <= 0:
        raise AlignmentError("无法测量视频时长")
    if abs(duration - expected) > 0.15:
        raise DurationMismatch(duration)
    if final and abs(float(audio[0].get("duration", 0)) - duration) > 0.15:
        raise DurationMismatch(duration, "合成音画无法安全对齐，仅保留预览")
    return duration


def timeline(doc, assets, transition):
    if doc.get("bgm"):
        raise AlignmentError("当前合成入口尚不支持背景音乐混音（待 6b 开放），请先清除 BGM 意向后再合成")
    paths, clips, windows = [], [], []
    cursor = 0.0
    scenes = sg.included(doc)
    for si, scene in enumerate(scenes):
        result = sg.render_version(doc, scene)
        for i, media in enumerate(result["assets"]):
            if not media:
                raise AlignmentError("缺少已选镜头")
            path = source(media, assets)
            rows = result["timeline"] if scene["whole"] else result["timeline"][i : i + 1]
            expected = rows[-1]["end"] - rows[0]["start"]
            measured = probe(path, expected)
            paths.append(path)
            clips.append(
                dict(
                    asset_id=media["asset_id"],
                    scene_id=scene["id"],
                    seconds=measured,
                    fade_in=bool(transition == "fade" and si and i == 0),
                    fade_out=bool(
                        transition == "fade"
                        and si + 1 < len(scenes)
                        and i + 1 == len(result["assets"])
                    ),
                )
            )
            for row in rows:
                shot = doc["shots"][row["shot_id"]]
                length = measured * (row["end"] - row["start"]) / expected
                if len(shot["narration"].strip()) > length * get_settings().narration_chars_per_sec:
                    raise AlignmentError("旁白超出窗口，请调整时长或文案")
                windows.append(
                    dict(
                        shot_id=row["shot_id"],
                        text=shot["narration"],
                        start=round(cursor, 4),
                        end=round(cursor + length, 4),
                        estimated=bool(scene["whole"]),
                    )
                )
                cursor += length
    return paths, dict(
        clips=clips, windows=windows, seconds=cursor, transition=transition, voice=doc["voice"]
    )


def _timestamp(value):
    seconds, ms = divmod(round(value * 1000), 1000)
    minutes, sec = divmod(seconds, 60)
    return f"{minutes // 60:02}:{minutes % 60:02}:{sec:02},{ms:03}"


def prepare_audio(folder, timeline):
    inputs, filters = [], []
    for i, window in enumerate(timeline["windows"]):
        duration = window["end"] - window["start"]
        text = window["text"].strip()
        if text:
            name = folder / f"voice-{i}.mp3"
            _, words = _synthesize_speech_like_tts(text, str(name), target_duration_sec=duration)
            if words[-1].end_ms > duration * 1000:
                raise AlignmentError("模拟旁白超出镜头，停止合成")
            inputs += ["-i", str(name)]
        else:
            inputs += ["-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={duration}"]
        filters.append(f"[{i}:a]aresample=44100,apad,atrim=duration={duration},asetpts=PTS-STARTPTS[a{i}]")
    filters.append("".join(f"[a{i}]" for i in range(len(filters))) + f"concat=n={len(filters)}:v=0:a=1[a]")
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-v",
            "error",
            *inputs,
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[a]",
            str(folder / "speech.wav"),
        ],
        timeout=120,
        check=True,
    )


def captions(folder, timeline):
    cues = []
    for row in timeline["windows"]:
        words = " ".join(row["text"].split())
        if words:
            cues.append(
                f"{len(cues) + 1}\n{_timestamp(row['start'])} --> {_timestamp(row['end'])}\n{words}\n"
            )
    (folder / "captions.srt").write_text("\n".join(cues), encoding="utf-8")


def compose(folder, paths, plan):
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error"]
    filters = []
    for i, (path, clip) in enumerate(zip(paths, plan["clips"], strict=True)):
        cmd += ["-i", str(path)]
        op = (
            f"[{i}:v]fps=24,scale=720:1280:force_original_aspect_ratio=decrease,"
            "pad=720:1280:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,setpts=PTS-STARTPTS"
        )
        if clip["fade_in"]:
            op += ",fade=in:d=0.18"
        if clip["fade_out"]:
            op += f",fade=out:st={clip['seconds'] - 0.18}:d=0.18"
        filters.append(op + f"[v{i}]")
    cmd += ["-i", "speech.wav"]
    concat = "".join(f"[v{i}]" for i in range(len(paths))) + f"concat=n={len(paths)}:v=1:a=0"
    sub = (folder / "captions.srt").is_file() and (folder / "captions.srt").stat().st_size
    if sub:
        if _ffmpeg_has_filter("subtitles"):
            concat += ",subtitles=captions.srt:force_style='Fontsize=15,MarginV=28'"
        else:
            cmd += ["-i", "captions.srt", "-map", f"{len(paths) + 1}:s", "-c:s", "mov_text"]
    filters.append(concat + "[v]")
    cmd += [
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[v]",
        "-map",
        f"{len(paths)}:a",
        "-c:a",
        "aac",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-movflags",
        "+faststart",
        "preview.mp4",
    ]
    subprocess.run(cmd, cwd=folder, timeout=180, check=True)
    path = folder / "preview.mp4"
    plan["measured"] = probe(path, plan["seconds"], final=True)
    return path


DRY_VOICE_VERSION = "dry-voice-v1"


def timeline_allowing_bgm(doc, assets, transition):
    """Build verified visual+narration timeline for Stage 6b (BGM is validated & mixed separately)."""
    paths, clips, windows = [], [], []
    cursor = 0.0
    scenes = sg.included(doc)
    for si, scene in enumerate(scenes):
        result = sg.render_version(doc, scene)
        for i, media in enumerate(result["assets"]):
            if not media:
                raise AlignmentError("缺少已选镜头")
            path = source(media, assets)
            rows = result["timeline"] if scene["whole"] else result["timeline"][i : i + 1]
            expected = rows[-1]["end"] - rows[0]["start"]
            measured = probe(path, expected)
            paths.append(path)
            clips.append(
                dict(
                    asset_id=media["asset_id"],
                    scene_id=scene["id"],
                    seconds=measured,
                    fade_in=bool(transition == "fade" and si and i == 0),
                    fade_out=bool(
                        transition == "fade"
                        and si + 1 < len(scenes)
                        and i + 1 == len(result["assets"])
                    ),
                )
            )
            for row in rows:
                shot = doc["shots"][row["shot_id"]]
                length = measured * (row["end"] - row["start"]) / expected
                if len(shot["narration"].strip()) > length * get_settings().narration_chars_per_sec:
                    raise AlignmentError("旁白超出窗口，请调整时长或文案")
                windows.append(
                    dict(
                        shot_id=row["shot_id"],
                        text=shot["narration"],
                        start=round(cursor, 4),
                        end=round(cursor + length, 4),
                        estimated=bool(scene["whole"]),
                    )
                )
                cursor += length
    return paths, dict(
        clips=clips, windows=windows, seconds=cursor, transition=transition, voice=doc["voice"]
    )


def build_batch_audio(
    folder: Path,
    plan: dict,
    *,
    reused_dry_voices: dict[str, dict],
    assets: dict,
    on_tts_call=None,
) -> tuple[Path, list[dict]]:
    """Assemble pure dry speech.wav, reusing verified per-shot dry voice tracks with 0 TTS calls for unchanged shots.

    NEVER accepts a mixed track as dry voice.
    """
    inputs, filters, evidence = [], [], []
    folder.mkdir(parents=True, exist_ok=True)
    for i, window in enumerate(plan["windows"]):
        shot_id = window["shot_id"]
        duration = round(window["end"] - window["start"], 4)
        text = window["text"].strip()
        text_hash = store._text_hash(text) if hasattr(store, "_text_hash") else _sha_text(text)
        if not text:
            inputs += ["-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={duration}"]
            evidence.append(
                {
                    "shot_id": shot_id,
                    "reused": True,
                    "silent": True,
                    "is_dry": True,
                    "duration": duration,
                    "text_hash": text_hash,
                    "voice_version": DRY_VOICE_VERSION,
                }
            )
        else:
            composite_key = f"{shot_id}|{text_hash}|{plan.get('voice') or ''}"
            dur_key = f"{composite_key}|{round(float(duration), 2):.2f}"
            # P1-07: Prefer exact duration-matched (and quote-pinned) dry voice candidate over newest-only key!
            candidates: list[dict] = []
            for key in (dur_key, composite_key, shot_id):
                val = reused_dry_voices.get(key)
                if isinstance(val, dict):
                    candidates.append(val)
            prefix = f"{composite_key}|"
            for key, val in reused_dry_voices.items():
                if key.startswith(prefix) and isinstance(val, dict):
                    candidates.append(val)
            cached = None
            reused_path = None
            seen_aids: set[str] = set()
            for cand in candidates:
                aid = cand.get("asset_id") or ""
                if aid in seen_aids:
                    continue
                seen_aids.add(aid)
                if (
                    cand.get("is_dry") is True
                    and cand.get("shot_id", shot_id) == shot_id
                    and cand.get("text_hash") == text_hash
                    and cand.get("voice") == plan.get("voice")
                    and abs(float(cand.get("duration", 0)) - duration) <= 0.15
                    and cand.get("voice_version", DRY_VOICE_VERSION) == DRY_VOICE_VERSION
                    and aid in assets
                ):
                    try:
                        reused_path = source({"asset_id": aid, "sha256": cand["sha256"]}, assets)
                        cached = cand
                        break
                    except AlignmentError:
                        reused_path = None
            if reused_path is not None:
                inputs += ["-i", str(reused_path)]
                evidence.append(
                    {
                        "shot_id": shot_id,
                        "reused": True,
                        "is_dry": True,
                        "asset_id": cached["asset_id"],
                        "sha256": cached["sha256"],
                        "duration": duration,
                        "text_hash": text_hash,
                        "voice": plan.get("voice"),
                        "voice_version": DRY_VOICE_VERSION,
                        "source_order_id": cached.get("source_order_id"),
                    }
                )
            else:
                name = folder / f"voice-{i}.mp3"
                if on_tts_call is not None:
                    on_tts_call(shot_id, text)
                _, words = _synthesize_speech_like_tts(text, str(name), target_duration_sec=duration)
                if words and words[-1].end_ms > duration * 1000:
                    raise AlignmentError("模拟旁白超出镜头，停止合成")
                inputs += ["-i", str(name)]
                evidence.append(
                    {
                        "shot_id": shot_id,
                        "reused": False,
                        "is_dry": True,
                        "local_path": name.name,
                        "sha256": store._hash(name),
                        "duration": duration,
                        "text_hash": text_hash,
                        "voice": plan.get("voice"),
                        "voice_version": DRY_VOICE_VERSION,
                    }
                )
        filters.append(f"[{i}:a]aresample=44100,aformat=channel_layouts=stereo,apad,atrim=duration={duration},asetpts=PTS-STARTPTS[a{i}]")
    filters.append("".join(f"[a{i}]" for i in range(len(filters))) + f"concat=n={len(filters)}:v=0:a=1[a]")
    speech_wav = folder / "speech.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-v",
            "error",
            *inputs,
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[a]",
            "-c:a",
            "pcm_s16le",
            str(speech_wav),
        ],
        timeout=120,
        check=True,
    )
    return speech_wav, evidence


def _sha_text(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compose_with_audio(folder: Path, paths: list[Path], plan: dict, audio_path: Path, out_name: str = "preview.mp4") -> Path:
    """Compose final MP4 from video clips, explicit audio track (dry speech.wav or mixed.wav), and captions.srt."""
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error"]
    filters = []
    for i, (path, clip) in enumerate(zip(paths, plan["clips"], strict=True)):
        cmd += ["-i", str(path)]
        op = (
            f"[{i}:v]fps=24,scale=720:1280:force_original_aspect_ratio=decrease,"
            "pad=720:1280:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,setpts=PTS-STARTPTS"
        )
        if clip["fade_in"]:
            op += ",fade=in:d=0.18"
        if clip["fade_out"]:
            op += f",fade=out:st={clip['seconds'] - 0.18}:d=0.18"
        filters.append(op + f"[v{i}]")
    cmd += ["-i", str(audio_path)]
    concat = "".join(f"[v{i}]" for i in range(len(paths))) + f"concat=n={len(paths)}:v=1:a=0"
    sub = (folder / "captions.srt").is_file() and (folder / "captions.srt").stat().st_size
    if sub:
        if _ffmpeg_has_filter("subtitles"):
            concat += ",subtitles=captions.srt:force_style='Fontsize=15,MarginV=28'"
        else:
            cmd += ["-i", "captions.srt", "-map", f"{len(paths) + 1}:s", "-c:s", "mov_text"]
    filters.append(concat + "[v]")
    cmd += [
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[v]",
        "-map",
        f"{len(paths)}:a",
        "-c:a",
        "aac",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-movflags",
        "+faststart",
        out_name,
    ]
    subprocess.run(cmd, cwd=folder, timeout=180, check=True)
    path = folder / out_name
    plan["measured"] = probe(path, plan["seconds"], final=True)
    return path
