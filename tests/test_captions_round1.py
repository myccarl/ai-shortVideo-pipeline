"""Round 1 caption tests: word-timestamp alignment (<= 50ms), char-weighted fallback, and real burn."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from config.settings import Settings
from layers.L4_audio.voiceover import WordTimestamp
from layers.L5_postprod.captions import (
    build_ass_content,
    build_weighted_caption_items,
    burn_captions_from_word_timestamps,
    group_words_to_caption_items,
)


def test_enable_burn_captions_defaults_true():
    assert Settings().enable_burn_captions is True


def test_word_timestamps_align_within_50ms_and_convert_simplified():
    # Sentence 1: 0ms..1800ms (8 chars with punctuation), pause 600ms, Sentence 2: 2400ms..4600ms (with Traditional chars)
    words = [
        WordTimestamp("三", 0, 200),
        WordTimestamp("秒", 200, 420),
        WordTimestamp("看", 420, 650),
        WordTimestamp("懂", 650, 900),
        WordTimestamp("核", 900, 1150),
        WordTimestamp("心", 1150, 1400),
        WordTimestamp("變", 1400, 1600),
        WordTimestamp("化。", 1600, 1800),
        WordTimestamp("普", 2400, 2700),
        WordTimestamp("通", 2700, 3000),
        WordTimestamp("人", 3000, 3300),
        WordTimestamp("也", 3300, 3600),
        WordTimestamp("能", 3600, 3900),
        WordTimestamp("上", 3900, 4250),
        WordTimestamp("手！", 4250, 4600),
    ]
    items = group_words_to_caption_items(words, chars_per_line=14)
    assert len(items) == 2

    # Line 1: exact alignment within 50ms + Traditional '變' -> Simplified '变'
    assert items[0].text == "三秒看懂核心变化。"
    assert abs(items[0].start_sec * 1000 - 0) <= 50
    assert abs(items[0].end_sec * 1000 - 1800) <= 50
    assert len(items[0].text) <= 15

    # Line 2: starts after pause at 2400ms, ends at 4600ms within 50ms
    assert items[1].text == "普通人也能上手！"
    assert abs(items[1].start_sec * 1000 - 2400) <= 50
    assert abs(items[1].end_sec * 1000 - 4600) <= 50
    assert len(items[1].text) <= 15

    # ASS generation includes safe-zone MarginV >= 180 and simplified text
    ass_text = build_ass_content(words, chars_per_line=14, style="military")
    assert "三秒看懂核心变化。" in ass_text
    assert ",220,134" in ass_text


def test_weighted_fallback_allocates_time_by_char_count_not_uniformly():
    narration = "你好呀，这是一段明显更长一点用来检验按字数加权分配时长的旁白句子。"
    items = build_weighted_caption_items(narration, total_duration_sec=10.0, max_chars_per_line=14)
    assert len(items) >= 2
    assert items[0].start_sec == 0.0
    assert abs(items[-1].end_sec - 10.0) < 0.02
    for it in items:
        assert len(it.text) <= 15
    # Verify non-uniform durations when line lengths differ
    durs = [round(it.end_sec - it.start_sec, 3) for it in items]
    char_lens = [len(it.text) for it in items]
    if len(set(char_lens)) > 1:
        assert len(set(durs)) > 1


@pytest.mark.asyncio
async def test_burn_captions_from_word_timestamps_real_ffmpeg(tmp_path: Path):
    vid_in = tmp_path / "in.mp4"
    vid_out = tmp_path / "captioned.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=0x1e293b:s=540x960:r=24:d=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=3",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest",
            str(vid_in),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    words = [
        WordTimestamp("测", 100, 500),
        WordTimestamp("试", 500, 900),
        WordTimestamp("字", 900, 1400),
        WordTimestamp("幕。", 1400, 2000),
    ]
    res = await burn_captions_from_word_timestamps(vid_in, vid_out, words, style="military")
    assert res == vid_out
    assert vid_out.is_file() and vid_out.stat().st_size > 2000
    streams = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(vid_out)],
        text=True,
    ).splitlines()
    assert "video" in streams and "audio" in streams
