"""口播字幕断行：按原文标点分句，不拆词，一次只出一行。

文字取自口播原文（配音返回的字级时间戳不含标点，39.9 会变成 399），时间取自时间戳。
"""
from __future__ import annotations

from dataclasses import dataclass

FONT_PX = 88            # ASS 字号（1080 宽画面）；ASS 按行高算字号，每个汉字的实际宽度随字体变，微软雅黑约 66
GLYPH_RATIO = 0.75      # 实际字宽 / ASS 字号，Pillow 按这个比例取字号，两条路径看起来一样大
OUTLINE_PX = 7
_LINE_PX = 950          # 一行最宽，左右各留约 65
_MERGE_WIDTH = 10       # 短句合并后的上限（汉字数）
_MAX_WIDTH = 13         # 单行上限，再长才拆开
TAIL_MS = 120           # 说完后多停一会儿

_BREAKS = set("，。！？；：、,.!?;:…—\n")
_SILENT = _BREAKS | set(" \t\u3000“”\"'‘’（）()《》【】~·")
# 长句没有标点时的断点：虚词后面，或连接词前面
_AFTER = set("的了着吧呢吗")
_BEFORE = set("与就也都再还又才但却而让把给从可")


@dataclass
class Line:
    text: str
    start_ms: int
    end_ms: int


def _width(text: str) -> float:
    return sum(0.55 if ord(c) < 128 else 1.0 for c in text)


def font_px(text: str, glyph: float = 1.0) -> int:
    """长行缩小到放得下，其余一律 FONT_PX。

    glyph 是字宽 / 字号。libass 用哪款字体由系统决定，按最宽的 1.0（如黑体）算，换字体也不会出画。
    """
    return min(FONT_PX, int(_LINE_PX / max(_width(text) * glyph, 1)))


def _is_break(text: str, i: int) -> bool:
    if text[i] not in _BREAKS:
        return False
    inside_number = text[i] in ".,:" and 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit()
    return not inside_number


def _clauses(text: str) -> list[tuple[int, int]]:
    """按标点切成 [起, 止) 区间；顿号并列和两个字以内的短句，放得下就并到一行。"""
    spans, start = [], 0
    for i in range(len(text) + 1):
        if i == len(text) or _is_break(text, i):
            if any(c not in _SILENT for c in text[start:i]):
                spans.append((start, i))
            start = i + 1
    merged: list[tuple[int, int]] = []
    for a, b in spans:
        if merged:
            pa, pb = merged[-1]
            joined = text[pb] in "、" or min(_width(text[pa:pb].strip()), _width(text[a:b].strip())) <= 2
            if joined and _width(text[pa:b].strip()) <= _MERGE_WIDTH:
                merged[-1] = (pa, b)
                continue
        merged.append((a, b))
    return merged


def _split_long(text: str, a: int, b: int) -> list[tuple[int, int]]:
    if _width(text[a:b]) <= _MAX_WIDTH:
        return [(a, b)]

    def cost(i: int) -> float:
        left, right = text[i - 1], text[i]
        if left.isascii() and right.isascii() and not (left.isspace() or right.isspace()):
            return 1000                                   # 不拆数字和英文单词
        good = left in _AFTER or right in _BEFORE or left.isspace() or right.isspace()
        return abs(_width(text[a:i]) - _width(text[i:b])) + (0 if good else 12)

    cut = min(range(a + 1, b), key=cost)
    if cost(cut) >= 1000:
        return [(a, b)]
    return _split_long(text, a, cut) + _split_long(text, cut, b)


def split_lines(narration: str, words: list[dict], offset_ms: int = 0) -> list[Line]:
    """一个镜头的字幕行。words 是相对本镜头的字级时间戳。"""
    times: list[tuple[float, float]] = []                 # 每个发音字符的起止时间
    for w in words:
        chars = [c for c in w["word"] if c not in _SILENT]
        step = (w["end_ms"] - w["start_ms"]) / max(len(chars), 1)
        times += [(w["start_ms"] + i * step, w["start_ms"] + (i + 1) * step) for i in range(len(chars))]
    text = narration if any(c not in _SILENT for c in narration) else "".join(w["word"] for w in words)
    spoken = [0]                                          # spoken[i]：原文前 i 个字符里有几个发音字符
    for c in text:
        spoken.append(spoken[-1] + (c not in _SILENT))
    if not times or not spoken[-1]:
        return []
    ratio = len(times) / spoken[-1]                       # 配音把 50g 读成「五十克」时字数会对不上

    lines = []
    for a, b in (part for span in _clauses(text) for part in _split_long(text, *span)):
        if spoken[a] == spoken[b]:
            continue
        first = min(int(spoken[a] * ratio), len(times) - 1)
        last = max(first, min(int(spoken[b] * ratio + 0.5), len(times)) - 1)
        lines.append(Line(text[a:b].strip(" \t\u3000，。、；：,;:"), round(times[first][0]) + offset_ms,
                          round(times[last][1]) + offset_ms))
    return lines


def hold_until_next(lines: list[Line]) -> list[Line]:
    """每行说完多停一会儿，但下一行出现前一定消失，不会叠成两行。"""
    out = []
    for i, line in enumerate(lines):
        end = max(line.end_ms, line.start_ms + 80) + TAIL_MS
        if i + 1 < len(lines):
            end = min(end, lines[i + 1].start_ms)
        out.append(Line(line.text, line.start_ms, end))
    return out
