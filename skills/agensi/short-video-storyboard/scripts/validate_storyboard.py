#!/usr/bin/env python3
"""Offline validator for short-video-storyboard JSON (schema v1.0).

Standard library only. Reads only the files named on the command line; it does not use the
network, does not read environment variables and does not start other programs.

Usage:
    python validate_storyboard.py storyboard.json
    python validate_storyboard.py new.json --against old.json --shots 2,4

Exit code 0 = valid, 1 = problems found (listed on stdout), 2 = bad usage / unreadable file.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from typing import Any

PURPOSES = {"hook", "context", "demo", "detail", "proof", "emotion", "transition", "payoff", "cta"}
VOICE_TYPES = {"narration", "dialogue", "silent"}
SHOT_SIZES = {"extreme_close_up", "close_up", "medium", "full", "wide"}
CAMERA = {"static", "push_in", "pull_out", "pan_left", "pan_right", "tilt_up", "tilt_down",
          "orbit", "handheld", "tracking"}
TRANSITIONS = {"cut", "fade", "dissolve", "whip", "match_cut", "none"}
ASPECTS = {"9:16", "16:9", "1:1", "4:5", "3:4"}

TOP_REQUIRED = ("schema_version", "mode", "render_status", "title", "language", "aspect_ratio",
                "total_duration_sec", "shots")
SHOT_REQUIRED = ("scene_no", "purpose", "start_sec", "estimated_duration_sec", "voice_type",
                 "narration_segment", "onscreen_text", "visual_prompt", "negative_prompt",
                 "shot_size", "camera_movement", "transition_in")
FORBIDDEN_KEYS = {"video_url", "video_path", "output_path", "file", "file_path", "task_id",
                  "render_id", "mp4", "download_url", "preview_url"}
VIDEO_EXT = re.compile(r"\.(mp4|mov|webm|m4v)\b", re.IGNORECASE)
CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿豈-﫿]")
PUNCT_SPACE = re.compile(r"[\s\W_]+", re.UNICODE)

MAX_SHOTS = 12
MIN_SHOT_SEC, MAX_SHOT_SEC = 1.0, 15.0
MAX_TOTAL_SEC = 180.0
TOL = 0.05


def narration_limit(text: str, duration: float, language: str) -> tuple[int, int, str]:
    """(count, limit, unit) for a narration segment."""
    if CJK.search(text) or language.lower().startswith(("zh", "ja")):
        count = len(PUNCT_SPACE.sub("", text))
        return count, max(4, math.ceil(duration * 8)), "chars"
    count = len(text.split())
    return count, max(3, math.ceil(duration * 3)), "words"


def _walk(obj: Any, path: str = "$"):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield f"{path}.{k}", k, v
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk(v, f"{path}[{i}]")


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate(sb: Any) -> list[str]:
    errs: list[str] = []
    if not isinstance(sb, dict):
        return ["top level must be a JSON object"]

    for k in TOP_REQUIRED:
        if k not in sb:
            errs.append(f"missing top-level key: {k}")
    if sb.get("schema_version") != "1.0":
        errs.append('schema_version must be "1.0"')
    if sb.get("mode") != "storyboard_only":
        errs.append('mode must be "storyboard_only"')
    if sb.get("render_status") != "not_rendered":
        errs.append('render_status must be "not_rendered" (this skill never renders video)')
    if "aspect_ratio" in sb and sb["aspect_ratio"] not in ASPECTS:
        errs.append(f"aspect_ratio {sb['aspect_ratio']!r} not in {sorted(ASPECTS)}")
    if not str(sb.get("title") or "").strip():
        errs.append("title must be non-empty")

    for path, key, value in _walk(sb):
        if str(key).lower() in FORBIDDEN_KEYS:
            errs.append(f"{path}: render artefact key {key!r} is not allowed in a storyboard")
        if isinstance(value, str) and VIDEO_EXT.search(value):
            errs.append(f"{path}: mentions a video file ({VIDEO_EXT.search(value).group(0)}); storyboards never reference rendered files")

    shots = sb.get("shots")
    if not isinstance(shots, list) or not shots:
        errs.append("shots must be a non-empty list")
        return errs
    if len(shots) > MAX_SHOTS:
        errs.append(f"too many shots: {len(shots)} > {MAX_SHOTS}")

    language = str(sb.get("language") or "")
    running = 0.0
    total = 0.0
    for i, s in enumerate(shots, start=1):
        where = f"shot {i}"
        if not isinstance(s, dict):
            errs.append(f"{where}: must be an object")
            continue
        for k in SHOT_REQUIRED:
            if k not in s:
                errs.append(f"{where}: missing key {k}")
        if s.get("scene_no") != i:
            errs.append(f"{where}: scene_no must be {i} (got {s.get('scene_no')!r})")
        dur = s.get("estimated_duration_sec")
        if not _num(dur) or not (MIN_SHOT_SEC <= dur <= MAX_SHOT_SEC):
            errs.append(f"{where}: estimated_duration_sec must be {MIN_SHOT_SEC:g}-{MAX_SHOT_SEC:g} (got {dur!r})")
            dur = 0.0
        start = s.get("start_sec")
        if not _num(start) or abs(start - running) > TOL:
            errs.append(f"{where}: start_sec must be {running:g} (got {start!r})")
        running += dur
        total += dur

        for k, allowed in (("purpose", PURPOSES), ("voice_type", VOICE_TYPES), ("shot_size", SHOT_SIZES),
                           ("camera_movement", CAMERA), ("transition_in", TRANSITIONS)):
            if k in s and s[k] not in allowed:
                errs.append(f"{where}: {k} {s[k]!r} not in {sorted(allowed)}")
        for k in ("narration_segment", "onscreen_text", "visual_prompt", "negative_prompt"):
            if k in s and not isinstance(s[k], str):
                errs.append(f"{where}: {k} must be a string")
        if not str(s.get("visual_prompt") or "").strip():
            errs.append(f"{where}: visual_prompt must be non-empty")

        text = str(s.get("narration_segment") or "")
        if s.get("voice_type") == "silent":
            if text.strip():
                errs.append(f"{where}: silent shot must have empty narration_segment")
        elif not text.strip():
            errs.append(f"{where}: narration_segment is empty (use voice_type \"silent\" for a silent shot)")
        elif dur:
            count, limit, unit = narration_limit(text, dur, language)
            if count > limit:
                errs.append(f"{where}: narration has {count} {unit}, max {limit} for {dur:g}s")

    td = sb.get("total_duration_sec")
    if not _num(td):
        errs.append("total_duration_sec must be a number")
    else:
        if abs(td - total) > TOL:
            errs.append(f"total_duration_sec {td:g} != sum of shot durations {total:g}")
        if td > MAX_TOTAL_SEC:
            errs.append(f"total_duration_sec {td:g} > {MAX_TOTAL_SEC:g}")

    rev = sb.get("revision")
    if rev is not None:
        if not isinstance(rev, dict) or not isinstance(rev.get("revised_shots"), list):
            errs.append('revision must be {"revised_shots": [..], "note": ".."}')
    return errs


def compare_revision(new: dict, old: dict, shots: set[int]) -> list[str]:
    errs: list[str] = []
    old_shots, new_shots = old.get("shots") or [], new.get("shots") or []
    if len(old_shots) != len(new_shots):
        errs.append(f"shot count changed: {len(old_shots)} -> {len(new_shots)}")
    if not (_num(old.get("total_duration_sec")) and _num(new.get("total_duration_sec"))
            and abs(old["total_duration_sec"] - new["total_duration_sec"]) <= TOL):
        errs.append(f"total_duration_sec changed: {old.get('total_duration_sec')!r} -> {new.get('total_duration_sec')!r}")
    unknown = sorted(n for n in shots if not 1 <= n <= len(old_shots))
    if unknown:
        errs.append(f"--shots names shots that do not exist: {unknown}")
    for i, (o, n) in enumerate(zip(old_shots, new_shots), start=1):
        if i in shots:
            for k in ("estimated_duration_sec", "start_sec", "scene_no"):
                if o.get(k) != n.get(k):
                    errs.append(f"shot {i} (revised): {k} must stay {o.get(k)!r} (got {n.get(k)!r})")
        elif o != n:
            changed = sorted(k for k in set(o) | set(n) if o.get(k) != n.get(k))
            errs.append(f"shot {i} was not to be revised but changed: {', '.join(changed)}")
    for k in ("title", "language", "aspect_ratio", "schema_version", "mode"):
        if old.get(k) != new.get(k):
            errs.append(f"top-level {k} changed during a shot revision")
    rev = new.get("revision") or {}
    if sorted(set(rev.get("revised_shots") or [])) != sorted(shots):
        errs.append(f"revision.revised_shots should be {sorted(shots)}")
    return errs


def _load(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("storyboard")
    ap.add_argument("--against", help="original storyboard, to check a shot revision")
    ap.add_argument("--shots", default="", help="comma-separated scene_no values that were revised")
    args = ap.parse_args(argv)
    try:
        sb = _load(args.storyboard)
        old = _load(args.against) if args.against else None
        shots = {int(x) for x in args.shots.split(",") if x.strip()}
    except (OSError, ValueError) as exc:
        print(f"error: {exc}")
        return 2
    if args.against and not shots:
        print("error: --against needs --shots")
        return 2

    errs = validate(sb)
    if old is not None:
        errs += compare_revision(sb, old, shots)
    if errs:
        print(f"INVALID ({len(errs)} problem(s)):")
        for e in errs:
            print(f"- {e}")
        return 1
    print("OK: valid storyboard" + (f"; only shots {sorted(shots)} changed" if old is not None else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
