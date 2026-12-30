"""电商口播字幕：按标点断句、不叠行、数字不丢小数点。"""
from __future__ import annotations

import re
import shutil
import subprocess

import pytest
from PIL import Image

from pipeline.ecommerce_video import assemble as asm
from pipeline.ecommerce_video.audio import estimate_word_timestamps
from pipeline.ecommerce_video.models import Shot
from pipeline.ecommerce_video.subtitles import FONT_PX, Line, font_px, hold_until_next, split_lines


def _lines(text: str) -> list[Line]:
    return split_lines(text, estimate_word_timestamps(text, len(text) * 180))


@pytest.mark.parametrize("text, expected", [
    ("这盒山间茶，净含量五十克，小小一盒。", ["这盒山间茶", "净含量五十克", "小小一盒"]),
    ("奶白盒身配一片绿叶，干干净净，摆桌上也好看。", ["奶白盒身配一片绿叶", "干干净净", "摆桌上也好看"]),
    ("到手价39.9元，喜欢就点下方小黄车！", ["到手价39.9元", "喜欢就点下方小黄车"]),
    ("红色、黑色、白色都有。", ["红色、黑色、白色都有"]),
    ("好看，真的。", ["好看，真的"]),
    ("净重1,000g的大容量保温杯", ["净重1,000g的大容量保温杯"]),
    ("便携榨汁杯充一次电可以打十五杯果汁", ["便携榨汁杯充一次电", "可以打十五杯果汁"]),
    ("", []),
    ("。。。", []),
])
def test_lines_follow_the_punctuation(text, expected):
    assert [x.text for x in _lines(text)] == expected


def test_long_sentence_without_punctuation_loses_nothing():
    text = "这件外套的面料摸起来特别软穿一整天也不会觉得闷"
    lines = [x.text for x in _lines(text)]
    assert "".join(lines) == text and len(lines) > 1
    assert "特别软" in "|".join(lines)
    assert all(font_px(x) == FONT_PX and len(x) <= 13 for x in lines)


def test_numbers_and_english_words_are_never_split():
    text = "iPhone17ProMax2026SpecialEdition手机壳"
    whole = [x.text for x in _lines(text) if "iPhone17ProMax2026SpecialEdition" in x.text]
    assert whole and font_px(whole[0]) <= FONT_PX


def test_times_follow_the_voice_even_when_it_reads_numbers_out():
    words = [{"word": c, "start_ms": i * 200, "end_ms": i * 200 + 200} for i, c in enumerate("净含量五十克小小一盒")]
    a, b = split_lines("净含量50g，小小一盒。", words, offset_ms=1000)
    assert (a.text, b.text) == ("净含量50g", "小小一盒")
    assert a.start_ms == 1000 and b.end_ms == 3000 and abs(b.start_ms - 2200) <= 200


def test_two_lines_never_show_together():
    lines = hold_until_next([Line("甲", 0, 1000), Line("乙", 1000, 2000), Line("丙", 2500, 3000)])
    assert [(x.start_ms, x.end_ms) for x in lines] == [(0, 1000), (1000, 2120), (2500, 3120)]


def _shots(*texts: str) -> tuple[list[Shot], list[tuple[float, float]]]:
    shots = [Shot(index=i, role="selling_point", type="hero", narration=t, audio_duration_ms=len(t) * 180,
                  word_timestamps=estimate_word_timestamps(t, len(t) * 180)) for i, t in enumerate(texts)]
    return shots, asm.plan_timeline(shots)


def test_ass_events_are_large_single_lines():
    groups = asm.subtitle_lines(*_shots("这盒山间茶，净含量五十克，小小一盒。", "这是一句有十二个字的口播"))
    ass = asm.build_subtitles([x for g in groups for x in g])
    events = re.findall(r"^Dialogue: \d,([\d:.]+),([\d:.]+),.*,,(.*)$", ass, re.M)
    assert [re.sub(r"{.*?}", "", t) for *_, t in events] == ["这盒山间茶", "净含量五十克", "小小一盒", "这是一句有十二个字的口播"]
    assert all(a[1] <= b[0] for a, b in zip(events, events[1:]))
    assert f",{FONT_PX}," in ass and r"\fs" not in ass.split("[Events]")[1]
    assert ass.count("[Events]") == 1
    assert asm.build_subtitles([]) == ""


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 ffmpeg")
@pytest.mark.parametrize("has_ass", [True, False])
def test_both_burners_draw_one_line_inside_the_frame(tmp_path, monkeypatch, has_ass):
    if has_ass and not asm._ffmpeg_has_ass():
        pytest.skip("ffmpeg 没带 libass")
    monkeypatch.setattr(asm, "_ffmpeg_has_ass", lambda: has_ass)
    src = tmp_path / "in.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=0x305030:s=1080x1920:r=10:d=2", str(src)], check=True)
    out = asm.burn_subtitles(str(src), [Line("喜欢就点下方小黄车", 0, 1000), Line("小小一盒", 1000, 1900)], tmp_path / "out.mp4")
    boxes = []
    for i, t in enumerate(("0.5", "1.5")):
        png = tmp_path / f"{i}.png"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", t, "-i", out, "-frames:v", "1", str(png)], check=True)
        boxes.append(Image.open(png).convert("L").point(lambda v: 255 if v > 220 else 0).getbbox())
    (l, t, r, b), short = boxes
    assert l > 40 and r < 1040 and 560 < r - l < 700    # 原来约 460；放大了，也没有出画
    assert b - t < 110                                  # 只有一行
    assert short[2] - short[0] < 450                    # 换句后前一句已经消失
