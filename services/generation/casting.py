"""A fresh on-screen character for every video the user did not cast.

Before this, a job with no character picked always fell back to the first built-in example
(usually 苏晚), so every video showed the same face. Now:

- the LLM reads the chosen script and decides whether a person should appear on screen at all
  (a pour-over coffee explainer does not need one);
- if one should, it designs a character to fit this video, and Kling generates a portrait that
  every shot of this video then uses as its reference, so the face stays the same within the
  video but differs between videos.

Built-in and user-created characters are used only when picked explicitly. Set AUTO_CAST=false
to go back to the old fallback.
"""
from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass

from config.settings import get_settings
from core.parsers import parse_json_object
from integrations.llm_client import get_deepseek
from layers.L2_creative.character_manager import CharacterProfile, Voice

log = logging.getLogger(__name__)

CAST_SYSTEM_PROMPT = (
    "你是短视频选角导演。读下面这条视频的选题和解说稿，判断画面里需不需要一个固定出镜的人物，需要的话为这条视频设计一个新角色。\n"
    "判断标准：\n"
    "- 讲物件、食物、产品、自然、科技原理、历史事件等，用物件特写和场景就能讲清楚的 → 不需要人物\n"
    "- 讲故事、情感、人物经历、生活方式、需要有人演示或表达情绪的 → 需要人物\n"
    "设计要求：贴合选题和受众，避免千篇一律的网红脸；年龄、长相、发型、穿着要具体，能直接用来生成照片。\n"
    "只输出严格 JSON：\n"
    '{"needs_person": true, "display_name": "中文名", "gender": "female|male", "age": 30, '
    '"description": "一句话中文人设", '
    '"visual_tags": "English appearance tags: age, ethnicity, face, hair, clothing, vibe (under 60 words)"}\n'
    '不需要人物时只输出 {"needs_person": false}'
)

PORTRAIT_PROMPT = (
    "photorealistic portrait photo of {tags}, facing the camera, head and shoulders, neutral clean background, "
    "soft natural key light, natural skin texture, sharp focus on the eyes, 85mm lens, no text"
)


def voice_for(gender: str, style_voice: str) -> str:
    """A cast character has no voice preset of its own: use the style's narrator voice, switched
    to the character's gender when the two disagree."""
    gender = (gender or "").lower()
    if gender.startswith("f") and "female" not in style_voice and style_voice.startswith("narrator"):
        return "narrator_female_calm"
    if gender.startswith("m") and ("female" in style_voice or not style_voice.startswith("narrator")):
        return "narrator_male"
    return style_voice


@dataclass
class CastDecision:
    needs_person: bool
    display_name: str = ""
    gender: str = ""
    description: str = ""
    visual_tags: str = ""


def parse_cast(raw: str) -> CastDecision | None:
    data = parse_json_object(raw or "")
    if not isinstance(data, dict) or "needs_person" not in data:
        return None
    if not data.get("needs_person"):
        return CastDecision(needs_person=False)
    tags = str(data.get("visual_tags") or "").strip()
    if not tags:
        return None
    return CastDecision(
        needs_person=True,
        display_name=str(data.get("display_name") or "主角").strip()[:12],
        gender=str(data.get("gender") or "").strip().lower(),
        description=str(data.get("description") or "").strip()[:120],
        visual_tags=tags[:400],
    )


async def design_cast(theme: str, script: str) -> CastDecision | None:
    cfg = get_settings()
    resp = await get_deepseek().chat.completions.create(
        model=cfg.deepseek_model,
        messages=[
            {"role": "system", "content": CAST_SYSTEM_PROMPT},
            {"role": "user", "content": f"选题：{theme}\n\n解说稿：\n{script[:3000]}"},
        ],
        max_tokens=400,
    )
    return parse_cast(resp.choices[0].message.content or "")


async def cast_for_video(theme: str, script: str, style_voice: str = "narrator_male") -> tuple[bool, CharacterProfile | None]:
    """Returns (decided, character). ``decided`` is False when casting itself failed, so the
    caller can say so; the job then simply goes on without a character rather than reusing a
    built-in face."""
    from layers.L3_visual.text_to_image import generate_image

    try:
        decision = await design_cast(theme, script)
    except Exception as exc:  # noqa: BLE001 - casting must never stop a job
        log.warning("[选角] LLM 失败，本条不放固定人物: %s", exc)
        return False, None
    if decision is None:
        log.warning("[选角] LLM 返回无法解析，本条不放固定人物")
        return False, None
    if not decision.needs_person:
        log.info("[选角] 本条选题不需要出镜人物")
        return True, None

    key = f"cast_{uuid.uuid4().hex[:8]}"
    folder = get_settings().output_dir / "casting" / key
    os.makedirs(folder, exist_ok=True)
    portrait = folder / "front.png"
    try:
        await generate_image(
            prompt=PORTRAIT_PROMPT.format(tags=decision.visual_tags),
            output_path=str(portrait),
            aspect_ratio="3:4",
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("[选角] 定妆照生成失败，本条只靠文字描述人物: %s", exc)
    character = CharacterProfile(
        key=key,
        display_name=decision.display_name,
        description=decision.description,
        visual_tags=decision.visual_tags,
        # absolute path: _resolve() joins it onto the config folder, which keeps it as is
        ref_images={"front": str(portrait.resolve())} if portrait.is_file() else {},
        builtin=False,
        voice=Voice(tts_id=voice_for(decision.gender, style_voice)),
    )
    log.info("[选角] 新角色 %s（定妆照=%s）", character.display_name, bool(character.ref_images))
    return True, character
