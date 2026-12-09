"""Round 1 tests for xfade/acrossfade video transitions and duration accounting."""
from __future__ import annotations

import subprocess
from pathlib import Path

from layers.L3_visual.image_to_video import (
    compute_total_duration_after_transitions,
    concat_with_transitions,
)


def _make_clip(path: Path, *, color: str, size: str = "540x960", dur: int = 2, with_audio: bool = True) -> None:
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=24:d={dur}",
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
