"""带货脚本 / 分镜规划：钩子 → 痛点 → 卖点 → 背书 → 下单引导。"""
from __future__ import annotations

import logging
from collections.abc import Callable

from core.parsers import parse_json_object
from integrations.llm_client import call_deepseek
from pipeline.ecommerce_video.compliance import COMPLIANCE_RULES_PROMPT, sanitize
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
CHARS_PER_SEC = 5.0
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


def limits(product: ProductInput, pb: Playbook) -> tuple[int, int, int, int]:
    """(最少镜头, 最多镜头, 最少字数, 最多字数)；指定片长时按语速换算。"""
    if not product.target_sec:
        return pb.min_shots, pb.max_shots, pb.min_chars, pb.max_chars
    chars = round(product.target_sec * CHARS_PER_SEC)
    shots = (3, 4) if product.target_sec <= 15 else (6, 7)
    return *shots, round(chars * 0.8), chars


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
    last_err: Exception | None = None
    for attempt in range(2):
        if charge:
            charge()
        raw = await call_deepseek(_SYSTEM, prompt, temperature=0.8)
        data = parse_json_object(raw)
        try:
            script = normalize_script(data, product, profile)
        except RuntimeError as e:
            last_err = e
            log.warning("[电商] 脚本第 %d 次不可用: %s", attempt + 1, e)
            continue
        total = len(script.full_narration)
        if total < limits(product, _playbook(profile))[2] * 0.7 and attempt == 0:
            log.warning("[电商] 口播仅 %d 字，重写一次", total)
            last_err = RuntimeError(f"口播过短（{total} 字）")
            continue
        log.info("[电商] 脚本: %d 镜 / %d 字 / 预计 %.0fs", len(script.shots), total, total / CHARS_PER_SEC)
        return script
    raise RuntimeError(f"带货脚本生成失败: {last_err}")
