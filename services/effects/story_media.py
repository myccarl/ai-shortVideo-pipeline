"""Local review and export. Timings are in ms on the finished timeline."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from layers.L5_postprod.captions import _detect_pillow_font_path
from services.effects.snap_trip import INDEX, LENGTH, LINES, SCENES, TRIAL_TIMES, caption_languages


def run(*args, timeout=180):
    return subprocess.run([str(a) for a in args], check=True, capture_output=True, timeout=timeout).stdout


def verify(path, part):
    data = json.loads(run("ffprobe", "-v", "error", "-show_streams", "-of", "json", path))
    streams = {s["codec_type"]: s for s in data["streams"]}
    if "audio" not in streams or "video" not in streams:
        raise ValueError("原片缺少原生口播或画面")
    for k in ("video", "audio"):
        if abs(float(streams[k].get("duration", 0)) - LENGTH[part]) > .25:
            raise ValueError("原片时长不符，请检查原片")


class WrongLanguage(ValueError):
    """Keep the original take for review. Do not automatically buy another take."""


def _words(path, voice):
    from faster_whisper import WhisperModel

    model = WhisperModel("base", device="cpu", compute_type="int8", local_files_only=True)
    pcm = run("ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", 1, "-ar", 16000, "-f", "f32le", "-")
    audio = np.frombuffer(pcm, "<f4")
    # Detect first. Forcing an ASR language immediately can transliterate a wrong-language take.
    segments, info = model.transcribe(audio, word_timestamps=True, beam_size=3)
    if info.language != voice and info.language_probability >= .8:
        raise WrongLanguage()
    if info.language != voice:
        segments, _ = model.transcribe(audio, language=voice, word_timestamps=True, beam_size=3)
    words = [w for s in segments for w in s.words or []]
    if not words:
        raise WrongLanguage()
    return words


def _normal(text):
    return "".join(c for c in text.casefold().replace("ё", "е") if c.isalnum())


def _match(words, part, lines, warnings, voice="en"):
    # Match normalized characters: the same "hot pot" may come back as "hotpot".
    origin = 11000 if part == "B" else 0
    chars = [(c, origin + round(w.start*1000), origin + round(w.end*1000))
             for w in words for c in _normal(w.word)]
    ids = range(4) if part == "trial" else INDEX[part]
    expected = [(c, i) for i in ids for c in _normal(lines[i][voice])]
    hits = {i: [] for i in ids}
    for a, b, n in SequenceMatcher(None, "".join(x[0] for x in expected),
                                   "".join(x[0] for x in chars), autojunk=False).get_matching_blocks():
        for j in range(n):
            hits[expected[a+j][1]].append(chars[b+j])
    if sum(len(v) for v in hits.values()) < .4 * len(expected):
        raise WrongLanguage()
    if part == "B" and any(20100 < t < 23800 for _, t, _ in chars):
        warnings.append("海底段检测到疑似人声，请复听。")
    for i in ids:
        match = hits[i]
        if part == "trial":
            lo, hi = start, end = TRIAL_TIMES[i]
        else:
            scene, start, end, *_ = LINES[i]
            _, lo, hi, *_ = SCENES[scene]
        # Trial windows include reaction time after the line, sometimes over a second.
        outside = (bool(match) and
                   (match[0][1] < lo - 300 or match[-1][2] > hi + 300 if part == "trial" else
                    abs(match[0][1]-start) > 900 or abs(match[-1][2]-end) > 900))
        if not match or len(match) < .85*len(_normal(lines[i][voice])) or outside:
            warnings.append(f"第 {i+1} 句与识别结果差异较大，请核对内容和时间。")
            continue
        a = max(lo, match[0][1], lines[i-1]["end"] if i else 0)
        b = min(hi, match[-1][2]+230, lines[i+1]["start"] if i+1 < len(lines) else hi)
        if b-a >= 400:
            lines[i].update(start=a, end=b)


def _mouth(path):
    if sys.platform != "darwin" or not shutil.which("swift"):
        raise RuntimeError("Vision unavailable")
    csv = run("swift", Path(__file__).with_name("lips.swift"), path, timeout=120)
    mouth = np.loadtxt(io.BytesIO(csv), delimiter=",", skiprows=1, ndmin=2)
    if len(mouth) < 20:
        raise ValueError("no reliable landmarks")
    return mouth


def _estimate(t, gap, audio):
    # Inner-lip aperture versus speech-band energy. Reject flat and ambiguous peaks.
    if len(t) < 13 or np.std(gap) < 1.2:
        return 0
    energy = np.r_[0., np.cumsum(audio.astype(float)**2)]
    d = np.arange(-120, 141, 10)
    ix = np.rint(t[:, None]*16000 + d*16).astype(int)
    powers = (energy[np.clip(ix+320, 0, len(audio))]-energy[np.clip(ix-320, 0, len(audio))])**.25
    x = gap - gap.mean()
    y = powers - powers.mean(axis=0)
    score = x @ y / np.maximum(1e-10, np.linalg.norm(x)*np.linalg.norm(y, axis=0))
    j = int(score.argmax())
    if j in (0, len(d)-1) or score[j] < .60 or score[j]-score[12] < .09:
        return 0
    return int(d[j])


def _check_speech(path, part, lines, voice, warnings):
    try:
        _match(_words(path, voice), part, lines, warnings, voice)
    except WrongLanguage:
        raise
    except Exception:
        warnings.append("本地语音识别不可用，字幕沿用分镜时间，请逐句核对。")


def align(path, part, lines, voice="en"):
    warnings = []
    for i in INDEX[part]:
        lines[i].update(start=LINES[i][1], end=LINES[i][2], advance=0)
    _check_speech(path, part, lines, voice, warnings)
    try:
        mouth = _mouth(path)
        audio = _band(path)
        for i in INDEX[part]:
            line = lines[i]
            ms = mouth[:, 0]*1000 + (11000 if part == "B" else 0)
            z = mouth[(ms >= line["start"]) & (ms < line["end"])]
            lag = _estimate(z[:, 0], z[:, -1], audio)
            line["advance"] = lag
            _, lo, hi, *_ = SCENES[LINES[i][0]]
            _shift_caption(line, lag, max(lo, lines[i-1]["end"] if i else 0),
                           min(hi, lines[i+1]["start"] if i+1 < len(lines) else hi))
            if len(z) < 13:
                warnings.append(f"第 {i+1} 句未能稳定识别嘴唇，请检查遮挡。")
    except Exception:
        warnings.append("未取得嘴唇轨迹，保留原声，请逐句检查口型。")
    return warnings


def _shift_caption(line, lag, lo, hi):
    shift = min(hi - line["end"], max(lo - line["start"], -lag))
    line["start"] += shift
    line["end"] += shift


def _move(src, out, lag, lo, hi):
    # Shift only within one dialogue interval. Crossfade both handles, never wrap samples.
    lag *= 48
    a = max(lo*48, lo*48-lag)
    b = min(hi*48, hi*48-lag)
    if b <= a or not lag:
        return
    env = np.minimum(1, np.minimum(np.arange(b-a), np.arange(b-a)[::-1])/1440)[:, None]
    out[a:b] += env*(src[a+lag:b+lag]-src[a:b])


def _band(path):
    return np.frombuffer(run("ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", 1, "-ar", 16000,
                             "-af", "highpass=f=115,lowpass=f=1500", "-f", "f32le", "-"), "<f4")


def _pcm(path, sec):
    raw = run("ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", 2, "-ar", 48000, "-af", "apad",
              "-t", sec, "-f", "f32le", "-")
    return np.frombuffer(raw, "<f4").reshape(-1, 2)


def trial(path, output, lines, voice, mode, already_synced=False):
    src = _pcm(path, 12)
    out = src.copy()
    warnings = []
    _check_speech(path, "trial", lines, voice, warnings)
    if not already_synced:
        _sync_trial(path, lines, src, out, warnings)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        sound = Path(tmp)/"trial.raw"
        sound.write_bytes(out.astype("<f4").tobytes())
        args = ["ffmpeg", "-v", "error", "-y", "-i", path, "-f", "f32le", "-ar", 48000, "-ac", 2, "-i", sound]
        filters = ["[0:v]scale=720:1280,setsar=1,fps=24,tpad=stop_mode=clone:stop_duration=0.3[v0]"]
        _export(args, filters, 1, 12, lines, mode, voice, output, tmp)
    return warnings


def _sync_trial(path, lines, src, out, warnings):
    try:
        mouth = _mouth(path)
        audio = _band(path)
        for line, (lo, hi) in zip(lines, TRIAL_TIMES, strict=True):
            ms = mouth[:,0]*1000
            z = mouth[(ms>=line["start"]) & (ms<line["end"])]
            lag = _estimate(z[:,0], z[:,-1], audio)
            _move(src, out, lag, lo, hi)
            _shift_caption(line, lag, lo, hi)
    except Exception:
        warnings.append("试片未取得嘴唇轨迹，请试听原声。")


def _mix(paths, lines):
    rate = 48000
    src = np.concatenate([_pcm(paths[0], 11), _pcm(paths[1], 19)])
    out = src.copy()
    for i, line in enumerate(lines):
        lag = line["advance"]
        if not lag:
            continue
        lo = max(SCENES[LINES[i][0]][1], (lines[i-1]["end"]+line["start"])//2 if i else 0)
        hi = min(SCENES[LINES[i][0]][2], (lines[i+1]["start"]+line["end"])//2 if i < 10 else 30000)
        _move(src, out, lag, max(lo,line["start"]-220), min(hi,line["end"]+220))
    fade = np.linspace(0, 1, 1200)[:, None]
    out[11*rate-1200:11*rate] *= fade[::-1]
    out[11*rate:11*rate+1200] *= fade
    return out.astype("<f4").tobytes()


def _caption(path, texts):
    image = Image.new("RGBA", (720, 180))
    draw = ImageDraw.Draw(image)
    cjk_font = _detect_pillow_font_path()
    alphabet_font = next((name for name in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ) if Path(name).is_file()), cjk_font)
    y = 152
    for text in reversed(texts):
        chinese = any("一" <= c <= "鿿" for c in text)
        font_path = cjk_font if chinese else alphabet_font
        if not font_path:
            raise RuntimeError("缺少字幕字体")
        for size in range(32 if chinese else 36, 24, -1):
            font = ImageFont.truetype(font_path, size)
            if font.getlength(text) <= 638:
                break
        if font.getlength(text) > 638:
            cut = min(range(1, len(text)), key=lambda k: abs(k-len(text)/2)+(0 if text[k]==" " else 10))
            rows = [text[:cut].strip(), text[cut:].strip()]
        else:
            rows = [text]
        while size > 12 and any(font.getlength(row) > 638 for row in rows):
            size -= 1
            font = ImageFont.truetype(font_path, size)
        for row in reversed(rows):
            draw.text((360, y), row, font=font, anchor="mm", fill="white", stroke_width=2, stroke_fill="#070b16")
            y -= size+10
    image.save(path)


def _stamp(ms):
    return f"00:00:{ms//1000:02},{ms%1000:03}"


def render(paths, lines, mode, output, voice="en"):
    """Use the clean sources on every pass. No resampling of prior captioned exports."""
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        audio = Path(tmp)/"mix.raw"
        audio.write_bytes(_mix(paths, lines))
        args = ["ffmpeg", "-v", "error", "-y", "-i", paths[0], "-i", paths[1],
                "-f", "f32le", "-ar", 48000, "-ac", 2, "-i", audio]
        norm = "scale=720:1280,setsar=1,fps=24,tpad=stop_mode=clone:stop_duration=0.3"
        fx = [f"[0:v]{norm},trim=end_frame=264,setpts=PTS-STARTPTS,gblur=sigma=7:enable='gte(n,261)',fade=t=out:s=259:n=5:c=0xE4EBEF[a]",
              f"[1:v]{norm},trim=end_frame=456,setpts=PTS-STARTPTS,gblur=sigma=7:enable='lt(n,3)',fade=t=in:s=0:n=5:c=0xE4EBEF[b]",
              "[a][b]concat=n=2:v=1:a=0,fps=24[v0]"]
        _export(args, fx, 2, 30, lines, mode, voice, output, tmp)


def _export(args, fx, audio_index, duration, lines, mode, voice, output, tmp):
    tracks = caption_languages(mode)
    srt = []
    for i, line in enumerate(lines):
        text = [line[k] for k in tracks or [voice]]
        a, b = line["start"], line["end"]
        srt.extend([str(i+1), f"{_stamp(a)} --> {_stamp(b)}", *text, ""])
        if tracks:
            png = Path(tmp)/f"{i}.png"
            _caption(png, text)
            args += ["-i", png]
            fx.append(f"[v{i}][{i+audio_index+1}:v]overlay=0:812:enable='gte(t,{a/1000})*lt(t,{b/1000})'[v{i+1}]")
    run(*args, "-filter_complex", ";".join(fx), "-map", f"[v{len(lines) if tracks else 0}]", "-map", f"{audio_index}:a",
        "-af", "alimiter=limit=0.96:level=false:latency=true", "-t", duration, "-c:v", "libx264", "-crf", 16,
        "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "224k", "-movflags", "+faststart", output)
    output.with_suffix(".srt").write_text("\n".join(srt)+"\n", encoding="utf-8-sig")
