"""带货视频流水线测试。付费接口全部 mock；FFmpeg/PIL 真实执行，验证能产出成片。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageDraw

from config.settings import get_settings
from layers.L4_audio import voiceover
from layers.L4_audio.voiceover import TTSResult, WordTimestamp
from pipeline.ecommerce_video import frames as ecom_frames
from pipeline.product_video import compliance, frames, runner, script as script_mod, visual
from pipeline.product_video.cost import CostLedger
from pipeline.product_video.models import ProductInput, ProductProfile

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _ffmpeg_has_ass() -> bool:
    if not HAS_FFMPEG:
        return False
    from layers.L5_postprod.captions import _ffmpeg_has_filter

    return bool(_ffmpeg_has_filter("ass"))


# 原带货管线烧字幕只走 ffmpeg 的 ass 滤镜（需要 libass）；Homebrew 默认的 ffmpeg 不带。
# 电商新管线有 Pillow 兜底，原管线按约定保持不动，所以这里在缺 libass 时跳过。
HAS_ASS = _ffmpeg_has_ass()


# ── 合规 ──────────────────────────────────────────────────────────
def test_sanitize_replaces_extreme_words():
    text, hits = compliance.sanitize("全网最低价，销量第一，100%根治失眠")
    assert "最低" not in text and "第一" not in text and "100%" not in text and "根治" not in text
    assert {"全网最低价", "销量第一", "100%", "根治"} <= set(hits)


def test_sanitize_keeps_harmless_zui():
    text, hits = compliance.sanitize("最近天气热，最后一杯")
    assert text == "最近天气热，最后一杯"
    assert hits == []


def test_sanitize_bare_zui():
    text, hits = compliance.sanitize("这是最受欢迎的颜色")
    assert "最" not in text
    assert "最" in hits


# ── 脚本规整 ──────────────────────────────────────────────────────
def _product(n_images=2, **kw):
    return ProductInput(title="便携榨汁杯", details="6 叶刀头，无线充电，300ml", image_paths=[f"img{i}.jpg" for i in range(n_images)], **kw)


def _profile(**kw):
    base = dict(name="榨汁杯", category="小家电", appearance="white cup", selling_points=["6叶刀头", "无线充电"],
                use_scenes=["清晨厨房台面"], image_notes=["白底图", "场景图"], best_hero_image=0)
    base.update(kw)
    return ProductProfile(**base)


def test_normalize_script_enforces_structure():
    data = {
        "hook_title": "全网最低的榨汁杯真的好用吗",
        "shots": [
            {"role": "pain", "type": "cta", "narration": "早上没时间做果汁？", "image_index": 9},
            {"role": "selling_point", "type": "scene", "narration": "六叶刀头，十秒出汁", "scene_prompt": ""},
            {"role": "weird", "type": "unknown", "narration": "无线充电，随身带", "camera": "spin"},
            {"role": "selling_point", "type": "detail", "narration": "", "onscreen_text": "空口播应被丢弃"},
            {"role": "selling_point", "type": "hero", "narration": "现在下单最划算"},
        ],
    }
    s = script_mod.normalize_script(data, _product(), _profile())
    assert len(s.shots) == 4                              # 空口播镜头被丢弃
    assert [x.index for x in s.shots] == [0, 1, 2, 3]
    assert s.shots[0].role == "hook"
    assert s.shots[0].type == "hero"                      # 非末尾 cta 被改为 hero
    assert s.shots[0].image_index == 0                    # 越界图片序号回落到主图
    assert s.shots[1].scene_prompt == "清晨厨房台面"       # scene 缺描述时用商品场景兜底
    assert s.shots[2].role == "selling_point" and s.shots[2].type == "hero" and s.shots[2].camera == "push_in"
    assert s.shots[-1].type == "cta" and s.shots[-1].role == "cta"
    assert "最" not in s.shots[-1].narration and "最" not in s.hook_title
    assert s.compliance_flags


def test_normalize_script_rejects_too_few_shots():
    with pytest.raises(RuntimeError):
        script_mod.normalize_script({"shots": [{"narration": "a"}]}, _product(), _profile())


# ── 成本 ──────────────────────────────────────────────────────────
def test_ledger_budget_with_reserve():
    led = CostLedger(budget=5.0)
    led.add("video", 2.4)
    assert led.can_afford(1.2)
    assert not led.can_afford(1.2, reserve=1.5)
    assert led.summary()["by_kind"] == {"video": 2.4}


# ── TTS 参数（修复 speed/emotion 未下发） ─────────────────────────
def test_tts_audio_params_send_speed_only_when_changed():
    assert "speech_rate" not in voiceover.build_audio_params()
    assert voiceover.build_audio_params(speed=1.15)["speech_rate"] == 15
    assert voiceover.build_audio_params(speed=3.0)["speech_rate"] == 100
    assert voiceover.build_audio_params(volume=1.2)["loudness_rate"] == 20


def test_tts_additions_carry_style():
    assert voiceover.build_additions("") == ""
    assert json.loads(voiceover.build_additions("热情带货语气")) == {"context_texts": ["热情带货语气"]}


# ── 本地图像 ──────────────────────────────────────────────────────
def _white_product(path: Path) -> str:
    im = Image.new("RGB", (600, 600), "white")
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((200, 120, 400, 520), 30, fill=(30, 120, 200))
    im.save(path)
    return str(path)


def test_cutout_white_background(tmp_path):
    src = _white_product(tmp_path / "p.jpg")
    out = frames.cutout(src, tmp_path / "c.png")
    assert out
    im = Image.open(out)
    assert im.mode == "RGBA"
    assert im.size[0] < 600 and im.size[1] < 600          # 已裁到主体
    assert im.getpixel((im.width // 2, im.height // 2))[3] == 255


def test_cutout_skips_non_white_background(tmp_path, monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "rembg", None)  # 模拟未安装 rembg
    p = tmp_path / "busy.jpg"
    Image.new("RGB", (300, 300), (90, 140, 60)).save(p)
    assert frames.cutout(p, tmp_path / "c.png") is None


def test_hero_frame_is_vertical(tmp_path):
    out = frames.make_hero_frame(_white_product(tmp_path / "p.jpg"), tmp_path / "h.jpg")
    assert Image.open(out).size == (frames.W, frames.H)


def _blue_box(path) -> tuple[int, int, int, int]:
    """成片画面里蓝色商品的外框。"""
    r, _, b = Image.open(path).convert("RGB").split()
    return ImageChops.subtract(b, r).point(lambda v: 255 if v > 80 else 0).getbbox()


@pytest.mark.parametrize("mod", [frames, ecom_frames])
def test_hero_frame_fills_screen_without_card_or_ghost(tmp_path, mod):
    out = mod.make_hero_frame(_white_product(tmp_path / "p.jpg"), tmp_path / "h.jpg")
    im = Image.open(out).convert("RGB")
    # 四边都是照片自己的白底，没有压暗的虚化底，也没有第二个商品的重影
    for xy in ((5, 5), (1074, 5), (5, 1914), (1074, 1914), (540, 1800), (540, 60)):
        assert min(im.getpixel(xy)) > 245
    x1, y1, x2, y2 = _blue_box(out)
    assert abs((x1 + x2) / 2 - 540) < 12                  # 居中
    assert (y2 - y1) / (x2 - x1) == pytest.approx(2, abs=0.05)   # 比例不变、没被裁
    assert y2 - y1 > 850                                  # 足够大


@pytest.mark.parametrize("mod", [frames, ecom_frames])
def test_hero_frame_keeps_whole_photo_when_background_is_busy(tmp_path, mod):
    im = Image.effect_noise((900, 900), 90).convert("RGB")
    d = ImageDraw.Draw(im)
    d.rectangle((0, 400, 40, 500), fill=(0, 0, 255))      # 贴着照片左右两边的内容也不能丢
    d.rectangle((860, 400, 899, 500), fill=(0, 0, 255))
    im.save(tmp_path / "busy.jpg")
    x1, _, x2, _ = _blue_box(mod.make_hero_frame(tmp_path / "busy.jpg", tmp_path / "h.jpg"))
    assert x1 <= 3 and x2 >= 1077


@pytest.mark.parametrize("mod", [frames, ecom_frames])
def test_cta_frame_leaves_room_for_price(tmp_path, mod):
    tall = Image.new("RGB", (600, 900), (225, 220, 210))
    ImageDraw.Draw(tall).rectangle((150, 200, 450, 780), fill=(30, 60, 220))
    tall.save(tmp_path / "tall.jpg")
    edge = Image.effect_noise((600, 900), 90).convert("RGB")    # 分不清商品在哪时，整张照片都要让开
    ImageDraw.Draw(edge).rectangle((0, 100, 599, 880), fill=(0, 0, 255))
    edge.save(tmp_path / "edge.jpg")
    for src in (_white_product(tmp_path / "p.jpg"), tmp_path / "tall.jpg", tmp_path / "edge.jpg"):
        bottom = _blue_box(mod.make_cta_frame(src, tmp_path / "c.jpg"))[3]
        assert 960 + (bottom - 960) * 1.12 < 1240       # 推近到底也不超过原管线的价格标签
        assert bottom < 1130                            # 电商管线的价格标签


# ── 端到端（mock 付费接口） ───────────────────────────────────────
def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


@pytest.mark.skipif(not HAS_ASS, reason="需要带 libass 的 ffmpeg（ass 字幕滤镜）")
@pytest.mark.asyncio
async def test_end_to_end_with_mocks(tmp_path, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "output_dir", tmp_path / "out")
    monkeypatch.setattr(cfg, "product_max_clip_retries", 1)
    monkeypatch.setattr(cfg, "product_consistency_threshold", 7.0)

    img0 = _white_product(tmp_path / "white.jpg")
    img1 = tmp_path / "scene.jpg"
    Image.new("RGB", (500, 700), (120, 90, 60)).save(img1)

    profile_json = json.dumps({
        "name": "榨汁杯", "category": "小家电", "appearance": "white portable blender",
        "selling_points": ["6叶刀头", "无线充电", "全网第一"], "use_scenes": ["清晨厨房台面"],
        "best_hero_image": 0,
    }, ensure_ascii=False)
    script_json = json.dumps({
        "hook_title": "早餐果汁十秒搞定",
        "shots": [
            {"role": "hook", "type": "hero", "narration": "早上来不及做果汁？", "onscreen_text": "十秒出汁", "image_index": 0},
            {"role": "pain", "type": "scene", "narration": "这个杯子放包里就走", "onscreen_text": "随身带", "scene_prompt": "清晨厨房", "camera": "pan_left"},
            {"role": "selling_point", "type": "detail", "narration": "六叶刀头打得很细", "onscreen_text": "6叶刀头", "image_index": 1},
            {"role": "cta", "type": "cta", "narration": "到手价很划算，赶紧下单", "image_index": 0},
        ],
    }, ensure_ascii=False)

    async def fake_deepseek(system, user, temperature=0.7):
        return profile_json if "结构化档案" in system else script_json

    def fake_glm4v(path, prompt):
        return "白色便携榨汁杯，纯白背景"

    scores = iter(["{\"score\": 4, \"issues\": \"杯身变形\"}"] + ["{\"score\": 9}"] * 20)

    def fake_glm4v_multi(paths, prompt):
        return next(scores)

    async def fake_generate_image(prompt, output_path, **kw):
        assert "no products" in prompt.lower()            # 有抠图时只生成空场景
        Image.new("RGB", (720, 1280), (200, 180, 150)).save(output_path)

    i2v_calls = []

    async def fake_i2v(image_path, prompt, output_path, duration_sec=5, **kw):
        i2v_calls.append(Path(output_path).name)
        assert "no deformation" in prompt
        _ffmpeg("-loop", "1", "-i", image_path, "-t", "2", "-vf", "scale=720:1280,format=yuv420p", "-r", "30", output_path)

    async def fake_tts(text, output_path, voice="", voice_type="", speed=1.0, volume=1.0, pitch=1.0, emotion=""):
        assert speed == pytest.approx(1.15) and emotion
        dur = 0.25 * len(text)
        _ffmpeg("-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}", str(output_path))
        step = int(dur * 1000 / len(text))
        words = [WordTimestamp(word=c, start_ms=i * step, end_ms=(i + 1) * step) for i, c in enumerate(text)]
        return TTSResult(audio_path=Path(output_path), duration_ms=int(dur * 1000), voice_type="x", text=text, word_timestamps=words)

    from pipeline.product_video import audio, understand
    monkeypatch.setattr(understand, "call_deepseek", fake_deepseek)
    monkeypatch.setattr(script_mod, "call_deepseek", fake_deepseek)
    monkeypatch.setattr(understand, "call_glm4v", fake_glm4v)
    monkeypatch.setattr(visual, "call_glm4v_multi", fake_glm4v_multi)
    monkeypatch.setattr(visual, "generate_image", fake_generate_image)
    monkeypatch.setattr(visual, "image_to_video", fake_i2v)
    monkeypatch.setattr(audio, "synthesize_with_fallback", fake_tts)

    product = ProductInput(title="便携榨汁杯", details="6叶刀头，无线充电", image_paths=[img0, str(img1)],
                           price="¥59.9", price_note="到手价")
    report = await runner.run_product_video(product, job_id="t1", budget=15)

    final = Path(report["video"])
    assert final.is_file() and Path(report["cover"]).is_file()
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height",
                            "-of", "json", str(final)], capture_output=True, text=True, check=True)
    streams = json.loads(probe.stdout)["streams"]
    assert {"video", "audio"} <= {s["codec_type"] for s in streams}
    v = next(s for s in streams if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (1080, 1920)

    shots = report["shots"]
    assert shots[0]["attempts"] == 2                     # 第一次走样 → 重生成一次后通过
    assert shots[-1]["type"] == "cta" and shots[-1]["attempts"] == 0   # 下单卡不调用付费视频
    assert len(i2v_calls) == 4                           # hero(2次) + scene + detail
    assert "全网第一" in report["compliance_flags"]
    assert report["cost"]["by_kind"]["video"] == pytest.approx(4 * cfg.kling_cost_5s)
    assert report["cost"]["total"] <= 15

    # 断点续跑：再跑一次不应再调用任何付费视频接口
    i2v_calls.clear()
    report2 = await runner.run_product_video(product, job_id="t1", budget=15)
    assert i2v_calls == []
    assert Path(report2["video"]).is_file()


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg")
@pytest.mark.asyncio
async def test_budget_exhaustion_falls_back_to_ken_burns(tmp_path, monkeypatch):
    cfg = get_settings()
    src = _white_product(tmp_path / "p.jpg")
    product = ProductInput(title="t", details="d", image_paths=[src])
    ledger = CostLedger(budget=0.5)
    producer = visual.VisualProducer(product, _profile(image_notes=[""]), tmp_path, ledger)

    async def boom(**kw):
        raise AssertionError("预算不足时不应调用付费接口")

    monkeypatch.setattr(visual, "image_to_video", boom)
    from pipeline.product_video.models import Shot
    shot = Shot(index=0, role="hook", type="hero", narration="x")
    shot.frame_path = await producer.make_frame(shot)
    clip = await producer.make_clip(shot, 1.5)
    assert Path(clip).is_file()
    assert shot.fallback == "budget_ken_burns"
    assert ledger.total == 0


def test_subtitle_lines_never_cross_shots():
    from pipeline.product_video.assemble import build_subtitles

    def words(text, start):
        return [WordTimestamp(word=c, start_ms=start + i * 100, end_ms=start + (i + 1) * 100) for i, c in enumerate(text)]

    ass = build_subtitles([words("早上来不及做果汁", 0), words("六叶刀头", 2000), []])
    lines = [l for l in ass.splitlines() if l.startswith("Dialogue:")]
    assert ass.count("[Events]") == 1
    texts = [l.rsplit("}", 1)[-1] for l in lines]
    assert texts == ["早上来不及做果汁", "六叶刀头"]
    assert build_subtitles([[]]) == ""
