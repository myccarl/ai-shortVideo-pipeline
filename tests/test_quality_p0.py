"""P0 quality fixes: modern default models, camera moves kept as prompt words, no amateur-look prompts."""
from __future__ import annotations

import glob

import pytest
import yaml

from config.settings import Settings
from layers.L3_visual.prompt_safety import sanitize_visual_prompt
from layers.L3_visual.providers import kling3, registry
from layers.L3_visual.providers.base import VideoResult


def test_defaults_are_kling4_flash_video_and_image3(monkeypatch):
    monkeypatch.delenv("VISUAL_IMAGE_PROVIDER", raising=False)
    monkeypatch.delenv("VISUAL_VIDEO_PROVIDER", raising=False)
    s = Settings(_env_file=None)
    assert (s.visual_video_provider, s.visual_image_provider) == ("kling4_flash", "kling_image3")


@pytest.mark.parametrize(
    ("cam", "words"),
    [
        ({"type": "simple", "config": {"zoom": 3}}, "The camera pushes in slowly."),
        ({"type": "simple", "config": {"zoom": -6, "pan": 2}}, "The camera pulls back smoothly and pans right slowly."),
        ({"type": "forward_up"}, "The camera moves forward while tilting up."),
        (None, ""),
    ],
)
def test_describe_camera_move(cam, words):
    assert registry.describe_camera_move(cam) == words


@pytest.mark.asyncio
async def test_camera_move_goes_into_the_prompt_when_the_model_has_no_camera_parameter(monkeypatch, tmp_path):
    seen = {}

    async def fake_kling30(**kw):
        seen.update(kw)
        return VideoResult(url="u", local_path=kw["output_path"], duration_sec=4)

    monkeypatch.setattr(kling3, "kling30_image_to_video", fake_kling30)
    monkeypatch.setattr(registry, "fallback_chain", lambda provider=None: ["kling3"])
    await registry.generate_video(
        image_path="a.png", prompt="a barista pours water", output_path=str(tmp_path / "o.mp4"),
        duration_sec=4, provider="kling3", camera_control={"type": "simple", "config": {"zoom": 3}},
    )
    assert seen["prompt"] == "a barista pours water The camera pushes in slowly."
    assert seen["camera_control"] is None


@pytest.mark.asyncio
async def test_kling_image3_backend_sends_the_character_reference(monkeypatch, tmp_path):
    ref = tmp_path / "face.png"
    ref.write_bytes(b"png")
    calls = {}

    async def fake_generate(prompt, output_path, *, ref_image_path=None, aspect_ratio="9:16", resolution="1k"):
        calls.update(prompt=prompt, ref=ref_image_path, aspect=aspect_ratio)
        return output_path

    monkeypatch.setattr(kling3, "kling_image30_generate", fake_generate)
    out = await kling3.text_to_image("a cafe", str(tmp_path / "f.png"), positive_suffix="35mm lens",
                                     character_ref_path=str(ref), aspect_ratio="16:9")
    assert calls == {"prompt": "a cafe, 35mm lens", "ref": str(ref), "aspect": "16:9"}
    assert out.model.endswith("/ref") and out.cost_usd and out.cost_usd > 0


def test_style_templates_no_longer_ask_for_an_amateur_or_abstract_look():
    for path in glob.glob("config/style_templates/*.yaml"):
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
        assert "iPhone" not in data["positive_realism_suffix"], path
        assert "professional studio lighting" not in data["negative_prompt"], path
    assert "abstract geometric" not in sanitize_visual_prompt("a barista pouring coffee")


def test_image_calls_use_the_separate_image_key(monkeypatch):
    from config.settings import get_settings

    cfg = get_settings()
    monkeypatch.setattr(cfg, "kling_api_key", "video-key")
    monkeypatch.setattr(cfg, "kling_image_api_key", "image-key")
    assert kling3._headers()["Authorization"] == "Bearer video-key"
    assert kling3._headers(image=True)["Authorization"] == "Bearer image-key"
    monkeypatch.setattr(cfg, "kling_image_api_key", "")
    assert kling3._headers(image=True)["Authorization"] == "Bearer video-key"


@pytest.mark.asyncio
@pytest.mark.parametrize(("version", "path", "res"), [("4.0", "/image-generation/kling-4.0", "2k"),
                                                       ("3.0", "/image-generation/kling-3.0", "1k")])
async def test_image_version_picks_the_endpoint(monkeypatch, version, path, res):
    from config.settings import get_settings

    monkeypatch.setattr(get_settings(), "kling_image_version", version)
    sent = {}

    async def fake_submit(p, payload, output_path, **kw):
        sent.update(path=p, res=payload["settings"]["resolution"], kind=kw.get("output_type"))
        return "u", "t", 0.0

    monkeypatch.setattr(kling3, "_submit_and_wait", fake_submit)
    await kling3.kling_image30_generate("a cafe", "/tmp/x.png")
    assert sent == {"path": path, "res": res, "kind": "image"}
