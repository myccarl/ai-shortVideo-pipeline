"""商品理解：读商品图 + 详情 → 结构化 ProductProfile。

视觉模型只描述图里「看得见」的东西；卖点只能来自用户给的详情文案。
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from core.parsers import parse_json_object
from integrations.llm_client import call_deepseek, call_glm4v
from pipeline.ecommerce_video import assets as A
from pipeline.ecommerce_video.compliance import COMPLIANCE_RULES_PROMPT, sanitize
from pipeline.ecommerce_video.models import ProductInput, ProductProfile
from pipeline.ecommerce_video.playbooks import pick_playbook

log = logging.getLogger(__name__)

_IMAGE_PROMPT = (
    "这是一张电商商品图。请用 60 字以内客观描述：商品是什么、颜色、材质质感、形状、"
    "画面构图（白底/实拍/细节特写/模特使用）、背景是否为纯白或纯色。"
    "只描述看得见的内容，不要推测功效，不要输出商品上的文字以外的品牌猜测。"
)

_PROFILE_SYSTEM = (
    "你是资深电商短视频策划，负责把商品资料整理成结构化档案。只输出 JSON。\n"
    + COMPLIANCE_RULES_PROMPT
)

_PROFILE_USER = """\
【商品标题】{title}
【商品详情】
{details}

【商品图片描述】（序号从 0 开始）
{image_notes}

请输出 JSON：
{{
  "name": "简短商品名（≤12字）",
  "category": "品类",
  "appearance": "英文外观描述，供 AI 场景生成参考，40 词以内，只写颜色/材质/形状",
  "selling_points": ["3~5 条卖点，每条 ≤16 字，必须能在商品详情中找到依据"],
  "target_users": "目标人群",
  "use_scenes": ["2~4 个具体使用场景，中文，如『清晨厨房的木质台面』"],
  "best_hero_image": 最适合做主视觉的图片序号（优先纯色背景、商品完整清晰）
}}"""


async def describe_images(image_paths: list[str]) -> list[str]:
    async def _one(path: str) -> str:
        try:
            return (await asyncio.to_thread(call_glm4v, path, _IMAGE_PROMPT)).strip()
        except Exception as e:  # 单图失败不阻断
            log.warning("[电商] 商品图理解失败 %s: %s", path, e)
            return ""

    return list(await asyncio.gather(*(_one(p) for p in image_paths)))


async def analyze_images(product: ProductInput) -> list[A.ImageAnalysis]:
    """电商新管线：每张图做素材体检（类型 / 商品框 / 叠加物 / 部位），合并人工标注的叠加物。"""
    results = list(await asyncio.gather(*(A.analyze_image(p) for p in product.image_paths)))
    for item in product.manual_overlays or []:
        try:
            idx = int(item.get("image", 0))
        except (TypeError, ValueError):
            continue
        box = A._box(item.get("box"))
        if box and 0 <= idx < len(results):
            results[idx].manual_overlays.append(box)
    return results


async def understand_product(product: ProductInput, *,
                             charge: Callable[[int], None] | None = None) -> ProductProfile:
    if not product.image_paths:
        raise ValueError("至少需要 1 张商品参考图")

    if charge:
        charge(len(product.image_paths))
    analyses = await analyze_images(product)
    notes = [a.notes for a in analyses]
    notes_text = "\n".join(f"{i}. {n or '（无法识别）'}" for i, n in enumerate(notes))

    if charge:
        charge(1)
    raw = await call_deepseek(
        _PROFILE_SYSTEM,
        _PROFILE_USER.format(title=product.title, details=product.details.strip(), image_notes=notes_text),
        temperature=0.3,
    )
    data = parse_json_object(raw)
    if not data:
        raise RuntimeError(f"商品理解返回无法解析: {raw[:200]}")

    flags: list[str] = []
    points: list[str] = []
    for p in data.get("selling_points") or []:
        clean, hits = sanitize(str(p))
        flags.extend(hits)
        if clean:
            points.append(clean)
    if not points:
        raise RuntimeError("商品理解未得到任何可用卖点，请补充商品详情")

    hero = data.get("best_hero_image", 0)
    try:
        hero = int(hero)
    except (TypeError, ValueError):
        hero = 0
    if not 0 <= hero < len(product.image_paths):
        hero = 0

    playbook = pick_playbook(str(data.get("category") or ""), product.title, product.category_hint)
    warnings: list[str] = []
    for i, a in enumerate(analyses):
        if a.kind == "poster":
            warnings.append(f"第 {i + 1} 张图是文字较多的海报图，AI 生成时容易复刻文字")
        if a.all_overlays:
            warnings.append(f"第 {i + 1} 张图有 {len(a.all_overlays)} 处角标/贴纸/文字，已自动抹掉")
    if playbook.key == "apparel" and not any(a.parts for a in analyses):
        warnings.append("没有定位到商品部位，部位特写镜头会用整体图代替")

    profile = ProductProfile(
        name=str(data.get("name") or product.title)[:20],
        category=str(data.get("category") or ""),
        appearance=str(data.get("appearance") or ""),
        selling_points=points[:5],
        target_users=str(data.get("target_users") or ""),
        use_scenes=[str(s) for s in (data.get("use_scenes") or [])][:4],
        image_notes=notes,
        best_hero_image=hero,
        compliance_flags=sorted(set(flags)),
        playbook=playbook.key,
        analyses=[a.to_dict() for a in analyses],
        asset_warnings=warnings,
    )
    log.info("[电商] 商品档案: %s / %d 卖点 / hero=#%d", profile.name, len(profile.selling_points), hero)
    return profile
