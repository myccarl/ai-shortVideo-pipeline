"""Per-video casting: a fresh character per video, or none when the topic needs no person."""
from __future__ import annotations

from pathlib import Path

import pytest

from services.generation import casting


def test_parse_cast_variants():
    assert casting.parse_cast('{"needs_person": false}') == casting.CastDecision(needs_person=False)
    d = casting.parse_cast('{"needs_person": true, "display_name": "周屿", "gender": "male", '
                           '"description": "退役咖啡师", "visual_tags": "a 40-year-old East Asian man, short grey hair"}')
    assert d.needs_person and d.display_name == "周屿" and "grey hair" in d.visual_tags
    assert casting.parse_cast('{"needs_person": true}') is None  # a person with no look is unusable
    assert casting.parse_cast("not json") is None


@pytest.mark.asyncio
async def test_cast_for_video_builds_a_new_character_with_a_portrait(monkeypatch, tmp_path):
    import layers.L3_visual.text_to_image as t2i
    from config.settings import get_settings

    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)

    async def design(theme, script):
        return casting.CastDecision(True, "周屿", "male", "退役咖啡师", "a 40-year-old man, grey hair")

    async def fake_image(prompt, output_path, **kw):
        assert "grey hair" in prompt
        Path(output_path).write_bytes(b"png")

    monkeypatch.setattr(casting, "design_cast", design)
    monkeypatch.setattr(t2i, "generate_image", fake_image)
    decided, char = await casting.cast_for_video("手冲咖啡", "稿子")
    assert decided and char.display_name == "周屿" and not char.builtin
    assert char.best_ref_path() is not None and char.best_ref_path().is_file()


@pytest.mark.asyncio
async def test_two_videos_get_two_different_characters(monkeypatch, tmp_path):
    import layers.L3_visual.text_to_image as t2i
    from config.settings import get_settings

    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)

    async def design(theme, script):
        return casting.CastDecision(True, "A", "female", "", "a woman")

    async def fake_image(prompt, output_path, **kw):
        Path(output_path).write_bytes(b"png")

    monkeypatch.setattr(casting, "design_cast", design)
    monkeypatch.setattr(t2i, "generate_image", fake_image)
    _, a = await casting.cast_for_video("t", "s")
    assert a.voice.tts_id == "narrator_female_calm"
    _, b = await casting.cast_for_video("t", "s")
    assert a.key != b.key and a.best_ref_path() != b.best_ref_path()


@pytest.mark.asyncio
async def test_no_person_and_llm_failure_both_mean_no_character(monkeypatch):
    async def none_needed(theme, script):
        return casting.CastDecision(needs_person=False)

    monkeypatch.setattr(casting, "design_cast", none_needed)
    assert await casting.cast_for_video("t", "s") == (True, None)

    async def broken(theme, script):
        raise RuntimeError("llm down")

    monkeypatch.setattr(casting, "design_cast", broken)
    assert await casting.cast_for_video("t", "s") == (False, None)


@pytest.mark.asyncio
async def test_portrait_failure_still_keeps_the_text_description(monkeypatch, tmp_path):
    import layers.L3_visual.text_to_image as t2i
    from config.settings import get_settings

    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)

    async def design(theme, script):
        return casting.CastDecision(True, "A", "female", "", "a woman")

    async def broken_image(prompt, output_path, **kw):
        raise RuntimeError("1102 balance")

    monkeypatch.setattr(casting, "design_cast", design)
    monkeypatch.setattr(t2i, "generate_image", broken_image)
    decided, char = await casting.cast_for_video("t", "s")
    assert decided and char.visual_tags == "a woman" and char.best_ref_path() is None


@pytest.mark.parametrize(("gender", "style_voice", "voice"), [
    ("female", "narrator_male", "narrator_female_calm"),
    ("male", "narrator_female_calm", "narrator_male"),
    ("male", "su_wan", "narrator_male"),
    ("female", "su_wan", "su_wan"),
    ("female", "narrator_female_calm", "narrator_female_calm"),
    ("", "narrator_male_sharp", "narrator_male_sharp"),
])
def test_voice_matches_the_cast_gender(gender, style_voice, voice):
    assert casting.voice_for(gender, style_voice) == voice
