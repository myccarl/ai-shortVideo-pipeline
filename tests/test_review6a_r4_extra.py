"""Independent 6a checks. Uses existing isolated fixtures, no render calls."""
from hashlib import sha256

import pytest

from config.settings import get_settings
from db.models import WebAsset
from services.generation import scene_graph as sg
from tests.test_experiment_contract import BASE, _counts, _payload, _sha, exp_env  # noqa: F401
from tests.test_review6a_r2_extra import _new_snapshot
from tests.test_web_api import web_env  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("chained,damage", [(True, "missing"), (True, "changed"), (False, "missing")])
async def test_review4_downstream_materials(exp_env, monkeypatch, chained, damage):
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setattr(get_settings(), "scene_render_workspaces", "default")
    e, c = exp_env, exp_env["client"]
    first, second, third = e["shot1"], e["shot2"], e["shot3"]

    def configure(db, doc):
        upstream, downstream = doc["scenes"]
        upstream["members"] = [first]
        downstream["members"] = [second, third]
        doc["shots"][second]["source"] = {"shot": first} if chained else {}
        doc["shots"][third]["source"] = {"shot": second}
        file = e["output_dir"] / "P" / "whole_downstream.mp4"
        file.write_bytes(b"valid-whole-downstream")
        db.add(WebAsset(id="WHOLED", project_id="P", rel_path="P/whole_downstream.mp4", kind="video"))
        downstream["whole"] = sg.whole_version(
            doc, downstream,
            {"asset_id": "WHOLED", "sha256": _sha(file), "tail": sha256(b"tail").hexdigest()},
            render_id="wd1", input_hash="hd1", source_revision=2, model="offline-kling3",
            parameters={"audio": "off"}, latest={},
        )

    rev = await _new_snapshot(e, "review4-downstream", configure)
    req = _payload(e["branch_id"], rev, first)
    url = BASE + "/preview"
    ok = await c.post(url, json=req)
    assert ok.status_code == 200, ok.text
    b = next(v for v in ok.json()["variants"] if v["label"] == "B")
    assert any(x["kind"] == "whole_scene_video" for x in b["pending_outputs"]) == chained
    old = e["output_dir"] / "P" / "s3.mp4"
    saved_bytes = old.read_bytes()
    if damage == "missing":
        old.unlink()
    else:
        old.write_bytes(b"changed-version")
    before = await _counts(e["session_factory"])
    try:
        r = await c.post(url, json=req)
        if not chained:
            assert r.status_code == 200, r.text
            arm = next(v for v in r.json()["variants"] if v["label"] == "B")
            assert any(x.get("asset_id") == "WHOLED" for x in arm["reused_items"])
            return
        # An old confirmation must be rejected before any draft is written.
        stale = await c.post(BASE, json={**req, "preview_hash": ok.json()["preview_hash"], "request_id": "stale"})
        assert stale.status_code in (409, 422)
        assert before == await _counts(e["session_factory"])
        if r.status_code == 200:
            # A preview that lists a blocked path must prevent confirmation.
            blocked = await c.post(BASE, json={**req, "preview_hash": r.json()["preview_hash"], "request_id": "fresh"})
            assert blocked.status_code in (409, 422), "downstream has no executable path but drafts were created"
        else:
            assert r.status_code in (409, 422)
        assert before == await _counts(e["session_factory"])
    finally:
        old.write_bytes(saved_bytes)
    assert (await c.post(url, json=req)).status_code == 200


@pytest.mark.asyncio
async def test_review4_multihop_chain_and_excluded_scene_rules(exp_env, monkeypatch):
    """Verify 3-scene chain S1 -> S2 -> S3:
    - Excluded unused S3 with broken take does NOT block preview.
    - Included S3 chained through excluded S2 DOES validate S2 & S3.
    - Broken hidden take in hop-3 whole-scene S3 blocks preview until restored.
    - Serialized experiment exposes request_id for exact client-side verification.
    """
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setattr(get_settings(), "scene_render_workspaces", "default")
    e, c = exp_env, exp_env["client"]
    first, second, third = e["shot1"], e["shot2"], e["shot3"]

    def configure_excluded_unused(db, doc):
        s1, s2 = doc["scenes"]
        s1["members"] = [first, second]
        s2["members"] = [third]
        s2["included"] = False
        doc["shots"][second]["source"] = {"shot": first}
        doc["shots"][third]["source"] = {"shot": second}
        doc["shots"][second]["takes"]["1"]["used_source"] = sg.binding(doc, second)
        doc["shots"][third]["takes"]["1"]["used_source"] = sg.binding(doc, third)
        doc["cut"] = sg.cut_inputs(doc)

    rev_excl = await _new_snapshot(e, "r4-excl-unused", configure_excluded_unused)
    s3_file = e["output_dir"] / "P" / "s3.mp4"
    saved_s3 = s3_file.read_bytes()
    s3_file.unlink()
    try:
        # Excluded and unused S2 must NOT block preview of editing S1.
        res_excl = await c.post(BASE + "/preview", json=_payload(e["branch_id"], rev_excl, first))
        assert res_excl.status_code == 200, res_excl.text
    finally:
        s3_file.write_bytes(saved_s3)

    # 3-scene chain: S1 -> S2 (per-shot, included=False!) -> S3 (per-shot, included=True!)
    def configure_multihop(db, doc):
        s1, s2 = doc["scenes"]
        s1["members"] = [first]
        s2["members"] = [second]
        s2["included"] = False
        s3_id = "scene3multihop"
        doc["scenes"].append({
            "id": s3_id,
            "name": "场景3",
            "included": True,
            "whole": None,
            "members": [third],
        })
        doc["shots"][second]["source"] = {"shot": first}
        doc["shots"][third]["source"] = {"shot": second}
        # Refresh recorded inputs so R itself is clean and ready before breaking hop files.
        doc["shots"][second]["takes"]["1"]["used_source"] = sg.binding(doc, second)
        doc["shots"][third]["takes"]["1"]["used_source"] = sg.binding(doc, third)
        doc["cut"] = sg.cut_inputs(doc)

    rev_mh = await _new_snapshot(e, "r4-multihop", configure_multihop)
    # Break hop-2 (even though excluded, included S3 depends on S2's tail!).
    s2_file = e["output_dir"] / "P" / "s2.mp4"
    saved_s2 = s2_file.read_bytes()
    s2_file.unlink()
    before = await _counts(e["session_factory"])
    try:
        blocked_mh = await c.post(BASE + "/preview", json=_payload(e["branch_id"], rev_mh, first))
        assert blocked_mh.status_code in (409, 422), blocked_mh.text
        assert before == await _counts(e["session_factory"])
    finally:
        s2_file.write_bytes(saved_s2)

    # Restore S2, break hop-3 S3 -> must also block!
    s3_file.unlink()
    try:
        blocked_s3 = await c.post(BASE + "/preview", json=_payload(e["branch_id"], rev_mh, first))
        assert blocked_s3.status_code in (409, 422), blocked_s3.text
        assert before == await _counts(e["session_factory"])
    finally:
        s3_file.write_bytes(saved_s3)

    # Restored: preview succeeds, create succeeds, and response exposes exact request_id.
    req = _payload(e["branch_id"], rev_mh, first)
    p_ok = await c.post(BASE + "/preview", json=req)
    assert p_ok.status_code == 200, p_ok.text
    c_ok = await c.post(BASE, json={**req, "preview_hash": p_ok.json()["preview_hash"], "request_id": "req-verify-id"})
    assert c_ok.status_code == 200, c_ok.text
    assert c_ok.json()["request_id"] == "req-verify-id"
    listed = (await c.get(BASE)).json()["experiments"]
    assert any(item["request_id"] == "req-verify-id" for item in listed)


@pytest.mark.asyncio
async def test_review4_downstream_whole_unexecutable_falls_back_to_valid_per_shot(exp_env, monkeypatch):
    """If downstream S2's whole-scene artifact is valid in R yet cannot be re-rendered as whole_scene
    (e.g. total duration 16s > 15s limit) while its per-shot takes remain valid, preview must NOT
    advertise whole_scene_video and must fall back cleanly to per-shot."""
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setattr(get_settings(), "scene_render_workspaces", "default")
    e, c = exp_env, exp_env["client"]
    first, second, third = e["shot1"], e["shot2"], e["shot3"]

    def configure(db, doc):
        upstream, downstream = doc["scenes"]
        upstream["members"] = [first]
        downstream["members"] = [second, third]
        doc["shots"][second]["source"] = {"shot": first}
        doc["shots"][third]["source"] = {"shot": second}
        doc["shots"][second]["seconds"] = 8
        doc["shots"][third]["seconds"] = 8
        file = e["output_dir"] / "P" / "whole_down_fb.mp4"
        file.write_bytes(b"valid-whole-fb")
        db.add(WebAsset(id="WHOLEFB", project_id="P", rel_path="P/whole_down_fb.mp4", kind="video"))
        downstream["whole"] = sg.whole_version(
            doc, downstream,
            {"asset_id": "WHOLEFB", "sha256": _sha(file), "tail": sha256(b"tail").hexdigest()},
            render_id="wdfb", input_hash="hdfb", source_revision=2, model="offline-kling3",
            parameters={"audio": "off"}, latest={},
        )
        doc["cut"] = sg.cut_inputs(doc)

    rev = await _new_snapshot(e, "r4-down-fb", configure)
    res = await c.post(BASE + "/preview", json=_payload(e["branch_id"], rev, first))
    assert res.status_code == 200, res.text
    b = next(v for v in res.json()["variants"] if v["label"] == "B")
    assert not any(x["kind"] == "whole_scene_video" for x in b["pending_outputs"])
    assert any(x["reason"] == "whole_scene_unavailable_fallback_per_shot" for x in b["cascade_redos"])
    assert any(x["kind"] == "shot_video" and x["node"] == f"shot:{second}" for x in b["pending_outputs"])
