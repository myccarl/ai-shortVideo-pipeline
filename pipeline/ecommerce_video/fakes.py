"""电商新管线的假模式：不调用任何付费接口，本地走完全流程，用来预览镜头结构和后期效果。

- 素材体检：按「上身裤装/上衣」常见构图给出启发式商品框和部位框；人工标注的叠加物照常抹掉
- 商品理解 / 写稿：按品类剧本模板生成（口播来自商品标题里的卖点词）
- 配音：复用主管线假 TTS（可播放的逐字合成音 + 字级时间戳）
- 文生图：本地合成占位图；图生视频：对真实首帧做缓推（画面接近真实效果，只是不会动作）
- 一致性评分：固定 8.5
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pipeline.ecommerce_video import assets as A
from pipeline.ecommerce_video import frames as F
from pipeline.ecommerce_video import script as script_mod
from pipeline.ecommerce_video import understand as understand_mod
from pipeline.ecommerce_video import visual as visual_mod
from pipeline.ecommerce_video import audio as audio_mod
from pipeline.ecommerce_video import claims as claims_mod

_ORIGINALS: list[tuple[Any, str, Any]] = []


def _patch(obj: Any, attr: str, value: Any) -> None:
    _ORIGINALS.append((obj, attr, getattr(obj, attr)))
    setattr(obj, attr, value)


def _keywords(title: str) -> list[str]:
    """从商品标题里挑卖点词（足够做占位口播）。"""
    words = [w for w in re.split(r"[\s，,。/|]+", title) if 1 < len(w) <= 8]
    picks = [w for w in words if any(k in w for k in ("加绒", "加厚", "冲锋", "直筒", "运动", "休闲", "保暖", "防风", "新款"))]
    return (picks or words)[:4]


async def _fake_analyze(path: str) -> A.ImageAnalysis:
    # 上身裤装常见构图：人站在画面中间，裤子占中下部
    return A.ImageAnalysis(
        kind="worn",
        product="商品",
        product_box=[0.26, 0.12, 0.74, 0.97],
        parts={
            "waist": [0.40, 0.18, 0.66, 0.30],
            "logo": [0.55, 0.20, 0.66, 0.27],
            "pocket": [0.55, 0.55, 0.66, 0.66],
            "hem": [0.30, 0.78, 0.70, 0.95],
            "fabric": [0.36, 0.35, 0.62, 0.55],
        },
        notes="模特穿着商品的实拍图（假模式启发式）",
    )


def _fake_profile_json(title: str, details: str = "") -> str:
    kws = [w for w in re.split(r"[\s，,。；;、]+", details) if 1 < len(w) <= 10][:4] or _keywords(title)
    apparel = any(w in title for w in ("裤", "衣", "裙", "外套"))
    return json.dumps({
        "name": title[:12],
        "category": "男装裤子" if apparel else "日用品",
        "appearance": "black straight-leg softshell trousers with drawstring waist and zip pocket",
        "selling_points": [*(kws or ["好穿耐看"]), "直筒版型不挑腿型"][:5],
        "target_users": "通勤和户外都要穿的年轻人",
        "use_scenes": ["周末爬山", "城市通勤", "冬天骑行"],
        "best_hero_image": 0,
    }, ensure_ascii=False)


def _fake_script_json(prompt: str) -> str:
    points = re.search(r"【卖点】(.+)", prompt)
    kws = [w for w in (points.group(1).split("；") if points else []) if w] or ["好穿"]
    k0 = kws[0]
    k1 = kws[1] if len(kws) > 1 else "直筒"
    return json.dumps({
        "hook_title": "冬天爬山腿不冷",
        "shots": [
            {"role": "hook", "type": "motion", "narration": "冬天爬山腿冷的，一定要看这条裤子。", "onscreen_text": "冬天腿不冷", "camera": "push_in"},
            {"role": "selling_point", "type": "part", "part": "fabric", "narration": f"{k0}，一上身就感觉暖和。", "onscreen_text": k0[:10], "camera": "push_in"},
            {"role": "selling_point", "type": "part", "part": "pocket", "narration": "侧边拉链口袋，手机钥匙不会掉。", "onscreen_text": "拉链口袋", "camera": "pan_right"},
            {"role": "selling_point", "type": "lifestyle", "narration": "爬山穿它，通勤也穿它。", "onscreen_text": "户外通勤两穿",
             "scene_prompt": "a young man walking on a city street at dusk, full body, candid street style", "camera": "push_in"},
            {"role": "selling_point", "type": "fit", "narration": f"{k1}版型不挑腿型，高个矮个都好看。", "onscreen_text": "不挑腿型", "camera": "pull_out"},
            {"role": "cta", "type": "cta", "narration": "喜欢的话，点下方小黄车带走。", "onscreen_text": "", "camera": "static"},
        ],
    }, ensure_ascii=False)


async def _fake_deepseek_understand(system: str, user: str, temperature: float = 0.3) -> str:
    title = re.search(r"【商品标题】(.+)", user)
    details = re.search(r"【商品详情】\n(.+?)\n\n", user, re.S)
    return _fake_profile_json(title.group(1).strip() if title else "商品", details.group(1).strip() if details else "")


async def _fake_deepseek_script(system: str, user: str, temperature: float = 0.8) -> str:
    return _fake_script_json(user)


async def _fake_generate_image(prompt: str, output_path: str, **kwargs) -> Any:
    from services.generation import fakes as gen_fakes

    gen_fakes._synthesize_image(output_path, color_hex="#5b6b7a", label="AI 上身场景（假）", scene_hint=prompt[:40])
    return None


async def _fake_image_to_video(image_path: str, prompt: str, output_path: str, duration_sec: int = 5, **kwargs) -> Any:
    F.ken_burns(image_path, output_path, float(duration_sec), "push_in")
    return None


async def _fake_consistency(reference: str, images: list[str]) -> tuple[float | None, str]:
    return 8.5, ""


def install() -> None:
    from services.generation import fakes as gen_fakes

    gen_fakes.install_fake_pipeline(force=True)  # 假 TTS（voiceover.synthesize_with_fallback）等
    from layers.L4_audio import voiceover

    _patch(audio_mod, "synthesize_with_fallback", voiceover.synthesize_with_fallback)
    _patch(A, "analyze_image", _fake_analyze)
    _patch(understand_mod, "call_deepseek", _fake_deepseek_understand)
    _patch(script_mod, "call_deepseek", _fake_deepseek_script)

    async def _fake_claims(system: str, user: str, temperature: float = 0.2) -> str:
        return json.dumps({"shots": []})  # 假模式：不改写，只走规则兜底

    _patch(claims_mod, "call_deepseek", _fake_claims)
    _patch(visual_mod, "generate_image", _fake_generate_image)

    async def _fake_image30(prompt: str, output_path: str, **kwargs) -> str:
        await _fake_generate_image(prompt, output_path)
        return output_path

    _patch(visual_mod, "kling_image30_generate", _fake_image30)

    async def _fake_refs_video(prompt: str, output_path: str, *, ref_image_paths: list[str], duration_sec: int = 5, **kw):
        F.ken_burns(ref_image_paths[0], output_path, float(duration_sec), "pull_out")
        return None

    _patch(visual_mod, "kling40_flash_refs_to_video", _fake_refs_video)
    _patch(visual_mod, "image_to_video", _fake_image_to_video)
    _patch(visual_mod, "score_consistency", _fake_consistency)


def uninstall() -> None:
    from services.generation import fakes as gen_fakes

    while _ORIGINALS:
        obj, attr, val = _ORIGINALS.pop()
        setattr(obj, attr, val)
    gen_fakes.uninstall_fake_pipeline()
