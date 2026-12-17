"""Script craft: research before writing, plain writing rules, and an editor pass.

The old chain told every step to chase "爆款潜力 / 前3秒钩子 / 认知冲突 / 反常识", and the
style templates even gave the clichés as examples, so scripts came out as the same formula
("你绝对想不到…", "90%的人不知道…", "有些人走着走着就散了"). This module replaces that with:

1. ``research_topic``: before writing, collect concrete material for the topic (facts,
   numbers, real cases, sensory details, misconceptions), only what the model is sure of.
2. ``WRITING_RULES`` + ``BANNED_PHRASES``: specific over general, one real detail per scene,
   a turn and a payoff, no stock phrases.
3. ``edit_scripts``: an editor scores each draft on specificity, information, freshness,
   cringe and payoff (stock phrases are also found by code, not only by the model), and
   rewrites the best one when it is not good enough. It returns the same JSON array shape
   the old review step returned, so ``lobster_evaluate`` and everything after it is unchanged.
"""
from __future__ import annotations

import json
import logging
import re

from config.settings import get_settings
from core.parsers import parse_json_array
from integrations.llm_client import get_deepseek

log = logging.getLogger(__name__)

# Stock phrases that make a script feel formulaic. Matched literally (after removing spaces).
BANNED_PHRASES: tuple[str, ...] = (
    "你绝对想不到", "你一定想不到", "你可能不知道", "99%的人", "90%的人", "大多数人都不知道",
    "很多人不知道", "刚刚，", "全网都在", "震惊", "细思极恐", "不可思议", "惊人的事实",
    "科学家发现", "看完你就懂了", "看到最后", "一定要看到最后", "建议收藏", "赶紧收藏",
    "有些人，走着走着", "走着走着就散了", "你有多久没", "扎心了", "破防了", "泪目",
    "答案可能出乎你的意料", "答案出乎意料", "真相竟然是", "颠覆你的认知", "颠覆认知",
    "人生没有白走的路", "治愈了", "绝绝子", "yyds",
    "关注我", "点赞关注", "评论区告诉我", "你怎么看", "你觉得呢",
)

WRITING_RULES = (
    "写作要求（比风格档案里的旧规则优先）：\n"
    "1. 具体胜过笼统：每一段至少有一个具体的东西——数字、年份、地名、物件、动作、原话。"
    "不写\"很多人\"\"一些研究\"\"某位专家\"这种虚的主语。\n"
    "2. 只用素材卡里的事实；素材卡没有的数字不要编，宁可不说。\n"
    "3. 开场第一句就是正文：直接给最有意思的那个具体事实或画面，不铺垫、不吊胃口、不说\"你知道吗\"。\n"
    "4. 要有一次转折（一个观众没想到但说得通的点），结尾要有收获：一个能带走的认知、方法或画面，不喊口号、不求关注。\n"
    "5. 像一个懂行的人在跟朋友讲：口语、短句可以，但不要连续反问，不要排比，不要感叹号堆砌。\n"
    "6. 禁止使用这些套话：" + "、".join(BANNED_PHRASES[:30]) + " 等。\n"
)

RESEARCH_PROMPT = (
    "你是纪录片调研员。为下面这个短视频选题准备一张素材卡，给编剧用。\n"
    "只写你有把握的内容；没把握的数字和说法直接不写，不要编造。不确定的在句末标（待核实）。\n"
    "输出纯文本，分四块，每块 3-6 条，每条一句话：\n"
    "【事实与数字】具体、可验证的事实，带数字/年份/地名/单位\n"
    "【真实案例或场景】真实发生过的人或事，或这个领域里典型的具体场景、动作、物件\n"
    "【常见误解】大家普遍以为、但其实不对的地方，说明为什么\n"
    "【感官细节】画面、声音、气味、手感等能拍出来的细节"
)

EDITOR_PROMPT = (
    "你是一个挑剔的短视频主编，讨厌套路和空话，只认真东西。\n"
    "给下面每条解说稿打分（1-10）：\n"
    "- specific 具体性：有没有具体的数字、物件、动作、地名、原话\n"
    "- info 信息量：看完能不能学到/记住一件具体的事\n"
    "- fresh 新意：是不是换个选题也能套用的模板话\n"
    "- cringe 不尬度：10 = 完全没有套话、鸡汤、刻意煽情、引战\n"
    "- payoff 结尾收获：结尾有没有落到一个具体的认知/方法/画面\n"
    "代码已找出的套话会附在每条后面，必须扣分。\n"
    "然后：把最好的一条改到你满意为止（去掉套话，补具体细节，只用素材卡里的事实，保持原有的 scenes 结构和大致字数）；"
    "如果它已经很好（五项都 ≥8）就原样保留。\n"
    "输出 JSON 数组，按 rank 排序，第 1 条是改好的那条，每条含：\n"
    "rank, angle, hook（开场第一句）, narration（完整解说稿）, "
    'scenes（[{"scene_no", "image_desc", "narration_segment"}]）, tags, '
    "score（五项平均分）, scores（{specific, info, fresh, cringe, payoff}）, reason（一句话：改了什么或为什么好）"
)


def find_cliches(text: str) -> list[str]:
    """Stock phrases present in ``text`` (spaces ignored)."""
    flat = re.sub(r"\s+", "", text or "")
    return [p for p in BANNED_PHRASES if p.replace(" ", "") in flat]


async def research_topic(theme: str) -> str:
    """A fact sheet for the writer. Empty string when research fails, so writing still goes on."""
    try:
        resp = await get_deepseek().chat.completions.create(
            model=get_settings().deepseek_model,
            messages=[
                {"role": "system", "content": RESEARCH_PROMPT},
                {"role": "user", "content": f"选题：{theme}"},
            ],
            max_tokens=1500,
        )
        facts = (resp.choices[0].message.content or "").strip()
    except Exception as exc:  # noqa: BLE001 - research is a help, not a requirement
        log.warning("[调研] 失败，直接写稿: %s", exc)
        return ""
    log.info("[调研] 素材卡 %d 字", len(facts))
    return facts


def _annotate(scripts_text: str) -> str:
    """The drafts, each followed by the stock phrases code found in it."""
    drafts = parse_json_array(scripts_text or "")
    if not drafts:
        hits = find_cliches(scripts_text)
        return scripts_text + (f"\n\n[代码检出的套话] {'、'.join(hits)}" if hits else "")
    parts = []
    for i, d in enumerate(drafts, 1):
        body = json.dumps(d, ensure_ascii=False)
        hits = find_cliches(body)
        parts.append(f"第{i}条：{body}\n[代码检出的套话] {'、'.join(hits) if hits else '无'}")
    return "\n\n".join(parts)


async def edit_scripts(scripts_text: str, theme: str, facts: str = "") -> str:
    """Editor pass; returns the same JSON-array text the old review step returned. Falls back
    to the drafts as they are if the editor fails."""
    user = f"选题：{theme}\n\n素材卡：\n{facts or '（无）'}\n\n解说稿：\n{_annotate(scripts_text)}"
    try:
        resp = await get_deepseek().chat.completions.create(
            model=get_settings().deepseek_model,
            messages=[{"role": "system", "content": EDITOR_PROMPT}, {"role": "user", "content": user}],
            max_tokens=3500,
        )
        edited = (resp.choices[0].message.content or "").strip()
    except Exception as exc:  # noqa: BLE001
        log.warning("[审稿] 失败，用原稿: %s", exc)
        return scripts_text
    if not parse_json_array(edited):
        log.warning("[审稿] 返回不是 JSON 数组，用原稿")
        return scripts_text
    best = parse_json_array(edited)[0]
    log.info("[审稿] 第1条评分=%s 剩余套话=%s", best.get("score"), find_cliches(json.dumps(best, ensure_ascii=False)))
    return edited
