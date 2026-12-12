"""广告法极限词 / 医疗功效词过滤。

规则兜底：LLM 已被要求不使用这些词，这里再做一次确定性检查与替换，
保证最终口播和贴纸里不会出现违规表述。
"""
from __future__ import annotations

import re

# (违规词, 替换词)。替换为空串表示直接删除。
# 按长度降序匹配，避免「最低价」被「最低」先替换。
_REPLACEMENTS: list[tuple[str, str]] = [
    ("全网最低价", "超值价"), ("全网最低", "超值"), ("史上最低", "超值"),
    ("最低价", "超值价"), ("最便宜", "很划算"),
    ("最好用", "很好用"), ("最好", "很好"), ("最佳", "优选"), ("最强", "很强"),
    ("最高级", "高级"), ("最先进", "先进"), ("最新科技", "新科技"), ("最舒服", "很舒服"),
    ("销量第一", "热销"), ("排名第一", "热门"), ("全网第一", "热门"), ("第一品牌", "知名品牌"),
    ("NO.1", ""), ("No.1", ""), ("no.1", ""), ("TOP1", ""), ("top1", ""),
    ("国家级", ""), ("世界级", ""), ("全球首发", "新品"), ("全球首个", "新"), ("首个", ""),
    ("独一无二", "特别"), ("唯一", ""), ("顶级", "高品质"), ("极品", "精品"), ("极致", "出色"),
    ("百分之百", ""), ("100%", ""), ("百分百", ""), ("绝对", ""), ("永久", "长久"), ("万能", "多用途"),
    ("根治", "改善"), ("治愈", "改善"), ("药到病除", ""), ("无副作用", "温和"), ("零风险", ""),
    ("特效", "有效"), ("秒杀全网", "超值"), ("史无前例", ""), ("前所未有", ""),
    ("立竿见影", "效果看得见"), ("一次见效", ""), ("包治", ""), ("祖传", ""),
]
_REPLACEMENTS.sort(key=lambda p: len(p[0]), reverse=True)

BANNED_TERMS: tuple[str, ...] = tuple(w for w, _ in _REPLACEMENTS)

# 「最」字单独出现在形容词前（最+X）的兜底，但放过「最近」「最后」「最初」「最终」。
_ZUI_PATTERN = re.compile(r"最(?![近后初终少多])")


def find_violations(text: str) -> list[str]:
    hits = [w for w in BANNED_TERMS if w and w in text]
    if _ZUI_PATTERN.search(_strip_known(text)):
        hits.append("最")
    return hits


def _strip_known(text: str) -> str:
    for word, _ in _REPLACEMENTS:
        text = text.replace(word, "")
    return text


def sanitize(text: str) -> tuple[str, list[str]]:
    """返回 (清洗后文本, 命中的违规词)。"""
    hits: list[str] = []
    out = text
    for word, repl in _REPLACEMENTS:
        if word in out:
            hits.append(word)
            out = out.replace(word, repl)
    if _ZUI_PATTERN.search(out):
        hits.append("最")
        out = _ZUI_PATTERN.sub("超", out)
    out = re.sub(r"[，,]{2,}", "，", out).strip("，, ")
    return out, hits


COMPLIANCE_RULES_PROMPT = (
    "【广告法合规，必须遵守】\n"
    "1. 禁止极限词：最、第一、唯一、顶级、极致、国家级、世界级、全网最低、100%、绝对、永久、万能。\n"
    "2. 禁止医疗功效与绝对化承诺：根治、治愈、无副作用、零风险、立竿见影、一次见效。\n"
    "3. 只能使用商品详情里写明的参数和卖点，不得编造销量、奖项、认证、成分、功效。\n"
    "4. 不得贬低其他品牌。"
)
