"""Replace a few seconds of a finished clip with a newly shot piece, frame for frame."""
from __future__ import annotations

import os
import subprocess

from layers.L3_visual import image_to_video as i2v


def frame_rate(path: str) -> tuple[float, int]:
    """(frames per second, number of frames)."""
    info = i2v._probe_clip_info(path)
    fps = info["fps"] or 24.0
    return fps, max(1, round(info["duration"] * fps))


def frame_at(path: str, frame: int, out_png: str) -> str:
    """Exactly frame number ``frame`` (the seek lands just before it, so rounding cannot skip it)."""
    fps, _ = frame_rate(path)
    i2v.extract_frame(path, max(0.0, (frame - 0.3) / fps), out_png)
    return out_png


def splice(base: str, piece: str, start: int, end: int, output_path: str) -> str:
    """``base`` with frames ``start`` .. ``end`` (exclusive) taken from ``piece``.

    The piece is stretched to fit exactly, so the length and the original sound stay as they were.
    """
    info, new = i2v._probe_clip_info(base), i2v._probe_clip_info(piece)
    fps, total = frame_rate(base)
    if not 0 <= start < end <= total or end - start >= total:
        raise ValueError("要换的片段超出了镜头范围")
    w, h, count = info["width"], info["height"], end - start
    seconds = count / fps
    same = f"fps={fps:.6f},scale={w}:{h},setsar=1,format=yuv420p"
    parts, labels = [], []
    if start:
        parts.append(f"[0:v]{same},trim=end_frame={start},setpts=PTS-STARTPTS[head]")
        labels.append("[head]")
    parts.append(
        f"[1:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,format=yuv420p,"
        f"setpts=(PTS-STARTPTS)*{seconds / new['duration']:.6f},fps={fps:.6f},"
        f"tpad=stop_mode=clone:stop_duration=1,trim=end_frame={count},setpts=PTS-STARTPTS[piece]")
    labels.append("[piece]")
    if end < total:
        parts.append(f"[0:v]{same},trim=start_frame={end},setpts=PTS-STARTPTS[tail]")
        labels.append("[tail]")
    parts.append(f"{''.join(labels)}concat=n={len(labels)}:v=1:a=0[out]")
    tmp = f"{output_path}.part.mp4"
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", base, "-i", piece, "-filter_complex", ";".join(parts),
             "-map", "[out]", "-map", "0:a?", "-c:a", "copy", *i2v._CONCAT_VIDEO_ARGS, "-movflags", "+faststart", tmp],
            check=True, capture_output=True, timeout=600)
        os.replace(tmp, output_path)
    except (subprocess.SubprocessError, OSError) as exc:
        detail = getattr(exc, "stderr", b"") or b""
        raise RuntimeError(f"新片段拼不回去：{detail.decode(errors='replace')[-300:] or exc}") from exc
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return output_path
