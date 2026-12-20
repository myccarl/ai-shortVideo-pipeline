from copy import deepcopy

import pytest

from services.generation import graph, scene_graph as sg


def media(key):
    return {"asset_id": key, "sha256": key + "-bytes", "tail": key + "-tail"}


def sample():
    shots = {}
    for i, k in enumerate("abc"):
        refs = ["cup"] if i == 0 else []
        take = {"media": media(k), "subjects": {"cup": "blue"} if refs else {},
                "script": graph.script_version({"scene_summary": k}), "source": {}, "used_source": {}}
        shots[k] = {"index": i, "clip_no": i + 5, "seconds": 4, "refs": refs, "hint": "S1",
                    "location": "厨房", "character": "", "visual": k, "narration": k,
                    "selected": "1", "takes": {"1": take}, "frames": {"f": media("f")}, "source": {}}
    shots["a"]["takes"]["2"] = {**shots["a"]["takes"]["1"], "media": media("other")}
    doc = {"shots": shots, "subjects": {"cup": "blue"}, "voice": "v", "final": media("final"),
           "scenes": [dict(sg.scene([k], k), id=k.upper()) for k in shots]}
    chain(doc, "a", "b")
    doc["cut"] = sg.cut_inputs(doc)
    return doc


def chain(doc, a, b):
    shot = doc["shots"][b]
    shot["source"] = {"shot": a}
    shot["takes"]["1"].update(source=shot["source"], used_source=sg.binding(doc, b))


def change(doc, action, **kwargs):
    return sg.apply(doc, sg.Command(request_id="x", revision=1, action=action, **kwargs))


def check(doc, **kwargs):
    return sg.analyze(doc, kwargs.get("latest", doc["subjects"]), kwargs.get("missing", set()))


def merge(doc):
    return change(doc, "merge", scene_id="A", source_id="B", confirm=True)


def test_merge_split_keeps_original_identity_and_all_media():
    original = sample()
    joined = merge(original)
    assert len(original["scenes"]) == 3
    assert check(joined)["ready"]
    result = check(joined)["results"]["A"]
    assert result["mode"] == "per_shot" and result["assets"] == [media("a"), media("b")]
    assert result["tail"] == {"shot": "b", "asset_id": "b", "version": "1", "sha256": "b-tail"}
    split = change(joined, "split", scene_id="A", shot_id="b")
    assert split["shots"] == original["shots"]
    assert check(split)["estimate_cny"] == 0 and len(split["scenes"]) == 3
    renamed = change(joined, "rename", scene_id="A", name="杯身")
    assert check(renamed)["results"]["A"]["id"] == result["id"]


@pytest.mark.parametrize("action,kwargs", [
    ("merge", dict(scene_id="A", source_id="B")), ("merge", dict(scene_id="A", source_id="C", confirm=True)),
    ("split", dict(scene_id="A", shot_id="a")), ("split", dict(scene_id="A", shot_id="b")),
    ("rename", dict(scene_id="A", name=" ")), ("reorder", dict(order=["B", "A", "B"])),
    ("edit", dict(shot_id="foreign", visual="x")), ("edit", dict(shot_id="a", visual=" ")),
    ("link", dict(scene_id="A", source_id="A")), ("link", dict(scene_id="C", source_id="A")),
    ("frame", dict(shot_id="c", frame_id="alien")), ("select", dict(shot_id="b", version=2)),
    ("select", dict(shot_id="a", version=2, frame_id="f")), ("rename", dict(scene_id="foreign", name="a")),
    ("edit", dict(shot_id="a", visual="a")),
])
def test_reject_invalid_commands(action, kwargs):
    with pytest.raises(ValueError):
        change(sample(), action, **kwargs)


def test_suggestions_do_not_silently_apply():
    doc = sample()
    hint = sg.suggestion(doc["shots"], ["b", "c"])
    assert hint["suggested"] and len(doc["scenes"]) == 3
    doc["shots"]["c"].update(location="", character="actor", visual="")
    assert set(sg.suggestion(doc["shots"], ["b", "c"])["reasons"]) == {"地点缺失", "角色不同", "缺少画面描述"}
    with pytest.raises(ValueError, match="人工确认"):
        change(doc, "merge", scene_id="B", source_id="C")


def test_dag_order_survives_reverse_and_script_revert():
    doc = sample()
    chain(doc, "b", "c")
    reverse = change(doc, "reorder", order=["C", "B", "A"])
    assert check(reverse)["planned"] == {"final": ["captions", "final", "voice"]}
    edited = change(reverse, "edit", shot_id="a", visual="new")
    assert list(check(edited)["planned"]) == ["shot:a", "shot:b", "shot:c", "final"]
    assert check(edited)["direct"]["shot:a"] == ["script"]
    restored = change(change(edited, "edit", shot_id="a", visual="a"), "reorder", order=["A", "B", "C"])
    assert check(restored)["ready"] and restored["shots"]["a"]["clip_no"] == 5


def test_real_dependency_only_and_manual_first_frame():
    doc = sample()
    assert set(check(doc, latest={"cup": "new"})["planned"]) == {"shot:a", "shot:b", "final"}
    linked = change(doc, "link", scene_id="C", source_id="B")
    assert check(linked)["direct"] == {"shot:c": ["chain"]}
    independent = change(linked, "frame", shot_id="c", frame_id="f")
    assert ["shot:b", "shot:c"] not in check(independent)["edges"]
    assert check(independent, missing={"f"})["errors"][0]["code"] == "missing_frame"
    assert check(doc, latest={})["errors"][0]["code"] == "deleted_subject"
    assert not check(doc, missing={"c"})["ready"]
    assert check(doc, missing={"final"})["estimate_cny"] is None


def test_select_and_switch_back():
    original = sample()
    other = change(original, "select", shot_id="a", version=2)
    assert check(other)["direct"] == {"shot:b": ["chain"], "final": ["final"]}
    assert check(change(other, "select", shot_id="a", version=1))["estimate_cny"] == 0
    assert check(change(original, "edit", shot_id="b", narration="新旁白"))["planned"] == {
        "final": ["captions", "voice"]}


def test_dangling_and_cycles_fail_closed():
    doc = sample()
    for invalid in ({"shot": "a"}, {"shot": "b"}, {"shot": "foreign"}, {"shot": "b", "frame": "f"}):
        doc["shots"]["a"]["source"] = invalid
        with pytest.raises(ValueError):
            check(doc)
    for members in ([], ["a", "a"], ["a", "b"], ["foreign"]):
        broken = sample()
        broken["scenes"][0]["members"] = members
        with pytest.raises(ValueError):
            check(broken)


def test_whole_scene_is_one_unit_with_only_real_successors():
    doc = merge(sample())
    first = doc["scenes"][0]
    first["whole"] = sg.whole_version(
        doc, first, media("whole"), render_id="R", input_hash="frozen", source_revision=2,
        model="fake", parameters={"audio": "off"}, latest=doc["subjects"])
    doc["cut"] = sg.cut_inputs(doc)
    result = check(doc)["results"]["A"]
    assert check(doc)["ready"] and len(result["assets"]) == 1
    assert result["timeline"][1] == {"shot_id": "b", "start": 4, "end": 8}
    assert result["tail"]["sha256"] == "whole-tail" and not result["boundaries_verified"]
    edited = change(doc, "edit", shot_id="b", visual="变更")
    assert set(check(edited)["planned"]) == {"scene:A", "final"}
    assert check(change(edited, "edit", shot_id="b", visual="b"))["ready"]
    linked = deepcopy(doc)
    chain(linked, "b", "c")
    assert check(linked)["ready"]
    assert list(check(linked, latest={"cup": "new"})["planned"]) == ["scene:A", "shot:c", "final"]
    with pytest.raises(ValueError, match="内部"):
        change(doc, "select", shot_id="a", version=2)
    with pytest.raises(ValueError, match="出口"):
        chain(linked, "a", "c")
    assert doc["shots"]["a"]["selected"] == "1"


def test_incomplete_inputs_never_report_clean():
    doc = sample()
    doc["shots"]["a"]["takes"].clear()
    state = check(doc)
    assert {"missing_version", "missing_video"} <= {e["code"] for e in state["errors"]}
    assert not state["ready"] and state["estimate_cny"] is None
    doc = sample()
    doc["shots"]["b"]["takes"]["1"]["used_source"] = {"missing": True}
    assert check(doc)["errors"][0]["code"] == "dangling_input"
    doc["shots"]["a"]["refs"] = []
    assert "deleted_subject" in {e["code"] for e in check(doc)["errors"]}


def test_whole_version_refuses_internal_control_or_mismatched_members():
    doc = merge(sample())
    s = doc["scenes"][0]
    args = dict(render_id="R", input_hash="hash", source_revision=1, model="fake", parameters={}, latest=doc["subjects"])
    with pytest.raises(ValueError, match="出口"):
        sg.whole_version(doc, s, {}, **args)
    controlled = change(doc, "frame", shot_id="b", frame_id="f")
    with pytest.raises(ValueError, match="独立首帧"):
        sg.whole_version(controlled, s, media("r"), **args)
    s["whole"] = sg.whole_version(doc, s, media("r"), **args)
    s["members"].reverse()
    with pytest.raises(ValueError, match="定义"):
        check(doc)


def test_rearrange_cannot_create_link_cycle():
    moved = change(sample(), "reorder", order=["B", "A", "C"])
    with pytest.raises(ValueError, match="循环"):
        change(moved, "link", scene_id="A", source_id="B")
    assert check(moved)["edges"] == check(sample())["edges"]
