"""带货脚本 / 分镜规划：钩子 → 痛点 → 卖点 → 背书 → 下单引导。"""
from __future__ import annotations

import logging
import math
from collections.abc import Callable
from difflib import SequenceMatcher

from core.parsers import parse_json_object
from integrations.llm_client import call_deepseek
from pipeline.ecommerce_video.compliance import COMPLIANCE_RULES_PROMPT, sanitize
from pipeline.ecommerce_video.guidance import action_text
from pipeline.ecommerce_video.models import (
    CAMERA_MOVES,
    SHOT_ROLES,
    SHOT_TYPES,
    ProductInput,
    ProductProfile,
    ProductScript,
    Shot,
)
from pipeline.ecommerce_video.playbooks import PLAYBOOKS, Playbook

log = logging.getLogger(__name__)

# 口播语速（带货偏快）：约 5 字/秒。15~30s 对应 75~150 字。
CHARS_PER_SEC = 5.5      # 默认配音实测（含标点）
MIN_FILL = 0.85          # 指定片长时，口播至少写满这么多
MIN_TOTAL_CHARS = 70
MAX_TOTAL_CHARS = 150
MIN_SHOTS, MAX_SHOTS = 5, 7
ONSCREEN_MAX = 10

_SYSTEM = (
    "你是抖音头部带货短视频编导，擅长 15~30 秒的高转化口播脚本。只输出 JSON。\n"
    "口播要求：口语化、短句、有节奏感，像真人主播在跟朋友安利，不要书面语、不要排比堆砌。\n"
    + COMPLIANCE_RULES_PROMPT
)

_USER = """\
【商品】{name}（{category}）
【标题】{title}
【卖点】{points}
【目标人群】{users}
【可用场景】{scenes}
【价格】{price}
【商品图】（序号从 0 开始）
{images}
【可特写部位】{parts}

请写一条 {min_shots}~{max_shots} 个镜头的抖音带货视频，口播总字数 {min_chars}~{max_chars} 字。
结构：{structure}

镜头类型 type 只能是：
{type_guide}

运镜 camera 只能是：{cameras}（幅度都很小）。
onscreen_text 是画面上的大字贴纸，≤{onscreen_max} 字，提炼该镜核心卖点。

输出 JSON：
{{
  "hook_title": "首屏大标题 ≤12 字",
  "shots": [
    {{"role": "hook", "type": "{first_type}", "narration": "口播", "onscreen_text": "贴纸", "image_index": 0, "scene_prompt": "", "part": "", "camera": "push_in"}}
  ]
}}"""


def _playbook(profile: ProductProfile) -> Playbook:
    return PLAYBOOKS.get(profile.playbook, PLAYBOOKS["hard_goods"])


def _spoken_chars(product: ProductInput) -> int:
    """指定片长念得完的字数：扣掉镜头间隙和结尾停顿。"""
    gaps = 1.0 + 0.2 * (4 if product.target_sec <= 15 else 7)
    return round((product.target_sec - gaps) * CHARS_PER_SEC)


def limits(product: ProductInput, pb: Playbook) -> tuple[int, int, int, int]:
    """(最少镜头, 最多镜头, 最少字数, 最多字数)；指定片长时按语速换算。"""
    if not product.target_sec:
        return pb.min_shots, pb.max_shots, pb.min_chars, pb.max_chars
    chars = _spoken_chars(product)
    shots = (3, 4) if product.target_sec <= 15 else (6, 7)
    return *shots, round(chars * MIN_FILL), chars


def shot_chars(product: ProductInput, n_shots: int) -> int:
    """指定片长时每镜口播的字数上限；0 表示不限。"""
    if not product.target_sec:
        return 0
    return math.ceil(_spoken_chars(product) / max(1, n_shots)) + 2


def length_issues(narrations: list[str], product: ProductInput, *, short: bool = False) -> list[str]:
    """指定片长时，口播太长（short 时也看太短）、或几镜说的是同一句话，返回给大模型的修改意见。"""
    if not product.target_sec:
        return []
    issues, most = [], shot_chars(product, len(narrations))
    total, limit = sum(map(len, narrations)), _spoken_chars(product)
    if total > limit * 1.15:
        issues.append(f"口播共 {total} 字，{product.target_sec} 秒念不完。压到 {limit} 字以内，每镜不超过 {most} 字")
    if short and total < limit * MIN_FILL:
        issues.append(f"口播只有 {total} 字，撑不满 {product.target_sec} 秒。补到 {round(limit * 0.92)} 字左右，每镜约 "
                      f"{round(limit * 0.92 / max(1, len(narrations)))} 字：把画面里看得见的样子、动作和场景说具体，"
                      "不编功效和口感，不重复别的镜头")
    for i, a in enumerate(narrations):
        for j in range(i):
            if SequenceMatcher(None, narrations[j], a).ratio() > 0.6:
                issues.append(f"镜头 {i} 和镜头 {j} 说的几乎一样，换一句，没有新内容就写短")
                break
    return issues


def available_parts(profile: ProductProfile) -> list[str]:
    parts: list[str] = []
    for a in profile.analyses:
        for k in (a.get("parts") or {}):
            if k not in parts:
                parts.append(k)
    return parts


def _build_prompt(product: ProductInput, profile: ProductProfile) -> str:
    pb = _playbook(profile)
    min_shots, max_shots, min_chars, max_chars = limits(product, pb)
    images = "\n".join(
        f"{i}. {note or '商品图'}" for i, note in enumerate(profile.image_notes or [""] * len(product.image_paths))
    )
    return _USER.format(
        name=profile.name,
        category=profile.category,
        title=product.title,
        points="；".join(profile.selling_points),
        users=profile.target_users or "未指定",
        scenes="；".join(profile.use_scenes) or "由你根据品类设定",
        price=f"{product.price_note}{product.price}" if product.price else "不提价格",
        images=images,
        min_shots=min_shots,
        max_shots=max_shots,
        min_chars=min_chars,
        max_chars=max_chars,
        cameras=" / ".join(CAMERA_MOVES),
        onscreen_max=ONSCREEN_MAX,
        parts="、".join(available_parts(profile)) or "无（不要用 part 类型）",
        structure=pb.structure,
        type_guide=pb.type_guide,
        first_type=pb.first_type,
    )


def normalize_script(data: dict, product: ProductInput, profile: ProductProfile) -> ProductScript:
    """把 LLM 输出修正为可执行的分镜：字段兜底、合规清洗、结构约束。"""
    n_images = len(product.image_paths)
    pb = _playbook(profile)
    parts_ok = available_parts(profile)
    raw_shots = [s for s in (data.get("shots") or []) if isinstance(s, dict)]
    if len(raw_shots) < 3:
        raise RuntimeError(f"脚本镜头过少（{len(raw_shots)}），无法成片")
    raw_shots = raw_shots[:limits(product, pb)[1]]

    flags: list[str] = []
    shots: list[Shot] = []
    for i, s in enumerate(raw_shots):
        narration, hits = sanitize(str(s.get("narration") or "").strip())
        onscreen, hits2 = sanitize(str(s.get("onscreen_text") or "").strip())
        flags += hits + hits2
        if not narration:
            continue

        role = s.get("role") if s.get("role") in SHOT_ROLES else "selling_point"
        stype = s.get("type") if s.get("type") in pb.shot_types else pb.shot_types[0]
        part = str(s.get("part") or "").strip()
        if stype == "part" and part not in parts_ok:
            # 模型选了看不到的部位：有别的可用部位就换一个，否则改成整体上身图
            stype, part = ("part", parts_ok[len(shots) % len(parts_ok)]) if parts_ok else ("fit", "")
        camera = s.get("camera") if s.get("camera") in CAMERA_MOVES else "push_in"
        try:
            img = int(s.get("image_index", 0))
        except (TypeError, ValueError):
            img = 0
        if not 0 <= img < n_images:
            img = profile.best_hero_image
        scene_prompt = str(s.get("scene_prompt") or "").strip()
        if stype == "scene" and not scene_prompt:
            scene_prompt = profile.use_scenes[0] if profile.use_scenes else "明亮干净的居家桌面，柔和自然光"
        if stype == "lifestyle" and not scene_prompt:
            scene_prompt = "a young person walking outdoors in natural light, full body, candid street style"

        shots.append(Shot(
            index=len(shots), role=role, type=stype, narration=narration,
            onscreen_text=onscreen[:ONSCREEN_MAX], image_index=img,
            scene_prompt=scene_prompt, camera=camera, part=part if stype == "part" else "",
        ))

    if not shots:
        raise RuntimeError("脚本没有可用口播")

    # 结构约束：cta 只能是最后一镜，且最后一镜必须是 cta
    for s in shots[:-1]:
        if s.type == "cta":
            s.type = pb.shot_types[0] if pb.shot_types[0] != "cta" else "hero"
    last = shots[-1]
    last.type, last.role = "cta", "cta"
    last.image_index = profile.best_hero_image
    shots[0].role = "hook"
    shots[0].type = pb.first_type
    if pb.first_type == "motion":
        shots[0].camera = "push_in"

    hook_title, hits = sanitize(str(data.get("hook_title") or profile.name).strip())
    flags += hits

    script = ProductScript(hook_title=hook_title[:12], shots=shots, compliance_flags=sorted(set(flags)))
    total = len(script.full_narration)
    if total > limits(product, pb)[3] * 1.3:
        log.warning("[电商] 口播 %d 字偏长，成片可能超过 30 秒", total)
    return script


async def write_script(product: ProductInput, profile: ProductProfile, *,
                       charge: Callable[[], None] | None = None) -> ProductScript:
    prompt = _build_prompt(product, profile)
    if product.target_sec:
        _, n, least, _ = limits(product, _playbook(profile))
        prompt += (f"\n\n成片 {product.target_sec} 秒：每镜口播 {round(least / n)}~{shot_chars(product, n)} 字，"
                   f"全片不少于 {least} 字，一镜只说一件事，各镜不要重复。"
                   "每镜的 image_index 选画面和这句口播对得上的那张图，几张图尽量都用上。"
                   f"最后一镜的口播必须{f'说出{product.price_note}{product.price}，并' if product.price else ''}"
                   f"引导「{action_text('commerce', product.cta_text)}」，价格只在这一镜说。")
    feedback = ""
    last_err: Exception | None = None
    drafts: list[tuple[tuple[int, int], ProductScript]] = []
    attempts = 3 if product.target_sec else 2
    for attempt in range(attempts):
        if charge:
            charge()
        raw = await call_deepseek(_SYSTEM, prompt + feedback, temperature=0.8)
        data = parse_json_object(raw)
        try:
            script = normalize_script(data, product, profile)
        except RuntimeError as e:
            last_err = e
            log.warning("[电商] 脚本第 %d 次不可用: %s", attempt + 1, e)
            continue
        total = len(script.full_narration)
        if not product.target_sec and total < limits(product, _playbook(profile))[2] * 0.7 and attempt == 0:
            log.warning("[电商] 口播仅 %d 字，重写一次", total)
            last_err = RuntimeError(f"口播过短（{total} 字）")
            continue
        issues = length_issues([s.narration for s in script.shots], product, short=True)
        if product.target_sec:
            drafts.append(((len(issues), abs(total - _spoken_chars(product))), script))
        if issues and attempt < attempts - 1:
            log.warning("[电商] 脚本重写一次: %s", "；".join(issues))
            last_err = RuntimeError("；".join(issues))
            lines = "\n".join(f"{s.index}. {s.narration}" for s in script.shots)
            feedback = f"\n\n【上一次的口播】\n{lines}\n【问题，请修正】\n" + "\n".join(issues)
            continue
        if drafts:  # 几稿里留问题最少、长度最接近的
            script = min(drafts, key=lambda d: d[0])[1]
            total = len(script.full_narration)
        log.info("[电商] 脚本: %d 镜 / %d 字 / 预计 %.0fs", len(script.shots), total, total / CHARS_PER_SEC)
        return script
    if drafts:
        return min(drafts, key=lambda d: d[0])[1]
    raise RuntimeError(f"带货脚本生成失败: {last_err}")
