"""Per-shot camera settings (shot size / angle / move) picked on the canvas."""

import pytest

import services.generation.shot_params as sp


def test_validate_drops_empty_and_refuses_unknown():
    assert sp.validate({"size": "close", "angle": "", "move": "push_in"}) == {"size": "close", "move": "push_in"}
    assert sp.validate({}) == {}
    with pytest.raises(ValueError):
        sp.validate({"size": "huge"})
    with pytest.raises(ValueError):
        sp.validate({"lens": "35mm"})


def test_prompts_get_words_without_touching_the_stored_prompt():
    clip = {"image_prompt": "咖啡杯", "kling_prompt": "热气升起", "shot_params": {"size": "detail", "angle": "top", "move": "orbit"}}
    img = sp.image_prompt(clip)
    vid = sp.video_prompt(clip)
    assert img.startswith("咖啡杯, ") and "macro" in img and "flat lay" in img and "orbit" not in img
    assert vid.startswith("热气升起, ") and "orbit" in vid
    assert clip["image_prompt"] == "咖啡杯"
    assert sp.image_prompt({"image_prompt": "x"}) == "x"
    assert sp.labels(clip["shot_params"]) == ["特写", "顶拍平铺", "环绕"]


def test_camera_move_overrides_the_planner_only_when_set():
    planned = {"type": "push_in", "config": {"horizontal": 0, "vertical": 0, "zoom": 3}}
    assert sp.camera_control({"camera_control": planned}) == planned
    assert sp.camera_control({"camera_control": planned, "shot_params": {"move": "pan_left"}})["type"] == "pan_left"
    # no matching camera_control: the prompt words carry the move
    assert sp.camera_control({"camera_control": planned, "shot_params": {"move": "follow"}}) is None


def test_every_option_is_offered_to_the_ui():
    opts = sp.options()
    assert set(opts) == {"size", "angle", "move"}
    for key, items in opts.items():
        for item in items:
            assert sp.validate({key: item["value"]}) == {key: item["value"]}
