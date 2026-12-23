"""Regression tests reproducing all backend findings from Stage 6a independent review."""

from __future__ import annotations

import hashlib
from copy import deepcopy
from pathlib import Path

import pytest

from config.settings import get_settings
from db.models import (
    SceneBranch,
    SceneBranchEvent,
    SceneOrder,
    SceneRevision,
    VideoRecord,
    WebAsset,
    WebProject,
)
from services.feedback.ownership_audit import build_ownership_audit
from services.generation import (
    scene_budget as budget,
    scene_compare,
    scene_composition as comp,
    scene_graph as sg,
    scene_store,
    scene_studio,
)
from tests.test_experiment_contract import BASE, _payload, _sha, _variants, exp_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401


@pytest.mark.asyncio
async def test_p1_1_unmixed_bgm_blocked_across_graph_choose_compare_compose_and_baseline(exp_env, monkeypatch):
    """Finding #1: C draft with unmixed BGM must never pass cut/choose/compare/compose/new-baseline."""
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setattr(get_settings(), "scene_render_workspaces", "default,other")
    client = exp_env["client"]
    sf = exp_env["session_factory"]
    bid, rev, s1 = exp_env["branch_id"], exp_env["revision"], exp_env["shot1"]

    body = _payload(bid, rev, s1)
    pv = (await client.post(BASE + "/preview", json=body)).json()
    created = (await client.post(BASE, json={**body, "request_id": "exp-c-bgm", "preview_hash": pv["preview_hash"]})).json()
    c_var = next(v for v in created["variants"] if v["label"] == "C")
    c_bid = c_var["branch_id"]

    # 1. Graph view for C must NOT be ready; final must flag bgm.
    g_c = (await client.get(f"/api/v1/web/projects/P/branches/{c_bid}/graph")).json()
    assert g_c["ready"] is False
    assert "bgm" in g_c["planned"].get("final", [])

    # 2. Strict workbench choose with require_valid_final=true must fail (409).
    choose_res = await client.post(
        f"/api/v1/web/projects/P/branches/{c_bid}/lifecycle",
        json={
            "request_id": "choose-c",
            "revision": 1,
            "meta_version": 0,
            "action": "choose",
            "require_valid_final": True,
            "expected_final_asset_id": created["final_asset_id"],
        },
    )
    assert choose_res.status_code == 409

    # 3. 5e compare must show C's final as NOT ready / NOT in final / NOT selectable and draft inputs differing from R.
    cmp_res = await scene_compare.read_comparison("P", scope="final", left_branch_id=bid, left_revision=rev, right_branch_id=c_bid, right_revision=1)
    cmp_c = cmp_res["comparison"]
    assert cmp_c["right"]["adoption"]["is_in_final"] is False
    assert cmp_c["right"]["selectable_for_current"] is False
    assert "bgm" in cmp_c["right"]["planned"].get("final", [])
    assert any(d.get("field") == "bgm" for d in cmp_c["diff"]["draft_input_diffs"])

    # 4. Using C as a new experiment baseline R must be rejected (409).
    new_body = _payload(
        c_bid,
        1,
        s1,
        variants=[
            {"label": "A", "factor": "hook", "shot_id": s1, "narration": "再改一句？"},
            {"label": "B", "factor": "opening_shot", "shot_id": s1, "visual": "另一角度"},
            {"label": "C", "factor": "bgm", "bgm": {"filename": "tech_pulse_pad.mp3"}},
        ],
    )
    assert (await client.post(BASE + "/preview", json=new_body)).status_code == 409

    # 5. Legacy 5c compose quote and scene_composition.timeline must refuse unsupported BGM intent.
    compose_resp = await client.post(f"/api/v1/web/projects/P/branches/{c_bid}/compose/quote", json={"revision": 1, "scope": "refresh", "transition": "cut"})
    assert compose_resp.status_code == 200, compose_resp.text
    compose_q = compose_resp.json()
    assert "unavailable" in compose_q["compose"]
    assert "背景音乐" in compose_q["compose"]["unavailable"]

    async with sf() as db:
        c_rev = await db.get(SceneRevision, (c_bid, 1))
        assets = {a.id: a for a in await scene_store._assets(db, "P")}
    with pytest.raises(comp.AlignmentError, match="BGM|背景音乐"):
        comp.timeline(c_rev.snapshot, assets, "cut")

    # 6. Clearing BGM intent restores ready state (without mutating legacy no-BGM compatibility).
    cleared = deepcopy(c_rev.snapshot)
    cleared.pop("bgm", None)
    assert sg.analyze(cleared, {}, set())["ready"] is True


@pytest.mark.asyncio
async def test_p1_2_narration_only_recompose_traces_compose_order_narration(exp_env):
    """Finding #2: Re-composing after changing narration must freeze the compose order's narration."""
    client = exp_env["client"]
    sf = exp_env["session_factory"]
    bid, s1 = exp_env["branch_id"], exp_env["shot1"]

    # Create revision 3 where narration was changed to "这次只改旁白" and a new final cut was composed at rev 3.
    new_cut = exp_env["output_dir"] / "P" / "cut_narr.mp4"
    new_cut.write_bytes(b"final-cut-after-narration-change")
    new_cut_sha = _sha(new_cut)

    async with sf() as db:
        branch = await db.get(SceneBranch, bid)
        r2 = await db.get(SceneRevision, (bid, 2))
        doc3 = deepcopy(r2.snapshot)
        doc3["shots"][s1]["narration"] = "这次只改旁白"
        doc3["cut"] = sg.cut_inputs(doc3)
        doc3["final"] = {"asset_id": "FINAL_NARR", "sha256": new_cut_sha}
        db.add(WebAsset(id="FINAL_NARR", project_id="P", rel_path="P/cut_narr.mp4", kind="video"))
        rev3, _ = await scene_store._stage_revision(
            db, branch, scene_store.CreateBranch(request_id="rev-narr-only"), doc3, "edit_and_compose"
        )
        # Compose order ran at revision 3 with narration "这次只改旁白" (NOT old video take rev 2!).
        db.add(
            SceneOrder(
                id="ORD_COMP_NARR",
                workspace_id="default",
                project_id="P",
                branch_id=bid,
                revision=rev3.revision,
                request_id="req-comp-narr",
                request_hash="1" * 64,
                status="completed",
                quote={"mode": "compose", "offline": True, "transition": "cut"},
                actions=[{"kind": "post", "state": "done", "media": {"asset_id": "FINAL_NARR", "sha256": new_cut_sha}}],
                outcome={"settled_cny": 0.26},
            )
        )
        # Simulate selecting rev 3 as final revision 4 (so selected_revision=4 != source_revision=3).
        doc4 = deepcopy(doc3)
        rev4, _ = await scene_store._stage_revision(
            db, branch, scene_store.CreateBranch(request_id="rev-narr-sel"), doc4, "select_result"
        )
        # Mutate live draft narration on rev 4 AFTER compose? No, keep rev4 matching cut, check source_rev=3.
        await db.commit()

    # Variant A tries to change narration from "这次只改旁白" to "手冲总发苦？" -> before MUST be "这次只改旁白"!
    pv = (await client.post(BASE + "/preview", json=_payload(bid, rev4.revision, s1))).json()
    shot1_frozen = next(sh for sh in pv["baseline"]["shots"] if sh["shot_id"] == s1)
    assert pv["baseline"]["source_revision"] == rev3.revision
    assert pv["baseline"]["selected_revision"] == rev4.revision
    assert shot1_frozen["narration"] == "这次只改旁白"
    assert shot1_frozen["narration_provenance"]["source"] == "compose_order"
    a_var = next(v for v in pv["variants"] if v["label"] == "A")
    assert a_var["intentional_changes"][0]["before"] == "这次只改旁白"
    assert a_var["intentional_changes"][0]["after"] == "手冲总发苦？"

    # Setting A to the OLD video-gen narration "这只蓝色手冲杯" must show before="这次只改旁白", after="这只蓝色手冲杯"!
    pv_old = (await client.post(BASE + "/preview", json=_payload(bid, rev4.revision, s1, variants=_variants(s1, narration="这只蓝色手冲杯")))).json()
    a_old = next(v for v in pv_old["variants"] if v["label"] == "A")
    assert a_old["intentional_changes"][0]["before"] == "这次只改旁白"
    assert a_old["intentional_changes"][0]["after"] == "这只蓝色手冲杯"

    # Setting A to "这次只改旁白" (same as compose order) must be rejected as no-op (422)!
    noop = await client.post(BASE + "/preview", json=_payload(bid, rev4.revision, s1, variants=_variants(s1, narration="这次只改旁白")))
    assert noop.status_code == 422

    # Case: compose order exists, but legacy shot 1 has NO take order receipt -> narration IS traced from compose order, take provenance is legacy_untraced!
    async with sf() as db:
        row = await db.get(SceneOrder, "ORD_SHOT1")
        await db.delete(row)
        await db.commit()
    pv_mixed = (await client.post(BASE + "/preview", json=_payload(bid, rev4.revision, s1))).json()
    sh1_mixed = next(sh for sh in pv_mixed["baseline"]["shots"] if sh["shot_id"] == s1)
    assert sh1_mixed["narration"] == "这次只改旁白"
    assert sh1_mixed["narration_provenance"]["source"] == "compose_order"
    assert "narration" not in sh1_mixed["unknown_fields"]
    assert sh1_mixed["provenance"]["source"] == "legacy_untraced"
    assert sh1_mixed["provenance"]["traced"] is False


@pytest.mark.asyncio
async def test_p1_4_unverified_order_blocks_preview_and_stale_create(exp_env):
    """Finding #4: An unverified order on the baseline branch must block preview & stale create with 409."""
    client = exp_env["client"]
    sf = exp_env["session_factory"]
    bid, rev, s1 = exp_env["branch_id"], exp_env["revision"], exp_env["shot1"]

    body = _payload(bid, rev, s1)
    pv = (await client.post(BASE + "/preview", json=body)).json()

    async with sf() as db:
        db.add(
            SceneOrder(
                id="ORD_UNV",
                workspace_id="default",
                project_id="P",
                branch_id=bid,
                revision=rev,
                request_id="req-unv",
                request_hash="2" * 64,
                status="unverified",
                quote={"mode": "per_shot", "offline": True, "total_cny": 2.42},
                actions=[],
                outcome={"billing_status": "unverified", "unverified_cny": 2.42},
            )
        )
        await db.commit()

    # Both preview and create with old preview_hash must return 409!
    assert (await client.post(BASE + "/preview", json=body)).status_code == 409
    assert (await client.post(BASE, json={**body, "request_id": "exp-unv", "preview_hash": pv["preview_hash"]})).status_code == 409

    # Once reconciled to completed/settled, preview & create work again.
    async with sf() as db:
        o = await db.get(SceneOrder, "ORD_UNV")
        o.status = "completed"
        o.outcome = {"billing_status": "settled", "settled_cny": 2.42}
        await db.commit()
    assert (await client.post(BASE + "/preview", json=body)).status_code == 200


@pytest.mark.asyncio
async def test_p2_5_ownership_audit_checks_actual_adopted_asset_not_just_last_video_id(exp_env):
    """Finding #5: Unrelated old VideoRecord on last_video_id must NOT hide missing adopted studio cut."""
    sf = exp_env["session_factory"]
    async with sf() as db:
        # Adopt branch final asset FINAL (P/cut.mp4)
        db.add(
            SceneBranchEvent(
                workspace_id="default",
                project_id="P",
                branch_id=exp_env["branch_id"],
                revision=exp_env["revision"],
                actor="tester",
                action="choose",
                request_id="choose-adopt",
                request_hash="a" * 64,
                details={"name": "基线", "final": {"asset_id": "FINAL"}},
            )
        )
        # Link an UNRELATED old.mp4 VideoRecord to WebProject.last_video_id
        db.add(VideoRecord(id="OLDVID", title="无关旧片", video_path="/tmp/old.mp4", source="manual"))
        proj = await db.get(WebProject, "P")
        proj.last_video_id = "OLDVID"
        await db.commit()

        audit = await build_ownership_audit(db)
        assert audit["summary"]["studio_adopted_without_video_record"] == 1
        assert audit["studio_without_video_record"][0]["reason"] == "external_root_path"
        assert audit["summary"]["studio_matched_video_records"] == 0
        assert "publish_records_audit" in audit
        assert "creator_memories_audit" in audit

        # Different file inside trusted output_dir -> unrelated_last_video_id
        old_vid = await db.get(VideoRecord, "OLDVID")
        old_vid.video_path = str(exp_env["files"]["s1"])
        await db.commit()
        audit_other = await build_ownership_audit(db)
        assert audit_other["summary"]["studio_matched_video_records"] == 0
        assert audit_other["studio_without_video_record"][0]["reason"] == "unrelated_last_video_id"

        # Relative path under trusted output_dir pointing to actual adopted asset -> matched!
        old_vid.video_path = "P/cut.mp4"
        await db.commit()
        audit_rel = await build_ownership_audit(db)
        assert audit_rel["summary"]["studio_matched_video_records"] == 1

        # Exact canonical path matching adopted asset -> matched!
        old_vid.video_path = str(exp_env["files"]["cut"])
        await db.commit()
        audit2 = await build_ownership_audit(db)
        assert audit2["summary"]["studio_adopted_without_video_record"] == 0
        assert audit2["summary"]["studio_matched_video_records"] == 1


@pytest.mark.asyncio
async def test_p2_6_excluded_unrelated_draft_does_not_block_valid_baseline(exp_env):
    """Finding #6: An excluded (included=False) draft with no included consumers must not block valid R."""
    client = exp_env["client"]
    sf = exp_env["session_factory"]
    bid, s1 = exp_env["branch_id"], exp_env["shot1"]

    async with sf() as db:
        branch = await db.get(SceneBranch, bid)
        cur = await db.get(SceneRevision, (bid, branch.head))
        doc = deepcopy(cur.snapshot)
        doc["shots"]["draft_extra"] = {
            "clip_no": 4,
            "index": 3,
            "visual": "独立未入片草稿",
            "narration": "",
            "seconds": 4,
            "hint": "",
            "location": "table",
            "character": "",
            "refs": [],
            "selected": "0",
            "takes": {},
            "frames": {},
            "source": {},
        }
        doc["scenes"].append({"id": "sc_draft", "members": ["draft_extra"], "name": "草稿", "whole": None, "included": False})
        rev_draft, _ = await scene_store._stage_revision(
            db, branch, scene_store.CreateBranch(request_id="add-excluded-draft"), doc, "append"
        )
        await db.commit()

    # Unrelated excluded draft MUST NOT block preview!
    pv = await client.post(BASE + "/preview", json=_payload(bid, rev_draft.revision, s1))
    assert pv.status_code == 200, pv.text

    # Once an included shot depends on the excluded draft -> MUST block (409)!
    async with sf() as db:
        branch = await db.get(SceneBranch, bid)
        cur = await db.get(SceneRevision, (bid, branch.head))
        doc = deepcopy(cur.snapshot)
        doc["shots"][s1]["source"] = {"shot": "draft_extra"}
        rev_dep, _ = await scene_store._stage_revision(
            db, branch, scene_store.CreateBranch(request_id="dep-excluded-draft"), doc, "test_fixture"
        )
        await db.commit()
    assert (await client.post(BASE + "/preview", json=_payload(bid, rev_dep.revision, s1))).status_code == 409


@pytest.mark.asyncio
async def test_p2_7_and_11_whole_scene_reuse_units_and_512_visual_boundary(exp_env):
    """Findings #7 & #11: Whole-scene counts as 1 reused unit, and >512 visual flags whole_scene unavailable."""
    client = exp_env["client"]
    sf = exp_env["session_factory"]
    bid, s1, s2 = exp_env["branch_id"], exp_env["shot1"], exp_env["shot2"]
    s3 = exp_env["shot3"]

    whole_file = exp_env["output_dir"] / "P" / "whole_unit.mp4"
    whole_file.write_bytes(b"whole-8s")
    whole_sha = _sha(whole_file)
    async with sf() as db:
        db.add(WebAsset(id="WU1", project_id="P", rel_path="P/whole_unit.mp4", kind="video"))
        branch = await db.get(SceneBranch, bid)
        cur = await db.get(SceneRevision, (bid, branch.head))
        doc = deepcopy(cur.snapshot)
        doc["shots"][s2]["source"] = {"shot": s1}
        doc["scenes"][0]["whole"] = sg.whole_version(
            doc,
            doc["scenes"][0],
            {"asset_id": "WU1", "sha256": whole_sha, "tail": hashlib.sha256(b"wt").hexdigest()},
            render_id="wu1",
            input_hash="wh1",
            source_revision=2,
            model="offline-kling3",
            parameters={"audio": "off"},
            latest={},
        )
        doc["cut"] = sg.cut_inputs(doc)
        rev_w, _ = await scene_store._stage_revision(
            db, branch, scene_store.CreateBranch(request_id="rev-whole-unit"), doc, "whole"
        )
        await db.commit()

    # Finding #7: A and C list 2 reused video units (S1 whole_scene_video once + S2 shot video once), NOT 3!
    pv = (await client.post(BASE + "/preview", json=_payload(bid, rev_w.revision, s1))).json()
    for lbl in ("A", "C"):
        arm = next(v for v in pv["variants"] if v["label"] == lbl)
        vids = [x for x in arm["reused_items"] if x["kind"] in ("video", "whole_scene_video")]
        assert len(vids) == 2, f"{lbl} reused videos={vids}"
        assert vids[0]["kind"] == "whole_scene_video" and set(vids[0]["members"]) == {s1, s2}
        assert vids[0]["estimated_boundaries"] is True
        assert vids[1]["kind"] == "video" and vids[1]["shot_id"] == s3

    # Finding #11: 512 chars keeps whole_scene available; 513 chars flags whole_scene unavailable & per_shot fallback!
    pv_512 = (await client.post(BASE + "/preview", json=_payload(bid, rev_w.revision, s1, variants=_variants(s1, visual="字" * 512)))).json()
    b_512 = next(v for v in pv_512["variants"] if v["label"] == "B")
    assert b_512["render_paths"]["whole_scene"]["available"] is True

    pv_513 = (await client.post(BASE + "/preview", json=_payload(bid, rev_w.revision, s1, variants=_variants(s1, visual="字" * 513)))).json()
    b_513 = next(v for v in pv_513["variants"] if v["label"] == "B")
    assert b_513["render_paths"]["whole_scene"]["available"] is False
    assert "512" in b_513["render_paths"]["whole_scene"]["reason"]
    assert b_513["render_paths"]["per_shot"]["available"] is True


@pytest.mark.asyncio
async def test_p2_8_and_10_title_bound_to_preview_hash_and_bgm_rounded_validation(exp_env):
    """Findings #8 & #10: Title changes invalidate preview_hash; BGM rounding must not produce 0 length/volume."""
    client = exp_env["client"]
    bid, rev, s1 = exp_env["branch_id"], exp_env["revision"], exp_env["shot1"]

    # Finding #8: changing variants[0].title with old preview_hash must return 409!
    body = _payload(bid, rev, s1)
    pv = (await client.post(BASE + "/preview", json=body)).json()
    renamed = deepcopy(body)
    renamed["variants"][0]["title"] = "另一个未经预览的名字"
    assert (await client.post(BASE, json={**renamed, "request_id": "exp-ren", "preview_hash": pv["preview_hash"]})).status_code == 409

    # Re-previewing with the new title succeeds with a new hash.
    pv_ren = (await client.post(BASE + "/preview", json=renamed)).json()
    assert pv_ren["preview_hash"] != pv["preview_hash"]
    assert (await client.post(BASE, json={**renamed, "request_id": "exp-ren", "preview_hash": pv_ren["preview_hash"]})).status_code == 200

    # Content dedup still cannot be bypassed by renaming two identical variants!
    dup_ren = _payload(
        bid,
        rev,
        s1,
        variants=[
            {"label": "A", "factor": "hook", "title": "名1", "shot_id": s1, "narration": "同样的话"},
            {"label": "B", "factor": "hook", "title": "名2", "shot_id": s1, "narration": "同样的话"},
            {"label": "C", "factor": "bgm", "bgm": {"filename": "chill_warm_pad.mp3"}},
        ],
    )
    assert (await client.post(BASE + "/preview", json=dup_ren)).status_code == 422

    # Finding #10: tiny BGM values that round to 0.0 must be rejected with 422!
    for bad_bgm in (
        {"filename": "chill_warm_pad.mp3", "in_sec": 0.00001, "out_sec": 0.00002, "volume_ratio": 0.00001, "fade_in_sec": 0.0, "fade_out_sec": 0.0},
        {"filename": "chill_warm_pad.mp3", "in_sec": 1.0, "out_sec": 1.0004, "volume_ratio": 0.3, "fade_in_sec": 0.0, "fade_out_sec": 0.0},
        {"filename": "chill_warm_pad.mp3", "in_sec": 0.0, "out_sec": 10.0, "volume_ratio": 0.0004, "fade_in_sec": 0.0, "fade_out_sec": 0.0},
        {"filename": "chill_warm_pad.mp3", "in_sec": 29.9999, "out_sec": 30.0, "volume_ratio": 0.3, "fade_in_sec": 0.0, "fade_out_sec": 0.0},
        {"filename": "chill_warm_pad.mp3", "in_sec": 0.0, "out_sec": 1.0, "volume_ratio": 0.3, "fade_in_sec": 0.5006, "fade_out_sec": 0.5006},
    ):
        bad_body = _payload(
            bid,
            rev,
            s1,
            variants=[_variants(s1)[0], _variants(s1)[1], {"label": "C", "factor": "bgm", "bgm": bad_bgm}],
        )
        res = await client.post(BASE + "/preview", json=bad_body)
        assert res.status_code == 422, f"Expected 422 for {bad_bgm}, got {res.status_code}: {res.text}"

    # Minimum legal rounded segment (0.001s, volume 0.001) succeeds!
    ok_bgm = {"filename": "chill_warm_pad.mp3", "in_sec": 0.0, "out_sec": 0.001, "volume_ratio": 0.001, "fade_in_sec": 0.0, "fade_out_sec": 0.0}
    ok_body = _payload(bid, rev, s1, variants=[_variants(s1)[0], _variants(s1)[1], {"label": "C", "factor": "bgm", "bgm": ok_bgm}])
    ok_res = await client.post(BASE + "/preview", json=ok_body)
    assert ok_res.status_code == 200, ok_res.text
    assert ok_res.json()["variants"][2]["bgm_intent"]["out_sec"] == 0.001
    assert ok_res.json()["variants"][2]["bgm_intent"]["volume_ratio"] == 0.001
