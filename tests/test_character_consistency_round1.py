"""Round 1 tests for character consistency, first_frame_strategy=auto, Kling payload cleanup, and retry caps."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import layers.L3_visual.image_to_video as i2v_mod
import layers.L3_visual.providers.kling_v3 as kling_v3
from layers.L2_creative.style_engine import get_template
from layers.L3_visual.providers.base import ImageResult, VideoResult


@pytest.mark.asyncio
async def test_kling_v3_omits_unsupported_character_ref_field(monkeypatch, tmp_path: Path):
    img = tmp_path / "start.png"
    ref = tmp_path / "char_ref.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfakeimg")
    ref.write_bytes(b"\x89PNG\r\n\x1a\nfakeref")
    out = tmp_path / "out.mp4"

    posted_payloads: list[dict] = []

    class _Resp:
        def __init__(self, data=None, content=b"mp4bytes"):
            self._data = data or {}
            self.content = content

        def json(self):
            return self._data

        def raise_for_status(self):
            pass

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            posted_payloads.append(dict(json or {}))
            return _Resp({"code": 0, "data": {"task_id": "t123"}})

        async def get(self, url, headers=None):
            if "image2video/t123" in url:
                return _Resp({"data": {"task_status": "succeed", "task_result": {"videos": [{"url": "https://cdn/v.mp4"}]}}})
            return _Resp(content=b"fake-video-bytes")

    monkeypatch.setattr(kling_v3.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setattr(kling_v3, "kling_headers", lambda: {"Authorization": "Bearer test"})
    monkeypatch.setattr(kling_v3.asyncio, "sleep", lambda _s: _async_none())

    await kling_v3.image_to_video(
        image_path=str(img),
        prompt="slow push in",
        output_path=str(out),
        duration_sec=5,
        character_ref_path=str(ref),
    )

    assert len(posted_payloads) == 1
    assert "character_ref" not in posted_payloads[0]
    assert "image" in posted_payloads[0]


def test_first_frame_strategy_auto_fresh_then_scene_change_fresh_then_same_scene_chain(tmp_path: Path):
    tail1 = tmp_path / "tail_01.png"
    tail2 = tmp_path / "tail_02.png"
    tail1.write_bytes(b"png")
    tail2.write_bytes(b"png")

    clip1 = {"clip_no": 1, "scene_id": "cafe", "scene_summary": "咖啡馆窗边喝拿铁"}
    clip2 = {"clip_no": 2, "scene_id": "subway", "scene_summary": "早高峰地铁站疾驰列车"}
    clip3 = {"clip_no": 3, "scene_id": "subway", "scene_summary": "地铁车厢内看窗外灯光"}

    # 1st clip -> fresh (T2I with character ref)
    src1, ff1 = i2v_mod.decide_first_frame_source(
        "auto", clip_index=0, current_clip=clip1, prev_clip=None, prev_tail_frame=None
    )
    assert src1 == "fresh" and ff1 is None

    # 2nd clip: scene changed (cafe -> subway) -> fresh (T2I with character ref!)
    src2, ff2 = i2v_mod.decide_first_frame_source(
        "auto", clip_index=1, current_clip=clip2, prev_clip=clip1, prev_tail_frame=str(tail1)
    )
    assert src2 == "fresh" and ff2 is None

    # 3rd clip: same scene (subway -> subway) -> chain (reuse tail_02.png!)
    src3, ff3 = i2v_mod.decide_first_frame_source(
        "auto", clip_index=2, current_clip=clip3, prev_clip=clip2, prev_tail_frame=str(tail2)
    )
    assert src3 == "chain" and ff3 == str(tail2)

    # Strategy overrides: fresh always fresh; chain always chain
    assert i2v_mod.decide_first_frame_source(
        "fresh", clip_index=2, current_clip=clip3, prev_clip=clip2, prev_tail_frame=str(tail2)
    ) == ("fresh", None)
    assert i2v_mod.decide_first_frame_source(
        "chain", clip_index=1, current_clip=clip2, prev_clip=clip1, prev_tail_frame=str(tail1)
    ) == ("chain", str(tail1))


def test_first_frame_strategy_auto_falls_back_to_scene_summary_similarity(tmp_path: Path):
    tail = tmp_path / "tail.png"
    tail.write_bytes(b"png")

    c1 = {"scene_summary": "清晨暖光咖啡馆木桌拿铁咖啡"}
    c2_diff = {"scene_summary": "深夜暴雨高架桥霓虹车流"}
    c3_same = {"scene_summary": "深夜暴雨高架桥霓虹车流特写"}

    assert i2v_mod.decide_first_frame_source(
        "auto", clip_index=1, current_clip=c2_diff, prev_clip=c1, prev_tail_frame=str(tail)
    ) == ("fresh", None)
    assert i2v_mod.decide_first_frame_source(
        "auto", clip_index=2, current_clip=c3_same, prev_clip=c2_diff, prev_tail_frame=str(tail)
    ) == ("chain", str(tail))


@pytest.mark.asyncio
async def test_low_consistency_auto_retries_once_and_records_extra_attempt(monkeypatch, tmp_path: Path):
    t2i_calls: list[int] = []

    async def _fake_gen_image(prompt, output_path, **kwargs):
        idx = len(t2i_calls)
        t2i_calls.append(idx)
        Path(output_path).write_bytes(b"png")
        score = 0.14 if idx == 0 else 0.18
        return ImageResult(
            url="https://img",
            local_path=output_path,
            clip_score=score,
            clip_passed=False,
            clip_warning=f"CLIP {score:.2f} < 0.22",
        )

    async def _fake_i2v(image_path, prompt, output_path, **kwargs):
        Path(output_path).write_bytes(b"mp4")
        return VideoResult(url="https://vid", local_path=output_path, duration_sec=5.0)

    monkeypatch.setattr(i2v_mod, "generate_image", _fake_gen_image)
    monkeypatch.setattr(i2v_mod, "image_to_video", _fake_i2v)
    monkeypatch.setattr(i2v_mod, "inspect_text_artifacts", lambda _p: SimpleNamespace(has_artifacts=False, reason=""))
    monkeypatch.setattr(i2v_mod, "_inspect_video_text_artifacts", lambda _p: None)

    res = await i2v_mod.generate_clip(
        image_prompt="portrait in cafe",
        kling_prompt="gentle push in",
        output_path=str(tmp_path / "clip_01.mp4"),
        style=get_template("hot_news_commentary"),
        duration_sec=5,
        character_ref_path=None,
        first_frame_path=None,
    )
    assert len(t2i_calls) == 2  # 1 initial + 1 auto-retry cap
    assert res.extra_attempts == 1
    assert res.clip_passed is False
    assert res.clip_score == 0.18
    assert res.clip_warning
    assert res.first_frame_source == "fresh"


async def _async_none():
    return None
