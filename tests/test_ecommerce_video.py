"""电商带货新管线（pipeline/ecommerce_video）：素材体检/清理、品类剧本、服装分镜、假模式端到端。"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from config.settings import get_settings
from pipeline.ecommerce_video import assets as A
from pipeline.ecommerce_video.models import ProductInput, ProductProfile
from pipeline.ecommerce_video.playbooks import pick_playbook
from pipeline.ecommerce_video.script import normalize_script

HAS_FFMPEG = shutil.which("ffmpeg") is not None


def _pants_image(path: Path) -> Path:
    """合成一张「模特穿黑裤子 + 左上角标 + 右侧红色贴纸」的测试图（不使用任何真实品牌图片）。"""
    im = Image.new("RGB", (770, 770), (120, 130, 140))
    d = ImageDraw.Draw(im)
    for y in range(0, 770, 6):  # 背景纹理
        d.line([(0, y), (770, y)], fill=(110 + (y % 30), 125, 138))
    d.rectangle([260, 150, 520, 740], fill=(15, 15, 18))       # 裤子
    d.rectangle([0, 0, 190, 110], fill=(255, 255, 255))         # 角标
    d.ellipse([560, 340, 720, 640], fill=(240, 60, 20))         # 贴纸
    im.save(path)
    return path


def test_remove_overlays_fills_sticker_with_surroundings(tmp_path):
    src = _pants_image(tmp_path / "p.png")
    out = A.remove_overlays(src, [[0, 0, 0.25, 0.15], [0.72, 0.44, 0.94, 0.85]], tmp_path / "c.jpg")
    arr = np.asarray(Image.open(out)).astype(int)
    sticker = arr[400:600, 600:690]
    logo = arr[10:90, 10:170]
    # 红色贴纸和白色角标都不在了，填进来的是背景的灰蓝色
    assert sticker[..., 0].mean() < 170 and abs(sticker[..., 0].mean() - sticker[..., 2].mean()) < 40
    assert logo.mean() < 200
    # 裤子本身没被碰
    assert arr[400:600, 300:480].mean() < 40


def test_crop_around_keeps_box_and_9_16():
    im = Image.new("RGB", (770, 770))
    crop = A.crop_around(im, [0.26, 0.1, 0.74, 0.97])
    assert abs(crop.width / crop.height - 9 / 16) < 0.01
    # 竖屏裁切至少包住商品框的高度（0.87 × 770）
    assert crop.height >= int(0.87 * 770) and crop.width >= int(0.48 * 770)


def test_parse_analysis_normalizes_and_filters():
    raw = json.dumps({
        "kind": "worn", "product": "裤子", "product_box": [260, 100, 740, 980],
        "overlays": [[0, 0, 250, 150], [1, 2, 1, 2]],
        "parts": {"pocket": [0.55, 0.55, 0.66, 0.66], "elbow": [0.1, 0.1, 0.2, 0.2]},
    })
    a = A.parse_analysis(raw)
    assert a.kind == "worn" and a.product_box == [0.26, 0.1, 0.74, 0.98]
    assert a.overlays == [[0.0, 0.0, 0.25, 0.15]]  # 退化的框被丢掉
    assert list(a.parts) == ["pocket"]  # 不认识的部位被丢掉


def test_pick_playbook():
    assert pick_playbook("男装", "冲锋裤男加绒").key == "apparel"
    assert pick_playbook("厨房电器", "便携榨汁杯").key == "hard_goods"
    assert pick_playbook("厨房电器", "榨汁杯", hint="apparel").key == "apparel"


def test_apparel_script_structure_and_part_validation():
    product = ProductInput(title="冲锋裤", details="加绒", image_paths=["a.jpg"])
    profile = ProductProfile(
        name="冲锋裤", category="裤子", appearance="black pants", selling_points=["加绒"],
        playbook="apparel", analyses=[{"parts": {"pocket": [0.5, 0.5, 0.6, 0.6]}}],
    )
    data = {"hook_title": "冬天腿不冷", "shots": [
        {"role": "hook", "type": "fit", "narration": "冬天爬山腿冷？"},
        {"type": "part", "part": "collar", "narration": "领口很精致"},     # 看不到的部位
        {"type": "hero", "narration": "硬货镜头类型在服装剧本里不允许"},
        {"type": "lifestyle", "narration": "通勤也能穿"},
        {"type": "fit", "narration": "直筒不挑腿型"},
    ]}
    script = normalize_script(data, product, profile)
    types = [s.type for s in script.shots]
    assert types[0] == "motion" and types[-1] == "cta"
    assert script.shots[1].type == "part" and script.shots[1].part == "pocket"
    assert "hero" not in types
    assert script.shots[3].scene_prompt  # lifestyle 自动补了场景


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg")
@pytest.mark.asyncio
async def test_fake_end_to_end_single_worn_image(tmp_path, monkeypatch):
    from pipeline.ecommerce_video import fakes
    from pipeline.ecommerce_video.runner import run_ecom_video

    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    img = _pants_image(tmp_path / "pants.png")
    fakes.install()
    try:
        report = await run_ecom_video(
            ProductInput(
                title="冲锋裤男秋冬加绒直筒休闲裤", details="加绒加厚，软壳面料，直筒版型，侧边拉链口袋",
                image_paths=[str(img)], price="¥89", price_note="到手价",
                manual_overlays=[{"image": 0, "box": [0, 0, 0.25, 0.15]}, {"image": 0, "box": [0.72, 0.44, 0.94, 0.85]}],
            ),
            job_id="t-ecom", budget=8,
        )
    finally:
        fakes.uninstall()
    assert Path(report["video"]).is_file() and Path(report["cover"]).is_file()
    assert report["playbook"] == "apparel"
    assert any("抹掉" in w for w in report["asset_warnings"])
    types = [s["type"] for s in report["shots"]]
    assert types[0] == "motion" and types[-1] == "cta" and "lifestyle" in types and "part" in types
    assert report["cost"]["total"] <= 8
    work = Path(report["work_dir"])
    assert (work / "clean" / "img0.jpg").is_file() and (work / "refs" / "img0.jpg").is_file()


def test_original_product_pipeline_untouched():
    """新管线是复制出来的独立包：原 product_video 仍是硬货结构，镜头类型没有被改动。"""
    from pipeline.product_video import models as old

    assert old.SHOT_TYPES == ("hero", "scene", "detail", "cta")


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg")
@pytest.mark.asyncio
async def test_lifestyle_uses_refs_only_video_on_kling4_flash(tmp_path, monkeypatch):
    from pipeline.ecommerce_video import fakes, visual
    from pipeline.ecommerce_video.runner import run_ecom_video

    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    img = _pants_image(tmp_path / "pants.png")
    fakes.install()
    calls: list[dict] = []
    orig = visual.kling40_flash_refs_to_video

    async def spy(prompt, output_path, **kw):
        calls.append({"prompt": prompt, **kw})
        return await orig(prompt, output_path, **kw)

    monkeypatch.setattr(visual, "kling40_flash_refs_to_video", spy)
    try:
        report = await run_ecom_video(
            ProductInput(title="冲锋裤男加绒直筒裤", details="加绒加厚，直筒版型，侧边拉链口袋", image_paths=[str(img)]),
            job_id="t-refs", budget=12, provider="kling4_flash",
        )
    finally:
        fakes.uninstall()
    lifestyle = [s for s in report["shots"] if s["type"] == "lifestyle"]
    assert lifestyle and all(not s["fallback"] for s in lifestyle)
    assert len(calls) == len(lifestyle)
    assert all(c["ref_image_paths"] and "@ref_1" in c["prompt"] for c in calls)


def _script_with(narrations: list[tuple[str, str]]):
    from pipeline.ecommerce_video.models import ProductScript, Shot

    shots = [Shot(index=i, role="selling_point", type=t, narration=n, audio_path=f"a{i}.mp3", audio_duration_ms=2000,
                  word_timestamps=[{"word": "x", "start_ms": 0, "end_ms": 100}]) for i, (t, n) in enumerate(narrations)]
    return ProductScript(hook_title="t", shots=shots)


def test_apply_review_rewrites_unsupported_and_clears_voice():
    from pipeline.ecommerce_video.claims import apply_review

    script = _script_with([
        ("part", "软壳面料，耐磨抗造，拉链口袋放心装。"),
        ("lifestyle", "周末露营坐一天也不闷。"),
        ("cta", "到手只要89，左下角赶紧拍！"),
    ])
    removed = apply_review(script, {"shots": [
        {"index": 0, "unsupported": ["耐磨抗造"], "narration": "软壳面料，侧边拉链口袋放心装。", "onscreen_text": "拉链口袋"},
        {"index": 1, "unsupported": ["坐一天也不闷"], "narration": "周末出门露营也能穿。", "scene_prompt": "a man at a campsite, full body"},
        {"index": 2, "unsupported": [], "narration": "到手只要89，左下角赶紧拍！"},
    ]})
    s0, s1, s2 = script.shots
    assert "耐磨" not in s0.narration and s0.audio_path == "" and s0.word_timestamps == []
    assert s1.narration == "周末出门露营也能穿。" and s1.scene_prompt == "a man at a campsite, full body"
    assert "左下角" not in s2.narration and "下方" in s2.narration and s2.audio_path == ""
    assert any("耐磨抗造" in r for r in removed) and any("方位词" in r for r in removed)


def test_apply_review_keeps_clean_shots_and_paid_scenes():
    from pipeline.ecommerce_video.claims import apply_review

    script = _script_with([("lifestyle", "通勤也能穿。"), ("cta", "点下方小黄车带走。")])
    script.shots[0].clip_path = "already_paid.mp4"
    script.shots[0].scene_prompt = "old scene"
    removed = apply_review(script, {"shots": [{"index": 0, "unsupported": [], "narration": "通勤也能穿。", "scene_prompt": "new scene"}]})
    assert removed == []
    assert script.shots[0].audio_path == "a0.mp3"  # 没改口播就不重配音
    assert script.shots[0].scene_prompt == "old scene"  # 已付费生成的镜头不改描述


@pytest.mark.asyncio
async def test_review_claims_survives_llm_failure(monkeypatch):
    from pipeline.ecommerce_video import claims

    async def boom(*a, **k):
        raise RuntimeError("network")

    monkeypatch.setattr(claims, "call_deepseek", boom)
    script = _script_with([("cta", "左下角赶紧拍")])
    removed = await claims.review_claims(script, ProductInput(title="t", details="d", image_paths=[]))
    assert script.shots[0].narration == "下方赶紧拍" and removed


@pytest.mark.asyncio
async def test_review_claims_retries_when_rewrite_too_short(monkeypatch):
    from pipeline.ecommerce_video import claims

    prompts: list[str] = []
    replies = [
        {"shots": [{"index": 0, "unsupported": ["宽松遮肉", "胖瘦都能调"], "narration": "直筒版型，抽绳腰头。"}]},
        {"shots": [{"index": 0, "unsupported": ["宽松遮肉", "胖瘦都能调"], "narration": "直筒版型抽绳腰头，加绒加厚户外通勤都好穿。"}]},
    ]

    async def fake(system, user, temperature=0.2):
        prompts.append(user)
        if len(prompts) <= len(replies):
            return json.dumps(replies[len(prompts) - 1], ensure_ascii=False)
        return json.dumps({"shots": [{"index": 0, "unsupported": []}]})  # 第 2 轮复核：没有新问题

    monkeypatch.setattr(claims, "call_deepseek", fake)
    script = _script_with([("fit", "直筒版型，宽松遮肉，抽绳腰头，胖瘦都能调。")])
    await claims.review_claims(script, ProductInput(title="t", details="加绒加厚，直筒版型，抽绳腰头，户外通勤", image_paths=[]))
    # 第 1 轮：偏短 → 带反馈重写；第 2 轮：复核无新问题
    assert len(prompts) == 3 and "上一次的问题" in prompts[1] and "上一次的问题" not in prompts[2]
    assert script.shots[0].narration == "直筒版型抽绳腰头，加绒加厚户外通勤都好穿。"
    assert len(script.shots[0].narration) >= len("直筒版型，宽松遮肉，抽绳腰头，胖瘦都能调。") * claims.MIN_LENGTH_RATIO


@pytest.mark.asyncio
async def test_review_claims_second_round_catches_claims_added_while_filling(monkeypatch):
    from pipeline.ecommerce_video import claims

    replies = [
        # 第 1 轮：删掉「遮肉」，但补足时带进了「不紧绷」
        {"shots": [{"index": 0, "unsupported": ["宽松遮肉"], "narration": "直筒版型，利落不紧绷，抽绳腰头可调节。"}]},
        # 第 2 轮复核：发现「不紧绷」也无依据，换成有依据的卖点
        {"shots": [{"index": 0, "unsupported": ["不紧绷"], "narration": "直筒版型，加绒加厚，抽绳腰头可调节。"}]},
    ]
    calls: list[str] = []

    async def fake(system, user, temperature=0.2):
        calls.append(user)
        return json.dumps(replies[min(len(calls), len(replies)) - 1], ensure_ascii=False)

    monkeypatch.setattr(claims, "call_deepseek", fake)
    script = _script_with([("fit", "直筒版型，宽松遮肉，抽绳腰头可调节。")])
    removed = await claims.review_claims(script, ProductInput(title="t", details="加绒加厚，直筒版型，抽绳腰头", image_paths=[]))
    assert len(calls) == 2
    assert script.shots[0].narration == "直筒版型，加绒加厚，抽绳腰头可调节。"
    assert any(r.startswith("复核") and "不紧绷" in r for r in removed)


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg")
@pytest.mark.asyncio
async def test_pending_video_task_stops_job_and_rerun_resumes(tmp_path, monkeypatch):
    """视频任务已提交但没下载完（如 Fliq 查询/下载失败）：不降级成本地运镜冒充成片，作业明确中止；
    同一个 job 重跑时接着做，已完成的步骤不重做。"""
    from layers.L3_visual.providers.base import ProviderPendingError
    from pipeline.ecommerce_video import fakes, visual
    from pipeline.ecommerce_video.runner import run_ecom_video

    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    img = _pants_image(tmp_path / "pants.png")
    product = ProductInput(title="冲锋裤男加绒直筒裤", details="加绒加厚，直筒版型，侧边拉链口袋", image_paths=[str(img)])
    fakes.install()
    try:
        fake_i2v = visual.image_to_video

        async def pending(**kw):
            raise ProviderPendingError("任务 cgt-x 未完成，重跑会接着查")

        monkeypatch.setattr(visual, "image_to_video", pending)
        with pytest.raises(ProviderPendingError):
            await run_ecom_video(product, job_id="t-pending", budget=12, provider="fliq")
        manifest = json.loads((tmp_path / "ecommerce" / "t-pending" / "manifest.json").read_text(encoding="utf-8"))
        assert "result" not in manifest and "voiceover" in manifest["steps"]
        assert not (tmp_path / "ecommerce" / "t-pending" / "final.mp4").exists()

        monkeypatch.setattr(visual, "image_to_video", fake_i2v)
        report = await run_ecom_video(product, job_id="t-pending", budget=12, provider="fliq")
    finally:
        fakes.uninstall()
    assert Path(report["video"]).is_file()
