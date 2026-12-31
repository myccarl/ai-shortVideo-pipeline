"""卖点校验：脚本写完后，逐镜头核对口播 / 贴字是否都能在商品标题和详情里找到依据。

两层：
1. 大模型核对：找出无依据的说法，只用有依据的卖点改写该镜头（字数相近、口语化）；
   上身场景（lifestyle）的英文画面描述同时改成与口播一致的场景。
2. 规则兜底：结尾引导不出现「左下角 / 右下角」等与画面按钮不一致的方位词，统一指向下方小黄车。

核对失败不阻断出片，只在报告里记一条告警。
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable

from core.parsers import parse_json_object
from integrations.llm_client import call_deepseek
from pipeline.ecommerce_video.compliance import sanitize
from pipeline.ecommerce_video.guidance import action_text
from pipeline.ecommerce_video.models import ProductInput, ProductScript
from pipeline.ecommerce_video.script import length_issues, shot_chars

log = logging.getLogger(__name__)

_SYSTEM = (
    "你是严格的电商广告审核员兼文案编辑。只输出 JSON。\n"
    "你的任务：检查带货视频每个镜头的口播和贴字，凡是商品标题和商品详情里找不到依据的功效、材质、性能、"
    "体感、适用人群、身材修饰等说法，都算「无依据」。常识性的场景描述（如『爬山』『通勤』）只要详情里"
    "提到了相关用途就算有依据。不要放过任何一条无依据卖点，也不要误伤有依据的内容。"
)

_USER = """\
【商品标题】{title}
【商品详情】{details}
【价格】{price}
【结尾引导语】{cta}
{visible}
【分镜】（JSON 数组，按顺序）
{shots}

请逐镜头检查并输出 JSON：
{{
  "shots": [
    {{
      "index": 镜头序号,
      "unsupported": ["该镜头里无依据的说法原文片段，没有则为空数组"],
      "narration": "改写后的口播：删掉无依据的说法后，{rewrite}",
      "onscreen_text": "改写后的贴字（≤10 字，同样只能用有依据的卖点）",
      "scene_prompt": "仅 lifestyle 镜头填写：英文，描述与口播一致的人物和场景（如口播说通勤就写城市街道），全身、自然光；其他镜头留空"
    }}
  ]
}}
结尾一镜的口播要引导到「{cta}」，不要出现『左下角』『右下角』等方位词。镜头数量和顺序保持不变。
{feedback}"""

_REWRITE = (
    "用【商品详情】里其他有依据的卖点补足（如面料、保暖、版型、口袋、适用场景），字数不少于原文的 80%，"
    "口语化短句、有带货感；相邻镜头不要重复同一个卖点；没有问题就原样返回"
)
# 指定了片长：宁可短，不凑字数。详情写得少时，凑字数只会让每一镜都念同一句话
_REWRITE_SHORT = (
    "有别的依据就换一个没说过的点，长度和原文差不多；没有就写短，不要凑字数；每镜不超过 {most} 字；"
    "各镜不要重复同一句话或同一个卖点，价格和净含量各只说一次；口语化短句；没有问题就原样返回"
)
_VISIBLE = """【商品图里看得见的】
{notes}
（颜色、图案、包装样式、画面里的动作和场景，图上看得见就算有依据；口感、香气、功效、材质、产地、工艺不算，不能从图上推断。
对外观的主观感受（好看、清爽、耐看）、日常使用场景（早上、办公室、阳台）、开场的提问和烦恼，都不是卖点，不需要依据，原样保留；
但说自己用过多久、别人怎么评价、比别家好，仍然要有依据）
"""

# 改写后的口播至少保留原文这么多字（不然带货感会变弱）
MIN_LENGTH_RATIO = 0.8

_DIRECTION = re.compile(r"(左下角|右下角|左下方|右下方|左下|右下)")


def fix_cta_direction(text: str) -> str:
    """规则兜底：结尾方位词统一成「下方」，和画面上的「点击下方小黄车 ↓」按钮一致。"""
    return _DIRECTION.sub("下方", text)


def too_short(script: ProductScript, data: dict) -> list[str]:
    """找出改写后明显变短的镜头，返回给大模型的反馈。"""
    issues = []
    by_index = {s.index: s for s in script.shots}
    for item in (data or {}).get("shots") or []:
        try:
            shot = by_index[int(item.get("index"))]
        except (KeyError, TypeError, ValueError):
            continue
        new = str(item.get("narration") or "").strip()
        if item.get("unsupported") and new and len(new) < len(shot.narration) * MIN_LENGTH_RATIO:
            issues.append(
                f"镜头 {shot.index}：改写后只有 {len(new)} 字（原文 {len(shot.narration)} 字），"
                f"请用详情里其他有依据的卖点补足到 {int(len(shot.narration) * MIN_LENGTH_RATIO)} 字以上"
            )
    return issues


def _after(script: ProductScript, data: dict) -> list[str]:
    """按核对结果改写后，各镜的口播会是什么。"""
    new = {}
    for item in (data or {}).get("shots") or []:
        if item.get("unsupported") and str(item.get("narration") or "").strip():
            new[str(item.get("index"))] = str(item["narration"]).strip()
    return [new.get(str(s.index), s.narration) for s in script.shots]


def apply_review(script: ProductScript, data: dict) -> list[str]:
    """把核对结果写回分镜。返回无依据说法列表（用于报告）。口播有改动的镜头会清空配音，等待重配。"""
    removed: list[str] = []
    by_index = {}
    for item in (data or {}).get("shots") or []:
        try:
            by_index[int(item.get("index"))] = item
        except (TypeError, ValueError):
            continue
    for shot in script.shots:
        item = by_index.get(shot.index)
        if not item:
            continue
        bad = [str(x).strip() for x in (item.get("unsupported") or []) if str(x).strip()]
        if bad:
            new_narr, _ = sanitize(str(item.get("narration") or "").strip())
            if new_narr and new_narr != shot.narration:
                shot.narration = new_narr
                shot.audio_path, shot.audio_duration_ms, shot.word_timestamps = "", 0, []
            onscreen, _ = sanitize(str(item.get("onscreen_text") or "").strip())
            if onscreen:
                shot.onscreen_text = onscreen[:10]
            removed += [f"镜头{shot.index + 1}：{b}" for b in bad]
        scene = str(item.get("scene_prompt") or "").strip()
        if shot.type == "lifestyle" and scene and not shot.clip_path:
            shot.scene_prompt = scene  # 画面还没生成时才改，避免已付费的镜头和描述对不上
    last = script.shots[-1] if script.shots else None
    if last is not None:
        fixed = fix_cta_direction(last.narration)
        if fixed != last.narration:
            last.narration = fixed
            last.audio_path, last.audio_duration_ms, last.word_timestamps = "", 0, []
            removed.append("结尾：方位词改为「下方」")
    return removed


# 校验轮数：第 1 轮删改 + 补足，第 2 轮复核补足后的句子（补足时也可能带进新的无依据说法）
MAX_ROUNDS = 2


async def _review_once(script: ProductScript, product: ProductInput,
                       charge: Callable[[], None] | None, visible: list[str]) -> dict:
    """调一次大模型核对当前分镜；改写偏短时带反馈重写一次。失败返回 {}。"""
    shots = [
        {"index": s.index, "type": s.type, "narration": s.narration, "onscreen_text": s.onscreen_text,
         "scene_prompt": s.scene_prompt if s.type == "lifestyle" else ""}
        for s in script.shots
    ]

    def build(feedback: str = "") -> str:
        return _USER.format(
            title=product.title,
            details=product.details.strip() or "（无）",
            price=f"{product.price_note}{product.price}" if product.price else "未提供",
            cta=action_text("commerce", product.cta_text),
            visible=_VISIBLE.format(notes="\n".join(visible)) if visible else "",
            rewrite=_REWRITE_SHORT.format(most=shot_chars(product, len(shots))) if product.target_sec else _REWRITE,
            shots=json.dumps(shots, ensure_ascii=False, indent=1),
            feedback=f"\n【上一次的问题，请修正】\n{feedback}" if feedback else "",
        )

    data: dict = {}
    feedback = ""
    for _ in range(2):
        if charge:
            charge()
        try:
            raw = await call_deepseek(_SYSTEM, build(feedback), temperature=0.2)
            data = parse_json_object(raw) or {}
        except Exception as e:  # noqa: BLE001
            log.warning("[电商] 卖点校验调用失败，只做规则兜底：%s", e)
            return {}
        issues = length_issues(_after(script, data), product) if product.target_sec else too_short(script, data)
        if not issues:
            break
        feedback = "\n".join(issues)
        log.info("[电商] 卖点改写不合要求，带反馈重写：%s", feedback)
    return data


def ensure_price(script: ProductScript, product: ProductInput) -> None:
    """指定片长时，结尾一定要报价格并引导下单；大模型漏了就用固定的一句。"""
    if not product.target_sec or not product.price or not script.shots:
        return
    last = script.shots[-1]
    number = re.sub(r"[^\d.]", "", product.price)
    if number and number not in last.narration and not re.search(r"[\d一二三四五六七八九十百千][块元]", last.narration):
        last.narration = f"{product.price_note}{product.price}，{action_text('commerce', product.cta_text)}。"


def _has_unsupported(data: dict) -> bool:
    return any((item.get("unsupported") or []) for item in (data or {}).get("shots") or [])


async def review_claims(script: ProductScript, product: ProductInput, *,
                        charge: Callable[[], None] | None = None, visible: list[str] | None = None) -> list[str]:
    """逐镜头校验卖点，原地改写分镜，返回被删改的无依据说法。失败时只做规则兜底。

    visible 是每张商品图的客观描述：图上看得见的外观算有依据。

    第 1 轮删改并补足；若有改动，第 2 轮复核改写后的句子，补足时带进的新说法同样删改。
    """
    removed: list[str] = []
    for round_no in range(1, MAX_ROUNDS + 1):
        data = await _review_once(script, product, charge, visible or [])
        if round_no > 1 and not _has_unsupported(data):
            break
        removed += [f"{'复核' if round_no > 1 else ''}{r}" for r in apply_review(script, data)]
        if not _has_unsupported(data):
            break
    ensure_price(script, product)
    log.info("[电商] 卖点校验：删改 %d 处%s", len(removed), f"（{'；'.join(removed)}）" if removed else "")
    return removed
