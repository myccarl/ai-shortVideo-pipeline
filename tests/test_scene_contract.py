from decimal import Decimal

import pytest
from pydantic import ValidationError

from layers.L3_visual.scene_contract import (
    ExampleRates, SceneInput, Shot, SubjectVersion, TailSource, example_quote,
)
from scripts.scene_demo import example


@pytest.fixture
def scene():
    return example()[0]


@pytest.mark.parametrize("times,total,valid", [
    ((4,), 4, False), ((1, 1), 2, False), ((1, 2), 3, True), ((1, 14), 15, True),
    ((1, 15), 16, False), ((1,) * 6, 6, True), ((2,) * 7, 14, False),
    ((0, 4), 4, False), ((4, 4), 7, False), ((1.5, 2.5), 4, False),
    ((True, 2), 3, False), ((2, 2), 4.0, False), ((1, "2"), 3, False),
])
def test_duration_and_count(scene, times, total, valid):
    data = scene.model_dump()
    data.update(duration=total, shots=tuple(
        dict(shot_id=str(i), visual="原文", seconds=t) for i, t in enumerate(times)
    ))
    if valid:
        assert SceneInput(**data).duration == total
    else:
        with pytest.raises(ValidationError):
            SceneInput(**data)


def test_snapshot_roundtrip_and_no_mutable_children(scene):
    assert SceneInput.model_validate_json(scene.model_dump_json()) == scene
    with pytest.raises(ValidationError):
        scene.shots[0].visual = "new"
    with pytest.raises(TypeError):
        scene.shots[0] = scene.shots[1]
    with pytest.raises(ValidationError):
        scene.settings.resolution = "4k"


@pytest.mark.parametrize("change", [
    {"first_frame": None}, {"first_frame": {"candidate_id": "a", "sha256": "123"}},
    {"project_id": " "}, {"reference_images": ("image",)}, {"last_frame": "f"},
    {"subjects": ({"kind": "character", "subject_id": "c", "version": "v2", "authorized": False},)},
    {"subjects": ({"kind": "character", "subject_id": "c", "version": "v2"},)},
])
def test_required_inputs(scene, change):
    with pytest.raises(ValidationError):
        SceneInput(**{**scene.model_dump(), **change})


@pytest.mark.parametrize("change", [
    {"audio": "native"}, {"aspect_ratio": "21:9"}, {"resolution": "4k"},
    {"seed": 123}, {"region": "unknown"}, {"model": "kling-4.0-flash"}, {"camera": "orbit"},
])
def test_backend_combinations_not_coerced(scene, change):
    with pytest.raises(ValidationError):
        SceneInput(**{**scene.model_dump(), "settings": {**scene.settings.model_dump(), **change}})


@pytest.mark.parametrize("change", [
    {"visual": "x" * 513}, {"visual": ""}, {"first_frame": "other"}, {"camera": "pan"},
    {"reference_images": ("extra",)},
])
def test_per_shot_overrides_not_discarded(scene, change):
    with pytest.raises(ValidationError):
        Shot(**{**scene.shots[1].model_dump(), **change})


def test_repeated_ids_and_self_dependency(scene):
    tail = TailSource(shot_id="body", video_version="v1")
    for change in ({"shots": (scene.shots[0],) * 2}, {"subjects": scene.subjects * 2},
                   {"first_frame": scene.first_frame.model_copy(update={"from_tail": tail})}):
        with pytest.raises(ValidationError):
            SceneInput.model_validate(scene.model_copy(update=change))


def test_visual_and_voiceover_can_revert_independently(scene):
    first, second = scene.shots

    def edit(**change):
        return scene.model_copy(update={"shots": (first.model_copy(update=change), second)})

    voice = edit(narration="换旁白；\n保留画面")
    assert voice.narration_hash != scene.narration_hash
    assert voice.render_hash == scene.render_hash
    changed = edit(visual=first.visual + " ")
    assert changed.render_hash != scene.render_hash
    assert changed.narration_hash == scene.narration_hash
    assert changed.model_copy(update={"shots": scene.shots}).render_hash == scene.render_hash


def test_render_dependencies(scene):
    frame = scene.first_frame
    tail = TailSource(shot_id="previous", video_version="a")
    actor = SubjectVersion(kind="character", subject_id="c", version="v1", authorized=True)
    for change in (
        {"workspace_id": "other"}, {"project_id": "new"}, {"scene_id": "S2"},
        {"shots": scene.shots[::-1]}, {"subjects": (scene.subjects[0].model_copy(update={"version": "v2"}),)},
        {"subjects": (*scene.subjects, actor)},
        {"first_frame": frame.model_copy(update={"candidate_id": "other"})},
        {"first_frame": frame.model_copy(update={"sha256": "a" * 64})},
        {"first_frame": frame.model_copy(update={"from_tail": tail})},
        {"settings": scene.settings.model_copy(update={"config_version": "two"})},
        {"settings": scene.settings.model_copy(update={"region": "beijing"})},
    ):
        assert SceneInput.model_validate(scene.model_copy(update=change)).render_hash != scene.render_hash


def test_price_version_and_mode_do_not_buy_or_invalidate_video(scene):
    rates = ExampleRates(version="v1", single_usd_per_sec=Decimal("0.084"), cny_per_usd=Decimal("7.2"))
    q = example_quote(scene, rates)
    assert q["per_shot"]["example_cny"] == ["2.42", "2.42"]
    assert q["whole_scene"]["if_same_rate_cny"] == "4.84"
    assert q["whole_scene"]["payable_cny"] is None and not q["purchasable"]
    assert q["whole_scene"]["quote_hash"] != q["per_shot"]["quote_hash"]
    for change in ({"version": "v2"}, {"cny_per_usd": Decimal("7.3")}):
        other = example_quote(scene, rates.model_copy(update=change))
        assert q["render_hash"] == other["render_hash"] == scene.render_hash
        assert q["whole_scene"]["quote_hash"] != other["whole_scene"]["quote_hash"]
    short = scene.model_copy(update={"shots": tuple(s.model_copy(update={"seconds": d})
                                                    for s, d in zip(scene.shots, (1, 7)))})
    assert example_quote(short, rates)["per_shot"]["example_cny"] is None
