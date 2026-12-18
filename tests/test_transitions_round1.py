"""Round 1 tests for xfade/acrossfade video transitions and duration accounting."""
from __future__ import annotations

import subprocess
from pathlib import Path

from layers.L3_visual.image_to_video import (
    compute_total_duration_after_transitions,
    concat_with_transitions,
)


def _make_clip(
    path: Path, *, color: str, size: str = "540x960", dur: int = 2, with_audio: bool = True, rate: int = 24
) -> None:
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", f"color=c={color}:s={size}:r={rate}:d={dur}",
    ]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={dur}"])
    cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p"])
    if with_audio:
        cmd.extend(["-c:a", "aac", "-shortest"])
    cmd.append(str(path))
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_compute_total_duration_after_transitions():
    assert compute_total_duration_after_transitions([5.0, 5.0, 5.0], [{"type": "fade", "duration_sec": 0.3}] * 2) == 14.4
    assert compute_total_duration_after_transitions([5.0, 5.0], [{"type": "cut", "duration_sec": 0.3}]) == 10.0


def test_concat_with_transitions_xfade_eats_overlap_and_unifies_encoding(tmp_path: Path):
    c1 = tmp_path / "c1.mp4"
    c2 = tmp_path / "c2.mp4"
    c3 = tmp_path / "c3.mp4"
    # Deliberately mix 540x960 and 720x1280 to verify encoding normalization
    _make_clip(c1, color="0x1e293b", size="540x960", dur=2)
    _make_clip(c2, color="0x312e81", size="720x1280", dur=2)
    _make_clip(c3, color="0x134e4a", size="540x960", dur=2)

    out_xfade = tmp_path / "out_xfade.mp4"
    path_out, actual_dur = concat_with_transitions(
        [str(c1), str(c2), str(c3)],
        [{"type": "fade", "duration_sec": 0.3}, {"type": "wipeleft", "duration_sec": 0.3}],
        str(out_xfade),
    )
    assert Path(path_out).is_file()
    # 2 + 2 + 2 - 0.3 - 0.3 = 5.4s
    assert 5.2 <= actual_dur <= 5.6, f"expected ~5.4s after 2x0.3s xfade, got {actual_dur}"

    streams = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(out_xfade)],
        text=True,
    ).splitlines()
    assert streams.count("video") == 1 and streams.count("audio") == 1

    # Cut mode preserves full 6.0s duration
    out_cut = tmp_path / "out_cut.mp4"
    _, cut_dur = concat_with_transitions(
        [str(c1), str(c2), str(c3)],
        [{"type": "cut", "duration_sec": 0.0}, {"type": "cut", "duration_sec": 0.0}],
        str(out_cut),
    )
    assert 5.8 <= cut_dur <= 6.2, f"expected ~6.0s for cut mode, got {cut_dur}"


def _probe(path: Path) -> dict:
    import json

    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height,r_frame_rate:format=duration", "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    data = json.loads(out)
    st = data["streams"][0]
    num, den = st["r_frame_rate"].split("/")
    return {"w": st["width"], "h": st["height"], "fps": float(num) / float(den), "dur": float(data["format"]["duration"])}


def test_concat_mixes_hard_cuts_and_fades_and_keeps_the_source_frame_rate(tmp_path: Path):
    clips = []
    for i, color in enumerate(["red", "green", "blue", "yellow"]):
        p = tmp_path / f"clip_{i + 1:02d}.mp4"
        _make_clip(p, color=color, rate=30)
        clips.append(str(p))
    out = tmp_path / "mixed.mp4"
    trans = [
        {"type": "cut", "duration_sec": 0.0},   # chained: real cut
        {"type": "fade", "duration_sec": 0.5},  # scene change
        {"type": "cut", "duration_sec": 0.0},
    ]
    _, dur = concat_with_transitions(clips, trans, str(out))
    # 4 x 2s, one 0.5s fade eats 0.5s, cuts eat nothing
    assert 7.3 <= dur <= 7.7, dur
    assert abs(dur - compute_total_duration_after_transitions([2.0] * 4, trans)) < 0.2
    info = _probe(out)
    assert round(info["fps"]) == 30  # not forced down to 24


def test_delivery_compress_scales_the_short_side_so_landscape_is_not_shrunk(tmp_path: Path):
    import asyncio

    from layers.L5_postprod.editor import compress

    for size, want in (("1280x720", (1920, 1080)), ("720x1280", (1080, 1920))):
        src = tmp_path / f"src_{size}.mp4"
        _make_clip(src, color="gray", size=size, dur=1)
        dst = tmp_path / f"out_{size}.mp4"
        asyncio.run(compress(src, dst, preset="douyin"))
        info = _probe(dst)
        assert (info["w"], info["h"]) == want, (size, info)
