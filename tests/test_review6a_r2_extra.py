"""Additional 6a review tests for a428fb0. Use the existing isolated test fixtures."""
from copy import deepcopy
from hashlib import sha256

import pytest

from config.settings import get_settings
from db.models import SceneBranch, SceneBranchEvent, SceneRevision, VideoRecord, WebAsset, WebProject
from services.feedback.ownership_audit import build_ownership_audit
from services.generation import scene_graph as sg, scene_store
from tests.test_experiment_contract import BASE, _payload, _sha, _variants, exp_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401


async def _new_snapshot(env, key, configure):
    async with env["session_factory"]() as db:
        branch = await db.get(SceneBranch, env["branch_id"])
        prior = await db.get(SceneRevision, (branch.id, branch.head))
        doc = deepcopy(prior.snapshot)
        configure(db, doc)
        doc["cut"] = sg.cut_inputs(doc)
        rev, _ = await scene_store._stage_revision(
            db, branch, scene_store.CreateBranch(request_id=key), doc, "test_fixture"
        )
        await db.commit()
        return rev.revision


@pytest.mark.asyncio
async def test_review2_fallback_agrees_with_per_shot_refresh_quote(exp_env, monkeypatch):
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setattr(get_settings(), "scene_render_workspaces", "default")
    e = exp_env
    c, first, second = e["client"], e["shot1"], e["shot2"]

    def configure(db, doc):
        file = e["output_dir"] / "P" / "whole_unit.mp4"
        file.write_bytes(b"whole-scene-8s")
        db.add(WebAsset(id="WH", project_id="P", rel_path="P/whole_unit.mp4", kind="video"))
        doc["shots"][second]["source"] = {"shot": first}
        scene = doc["scenes"][0]
        scene["whole"] = sg.whole_version(
            doc, scene,
            {"asset_id": "WH", "sha256": _sha(file), "tail": sha256(b"tail").hexdigest()},
            render_id="w1", input_hash="h1", source_revision=2,
            model="offline-kling3", parameters={"audio": "off"}, latest={},
        )

    rev = await _new_snapshot(e, "whole-fallback", configure)
    body = _payload(e["branch_id"], rev, first, variants=_variants(first, visual="字" * 513))
    preview = (await c.post(BASE + "/preview", json=body)).json()
    arm = next(v for v in preview["variants"] if v["label"] == "B")
    assert not arm["render_paths"]["whole_scene"]["available"] and arm["render_paths"]["per_shot"]["available"]
    created = (await c.post(BASE, json={**body, "preview_hash": preview["preview_hash"], "request_id": "fallback"})).json()
    saved = next(v for v in created["variants"] if v["label"] == "B")
    url = f"/api/v1/web/projects/P/branches/{saved['branch_id']}/scenes/{e['scene1_id']}/quote"
    quote = (await c.post(url, json={"revision": 1, "scope": "refresh", "transition": "cut"})).json()
    expected = {f"shot:{k}" for step in quote["per_shot"]["steps"] if not step["reuse"] for k in step["members"]}
    assert expected == {f"shot:{first}", f"shot:{second}"}
    for v in (arm, saved):
        assert {x["node"] for x in v["pending_outputs"] if x["kind"] == "shot_video"} == expected


@pytest.mark.asyncio
async def test_review2_excluded_downstream_is_not_an_experiment_output(exp_env):
    e = exp_env
    s1, s2, s3 = e["shot1"], e["shot2"], e["shot3"]

    def configure(db, doc):
        doc["scenes"][-1]["included"] = False
        for parent, child in [(s1, s2), (s2, s3)]:
            doc["shots"][child]["source"] = {"shot": parent}
            doc["shots"][child]["takes"]["1"].update(
                source={"shot": parent},
                used_source=sg.tail_source(parent, "1", doc["shots"][parent]["takes"]["1"]["media"]),
            )

    rev = await _new_snapshot(e, "exclude-outro", configure)
    res = await e["client"].post(BASE + "/preview", json=_payload(e["branch_id"], rev, s1))
    assert res.status_code == 200
    pv = res.json()
    assert {s["shot_id"] for s in pv["baseline"]["shots"]} == {s1, s2}
    arm = next(v for v in pv["variants"] if v["label"] == "B")
    assert {x["node"] for x in arm["pending_outputs"] if x["kind"] == "shot_video"} == {f"shot:{s1}", f"shot:{s2}"}
    assert all(x.get("shot_id") != s3 for x in arm["cascade_redos"])


@pytest.mark.asyncio
async def test_review2_unrelated_root_same_suffix_is_not_proof(exp_env, tmp_path):
    e = exp_env
    other = tmp_path / "different-root" / "P" / "cut.mp4"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"not the adopted cut")
    assert _sha(other) != _sha(e["files"]["cut"])
    async with e["session_factory"]() as db:
        db.add(SceneBranchEvent(
            workspace_id="default", project_id="P", branch_id=e["branch_id"], revision=e["revision"],
            actor="tester", action="choose", request_id="choose-review2", request_hash="a" * 64,
            details={"name": "R", "final": {"asset_id": "FINAL", "sha256": _sha(e["files"]["cut"])}},
        ))
        db.add(VideoRecord(id="OTHERFILE", title="旧片", video_path=str(other)))
        proj = await db.get(WebProject, "P")
        proj.last_video_id = "OTHERFILE"
        await db.flush()
        audit = await build_ownership_audit(db)
        assert audit["summary"]["studio_matched_video_records"] == 0
        assert audit["summary"]["studio_adopted_without_video_record"] == 1


@pytest.mark.asyncio
async def test_review2_rename_cannot_silently_replace_confirmed_control_title(exp_env):
    e = exp_env
    c, bid = e["client"], e["branch_id"]
    body = _payload(bid, e["revision"], e["shot1"])
    preview = (await c.post(BASE + "/preview", json=body)).json()
    async with e["session_factory"]() as db:
        meta = (await db.get(SceneBranch, bid)).meta_version
    renamed = await c.post(f"/api/v1/web/projects/P/branches/{bid}/lifecycle", json={
        "action": "rename", "name": "未预览的新名字", "request_id": "rename-R",
        "revision": e["revision"], "meta_version": meta,
    })
    assert renamed.status_code == 200
    result = await c.post(BASE, json={**body, "preview_hash": preview["preview_hash"], "request_id": "after-rename"})
    if result.status_code == 200:
        control = next(v for v in result.json()["variants"] if v["label"] == "R")
        assert control["title"] == preview["control"]["title"]
        assert result.json()["baseline"]["branch_name"] == preview["baseline"]["branch_name"]
    else:
        assert result.status_code == 409


@pytest.mark.asyncio
async def test_review2_fallback_reuses_independent_shot2_and_reconnect_s2_restores_shot3(exp_env):
    """Additional edge coverage: independent valid shot 2 reused on fallback; reconnecting S2 restores shot 3."""
    e = exp_env
    c, s1, s2, s3 = e["client"], e["shot1"], e["shot2"], e["shot3"]

    def configure_indep_whole(db, doc):
        file = e["output_dir"] / "P" / "whole_indep.mp4"
        file.write_bytes(b"whole-indep-8s")
        db.add(WebAsset(id="WHI", project_id="P", rel_path="P/whole_indep.mp4", kind="video"))
        # Shot 2 has no tail dependency (fresh) and retains a valid old per-shot take V2!
        doc["shots"][s2]["source"] = {}
        doc["shots"][s2]["takes"]["1"]["source"] = {}
        doc["shots"][s2]["takes"]["1"]["used_source"] = {}
        scene = doc["scenes"][0]
        scene["whole"] = sg.whole_version(
            doc, scene,
            {"asset_id": "WHI", "sha256": _sha(file), "tail": sha256(b"tail").hexdigest()},
            render_id="wi1", input_hash="hi1", source_revision=2,
            model="offline-kling3", parameters={"audio": "off"}, latest={},
        )

    rev_indep = await _new_snapshot(e, "whole-indep-fallback", configure_indep_whole)
    body_indep = _payload(e["branch_id"], rev_indep, s1, variants=_variants(s1, visual="字" * 513))
    pv_indep = (await c.post(BASE + "/preview", json=body_indep)).json()
    b_indep = next(v for v in pv_indep["variants"] if v["label"] == "B")
    assert {x["node"] for x in b_indep["pending_outputs"] if x["kind"] == "shot_video"} == {f"shot:{s1}"}
    assert any(x.get("shot_id") == s2 and x["kind"] == "video" for x in b_indep["reused_items"])

    def configure_reconnected_s2(db, doc):
        doc["scenes"][0]["whole"] = None
        doc["scenes"][-1]["included"] = True
        for parent, child in [(s1, s2), (s2, s3)]:
            doc["shots"][child]["source"] = {"shot": parent}
            doc["shots"][child]["takes"]["1"].update(
                source={"shot": parent},
                used_source=sg.tail_source(parent, "1", doc["shots"][parent]["takes"]["1"]["media"]),
            )

    rev_recon = await _new_snapshot(e, "reconnect-s2", configure_reconnected_s2)
    pv_recon = (await c.post(BASE + "/preview", json=_payload(e["branch_id"], rev_recon, s1))).json()
    b_recon = next(v for v in pv_recon["variants"] if v["label"] == "B")
    assert {x["node"] for x in b_recon["pending_outputs"] if x["kind"] == "shot_video"} == {
        f"shot:{s1}", f"shot:{s2}", f"shot:{s3}"
    }
