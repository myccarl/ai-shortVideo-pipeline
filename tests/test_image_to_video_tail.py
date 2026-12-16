from __future__ import annotations

import subprocess
from unittest.mock import MagicMock

import pytest

# extract_last_frame 按顺序尝试 3 个策略，命中任一即返回：
#   1. ffmpeg -sseof -1.0 -update 1（首选，对可灵 Late SEI 容器最稳）
#   2. ffprobe 取时长，ffmpeg -ss (时长 - 0.5s)
#   3. ffmpeg -sseof -0.04（兜底）


def _patch_run(monkeypatch, handler):
    import layers.L3_visual.image_to_video as module

    calls = []

    def _fake_run(cmd, **kwargs):
        calls.append(cmd)
        return handler(cmd)

    monkeypatch.setattr(module.subprocess, "run", _fake_run)
    return calls


def test_extract_last_frame_prefers_sseof_update(monkeypatch, tmp_path):
    from layers.L3_visual.image_to_video import extract_last_frame

    output_path = tmp_path / "tail.png"

    def handler(cmd):
        output_path.write_bytes(b"png")
        return MagicMock(stdout="", stderr="")

    calls = _patch_run(monkeypatch, handler)

    assert extract_last_frame("clip.mp4", str(output_path)) == str(output_path)
    assert len(calls) == 1
    assert calls[0][0] == "ffmpeg"
    assert calls[0][calls[0].index("-sseof") + 1] == "-1.0"
    assert "-update" in calls[0]


def test_extract_last_frame_falls_back_to_ffprobe_seek(monkeypatch, tmp_path):
    from layers.L3_visual.image_to_video import extract_last_frame

    output_path = tmp_path / "tail.png"

    def handler(cmd):
        if cmd[0] == "ffprobe":
            return MagicMock(stdout="5.000\n", stderr="")
        if "-sseof" in cmd:
            return MagicMock(stdout="", stderr="")  # 策略 1 没写出文件
        output_path.write_bytes(b"png")
        return MagicMock(stdout="", stderr="")

    calls = _patch_run(monkeypatch, handler)

    assert extract_last_frame("clip.mp4", str(output_path)) == str(output_path)
    assert [c[0] for c in calls] == ["ffmpeg", "ffprobe", "ffmpeg"]
    seek = calls[2]
    assert seek[seek.index("-ss") + 1] == "4.500"
    assert "-sseof" not in seek


def test_extract_last_frame_raises_when_every_strategy_fails(monkeypatch, tmp_path):
    from layers.L3_visual.image_to_video import extract_last_frame

    def handler(cmd):
        if cmd[0] == "ffprobe":
            return MagicMock(stdout="not-a-number\n", stderr="")
        raise subprocess.CalledProcessError(1, cmd)

    calls = _patch_run(monkeypatch, handler)

    with pytest.raises(RuntimeError, match="抽末帧失败"):
        extract_last_frame("clip.mp4", str(tmp_path / "tail.png"))
    # 时长读不出来时不会用错误的时长去 seek
    assert not any("-ss" in c for c in calls)
    assert sum(1 for c in calls if "-sseof" in c) == 2
