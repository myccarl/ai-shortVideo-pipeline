"""Stage 6a contract tests: preview purity, baseline provenance, cascades, atomicity, and ownership audit."""

from __future__ import annotations

import hashlib
import io
import json
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from PIL import Image
from sqlalchemy import func, select

from api import web_api
from config.settings import get_settings
from db.models import (
    ApprovalAudit,
    ConversationState,
    Experiment,
    ExperimentVariant,
    SceneBranch,
    SceneBranchEvent,
    SceneOrder,
    SceneRevision,
    SelectionEvent,
    UsageCharge,
    VideoMetric,
    VideoRecord,
    WebAsset,
    WebProject,
    Workspace,
)
from services.accounts.context import Principal
from services.ecom import library as ecom_library
from services.feedback.metrics_import import import_metrics_export
from services.feedback.ownership_audit import build_ownership_audit
from services.generation import experiments, graph, scene_graph as sg, scene_store, subjects
from tests.test_web_api import web_env  # noqa: F401

BASE = "/api/v1/web/projects/P/experiments"


def _make_img(path: Path, color: str = "#2563eb") -> str:
    Image.new("RGB", (64, 64), color).save(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _variants(shot_id: str, *, narration: str = "手冲总发苦？", visual: str = "俯拍蓝色手冲杯，展示釉面光泽", bgm: str = "chill_warm_pad.mp3"):
    return [
        {"label": "A", "factor": "hook", "shot_id": shot_id, "narration": narration},
        {"label": "B", "factor": "opening_shot", "shot_id": shot_id, "visual": visual},
        {
            "label": "C",
            "factor": "bgm",
            "bgm": {
                "filename": bgm,
                "in_sec": 0.0,
                "volume_ratio": 0.3,
                "fade_in_sec": 0.5,
                "fade_out_sec": 0.5,
            },
        },
    ]


def _payload(branch_id: str, revision: int, shot_id: str, **overrides):
    data = {
        "name": "蓝色手冲杯三版实验",
        "parent_branch_id": branch_id,
        "parent_revision": revision,
        "platform": "douyin",
        "account": "acct-main",
        "traffic_type": "organic",
        "window_hours": 72,
        "primary_metric": "completion_rate",
        "variants": _variants(shot_id),
    }
    data.update(overrides)
    return data


async def _counts(session_factory):
    async with session_factory() as db:
        result = {}
        for name, model in (
            ("experiments", Experiment),
            ("experiment_variants", ExperimentVariant),
            ("scene_branches", SceneBranch),
            ("scene_revisions", SceneRevision),
            ("scene_orders", SceneOrder),
            ("usage_charges", UsageCharge),
            ("selection_events", SelectionEvent),
            ("approval_audit", ApprovalAudit),
            ("scene_branch_events", SceneBranchEvent),
        ):
            result[name] = (await db.execute(select(func.count()).select_from(model))).scalar_one()
        return result


@pytest_asyncio.fixture
async def exp_env(web_env, monkeypatch, tmp_path):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "scene_graph_workspaces", "default,other")
    monkeypatch.setattr(cfg, "scene_studio_workspaces", "default,other")
    monkeypatch.setattr(cfg, "experiment_workspaces", "default,other")
    monkeypatch.setattr(cfg, "experiment_import_workspaces", "")
    monkeypatch.setattr(cfg, "experiment_insight_workspaces", "")
    monkeypatch.setattr(cfg, "data_dir", tmp_path / "ecom_data")
    monkeypatch.setattr(
        scene_store,
        "extract_last_frame",
        lambda src, dest: Path(dest).write_bytes(b"tail:" + Path(src).read_bytes()),
    )

    root = web_env["output_dir"]
    pdir = root / "P"
    pdir.mkdir(parents=True, exist_ok=True)
    frame_a = pdir / "f1.png"
    frame_b = pdir / "f2.png"
    _make_img(frame_a, "#1d4ed8")
    _make_img(frame_b, "#0f172a")
    s1 = pdir / "s1.mp4"
    s2 = pdir / "s2.mp4"
    s3 = pdir / "s3.mp4"
    cut = pdir / "cut.mp4"
    s1.write_bytes(b"video-shot-1")
    s2.write_bytes(b"video-shot-2")
    s3.write_bytes(b"video-shot-3")
    cut.write_bytes(b"final-cut-12s")

    async with web_env["session_factory"]() as db:
        db.add(Workspace(id="default", name="默认工作区", monthly_budget_cny=100.0, disabled=False))
        db.add(Workspace(id="other", name="其他工作区", monthly_budget_cny=100.0, disabled=False))
        db.add(WebProject(id="P", conversation_id="P", workspace_id="default", status="completed", title="蓝色手冲杯"))
        db.add(WebProject(id="Q", conversation_id="Q", workspace_id="default", status="completed", title="空项目"))
        db.add(WebProject(id="O", conversation_id="O", workspace_id="other", status="completed", title="别家项目"))
        await db.flush()
        for aid, rel, kind in (
            ("F1", "P/f1.png", "image"),
            ("F2", "P/f2.png", "image"),
            ("V1", "P/s1.mp4", "video"),
            ("V2", "P/s2.mp4", "video"),
            ("V3", "P/s3.mp4", "video"),
            ("FINAL", "P/cut.mp4", "video"),
        ):
            db.add(WebAsset(id=aid, project_id="P", rel_path=rel, kind=kind))

        clips = [
            {
                "clip_no": 1,
                "scene_id": "S1",
                "location": "bar",
                "scene_summary": "推近蓝色手冲杯，展示杯身",
                "narration_segment": "这只蓝色手冲杯",
                "duration_sec": 4,
                "current_version": 1,
                "frame_options": [{"n": 1, "path": str(frame_a)}],
                "versions": [
                    {
                        "n": 1,
                        "path": str(s1),
                        "first_frame_source": "picked",
                        "visual": {"frame_pick": 1},
                        "script": graph.script_version({"scene_summary": "推近蓝色手冲杯，展示杯身"}),
                        "model": "offline-kling3",
                    }
                ],
            },
            {
                "clip_no": 2,
                "scene_id": "S1",
                "location": "bar",
                "scene_summary": "俯拍热水注入",
                "narration_segment": "细水流稳定萃取",
                "duration_sec": 4,
                "current_version": 1,
                "frame_options": [{"n": 1, "path": str(frame_b)}],
                "versions": [
                    {
                        "n": 1,
                        "path": str(s2),
                        "first_frame_source": "picked",
                        "visual": {"frame_pick": 1},
                        "script": graph.script_version({"scene_summary": "俯拍热水注入"}),
                        "model": "offline-kling3",
                    }
                ],
            },
            {
                "clip_no": 3,
                "scene_id": "S2",
                "location": "table",
                "scene_summary": "成品定格收尾",
                "narration_segment": "每天一杯好咖啡",
                "duration_sec": 4,
                "current_version": 1,
                "frame_options": [{"n": 1, "path": str(frame_b)}],
                "versions": [
                    {
                        "n": 1,
                        "path": str(s3),
                        "first_frame_source": "picked",
                        "visual": {"frame_pick": 1},
                        "script": graph.script_version({"scene_summary": "成品定格收尾"}),
                        "model": "offline-kling3",
                    }
                ],
            },
        ]
        review = {
            "enriched_clips": clips,
            "composed_from": {"1": 1, "2": 1, "3": 1},
            "final_version": "cut",
            "voice_key": "zh-mock",
        }
        db.add(ConversationState(conversation_id="P", payload={"completed_review": review, "last_video_path": str(cut)}))
        await db.commit()

    # Create baseline branch and merge S1 (2 independent shots) + S2 (outro 4s)
    client = web_env["client"]
    base = (await client.post("/api/v1/web/projects/P/branches", json={"request_id": "init-base"})).json()
    bid = base["branch_id"]
    sc1a, sc1b, sc2 = base["scenes"]
    merged = (
        await client.post(
            f"/api/v1/web/projects/P/branches/{bid}/commands",
            json={"request_id": "merge-s1", "revision": 1, "action": "merge", "scene_id": sc1a["id"], "source_id": sc1b["id"]},
        )
    ).json()
    assert merged["revision"] == 2
    shot1, shot2 = merged["scenes"][0]["members"]
    shot3 = merged["scenes"][1]["members"][0]

    # Attach traced compose + take orders (simulating source_revision=2, selected_revision=2)
    async with web_env["session_factory"]() as db:
        db.add(
            SceneOrder(
                id="ORD_SHOT1",
                workspace_id="default",
                project_id="P",
                branch_id=bid,
                revision=2,
                request_id="req-shot1",
                request_hash="a" * 64,
                status="completed",
                quote={"mode": "per_shot", "offline": True, "transition": "cut"},
                actions=[{"kind": "video", "state": "done", "media": {"asset_id": "V1", "sha256": _sha(s1)}}],
                outcome={"settled_cny": 2.67, "unverified_cny": 0.0},
            )
        )
        db.add(
            SceneOrder(
                id="ORD_SHOT2",
                workspace_id="default",
                project_id="P",
                branch_id=bid,
                revision=2,
                request_id="req-shot2",
                request_hash="b" * 64,
                status="completed",
                quote={"mode": "per_shot", "offline": True, "transition": "cut"},
                actions=[{"kind": "video", "state": "done", "media": {"asset_id": "V2", "sha256": _sha(s2)}}],
                outcome={"settled_cny": 2.67, "unverified_cny": 0.0},
            )
        )
        db.add(
            SceneOrder(
                id="ORD_SHOT3",
                workspace_id="default",
                project_id="P",
                branch_id=bid,
                revision=2,
                request_id="req-shot3",
                request_hash="c" * 64,
                status="completed",
                quote={"mode": "per_shot", "offline": True, "transition": "cut"},
                actions=[{"kind": "video", "state": "done", "media": {"asset_id": "V3", "sha256": _sha(s3)}}],
                outcome={"settled_cny": 2.67, "unverified_cny": 0.0},
            )
        )
        db.add(
            SceneOrder(
                id="ORD_COMPOSE",
                workspace_id="default",
                project_id="P",
                branch_id=bid,
                revision=2,
                request_id="req-compose",
                request_hash="d" * 64,
                status="completed",
                quote={"mode": "compose", "offline": True, "transition": "fade"},
                actions=[{"kind": "post", "state": "done", "media": {"asset_id": "FINAL", "sha256": _sha(cut)}}],
                outcome={"settled_cny": 0.26, "unverified_cny": 0.0},
            )
        )
        await db.commit()

    return {
        **web_env,
        "branch_id": bid,
        "revision": 2,
        "scene1_id": merged["scenes"][0]["id"],
        "scene2_id": merged["scenes"][1]["id"],
        "shot1": shot1,
        "shot2": shot2,
        "shot3": shot3,
        "files": {"f1": frame_a, "f2": frame_b, "s1": s1, "s2": s2, "s3": s3, "cut": cut},
    }


@pytest.mark.asyncio
async def test_preview_zero_side_effects_and_fixed_story_diffs(exp_env):
    client = exp_env["client"]
    sf = exp_env["session_factory"]
    bid, rev, s1 = exp_env["branch_id"], exp_env["revision"], exp_env["shot1"]
    hashes_before = {k: _sha(v) for k, v in exp_env["files"].items()}
    counts_before = await _counts(sf)

    opts = await client.get(BASE + "/options")
    assert opts.status_code == 200
    assert opts.json()["import_enabled"] is False
    assert any(t["filename"] == "chill_warm_pad.mp3" and t["authorized"] for t in opts.json()["bgm_catalog"])

    body = _payload(bid, rev, s1)
    r1 = await client.post(BASE + "/preview", json=body)
    r2 = await client.post(BASE + "/preview", json=body)
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200
    data = r1.json()
    assert data["preview_hash"] == r2.json()["preview_hash"]
    assert data["charged_cny"] == 0 and data["dry_run"] is True
    assert data["is_simulated"] is True
    assert data["baseline"]["selected_revision"] == 2
    assert data["baseline"]["source_revision"] == 2
    assert data["baseline"]["final"]["transition"] == "fade"
    assert data["baseline"]["has_unknowns"] is False

    by_label = {v["label"]: v for v in data["variants"]}
    # A: hook narration -> video/frames reused, voice/captions/mix/compose pending
    assert by_label["A"]["cascade_redos"] == []
    assert [p["kind"] for p in by_label["A"]["pending_outputs"]] == ["voice", "captions", "mix", "compose"]
    assert sum(1 for x in by_label["A"]["reused_items"] if x["kind"] == "video") == 3
    # B: opening visual with independent shot 2 -> NO cascade redo, shot 2 & shot 3 reused!
    assert by_label["B"]["cascade_redos"] == []
    assert [p["kind"] for p in by_label["B"]["pending_outputs"]] == ["shot_video", "compose"]
    reused_b_vids = {x["shot_id"] for x in by_label["B"]["reused_items"] if x["kind"] == "video"}
    assert reused_b_vids == {exp_env["shot2"], exp_env["shot3"]}
    # C: BGM -> zero video/voice/captions redo
    assert by_label["C"]["cascade_redos"] == []
    assert by_label["C"]["bgm_intent"]["filename"] == "chill_warm_pad.mp3"
    assert [p["kind"] for p in by_label["C"]["pending_outputs"]] == ["bgm", "mix", "compose"]
    assert sum(1 for x in by_label["C"]["reused_items"] if x["kind"] == "video") == 3

    # Verify ZERO side effects
    assert await _counts(sf) == counts_before
    assert {k: _sha(v) for k, v in exp_env["files"].items()} == hashes_before
    assert (await client.get(BASE)).json() == {"experiments": []}


@pytest.mark.asyncio
async def test_confirm_create_idempotency_conflict_and_parent_freeze(exp_env):
    client = exp_env["client"]
    sf = exp_env["session_factory"]
    bid, rev, s1 = exp_env["branch_id"], exp_env["revision"], exp_env["shot1"]
    body = _payload(bid, rev, s1)
    pv = (await client.post(BASE + "/preview", json=body)).json()

    # Stale preview_hash -> 409
    bad = await client.post(BASE, json={**body, "request_id": "exp-1", "preview_hash": "0" * 64})
    assert bad.status_code == 409

    # Explicit confirm -> 1 experiment, 4 variants (R/A/B/C), 3 sibling draft branches
    req = {**body, "request_id": "exp-1", "preview_hash": pv["preview_hash"]}
    created = await client.post(BASE, json=req)
    assert created.status_code == 200, created.text
    exp = created.json()
    assert exp["charged_cny"] == 0
    assert [v["label"] for v in exp["variants"]] == ["R", "A", "B", "C"]
    # R keeps parent branch/rev; A/B/C are distinct sibling branches
    draft_bids = {v["branch_id"] for v in exp["variants"] if not v["is_control"]}
    assert len(draft_bids) == 3 and bid not in draft_bids

    # Idempotent replay returns identical experiment
    replay = await client.post(BASE, json=req)
    assert replay.status_code == 200 and replay.json()["id"] == exp["id"]

    # Same request_id with different params -> 409
    diff_req = {**req, "name": "改名冲突"}
    assert (await client.post(BASE, json=diff_req)).status_code == 409

    # Check DB isolation: parent branch still chosen, 0 charges, 0 selection_events, 0 approval_audit
    async with sf() as db:
        parent = await db.get(SceneBranch, bid)
        assert parent.chosen is True and parent.head == 2
        for dbid in draft_bids:
            b = await db.get(SceneBranch, dbid)
            assert b.parent_id == bid and b.parent_revision == 2 and b.chosen is False and b.head == 1
        assert (await db.execute(select(func.count()).select_from(UsageCharge))).scalar_one() == 0
        assert (await db.execute(select(func.count()).select_from(SelectionEvent))).scalar_one() == 0
        assert (await db.execute(select(func.count()).select_from(ApprovalAudit))).scalar_one() == 0
        # C stores bgm intent on branch revision 1 without breaking sg.projection
        c_var = next(v for v in exp["variants"] if v["label"] == "C")
        c_rev = await db.get(SceneRevision, (c_var["branch_id"], 1))
        assert c_rev.snapshot["bgm"]["filename"] == "chill_warm_pad.mp3"
        assert sg.projection(c_rev.snapshot) == c_rev.projection

    # Edit parent branch afterwards -> frozen experiment snapshot MUST NOT change!
    await client.post(
        f"/api/v1/web/projects/P/branches/{bid}/commands",
        json={"request_id": "edit-parent", "revision": 2, "action": "edit", "shot_id": s1, "narration": "父分支后续修改"},
    )
    fetched = (await client.get(f"{BASE}/{exp['id']}")).json()
    assert fetched["baseline"] == exp["baseline"]
    assert fetched["baseline"]["shots"][0]["narration"] == "这只蓝色手冲杯"


@pytest.mark.asyncio
async def test_mid_creation_failure_rolls_back_atomically(exp_env, monkeypatch):
    client = exp_env["client"]
    sf = exp_env["session_factory"]
    body = _payload(exp_env["branch_id"], exp_env["revision"], exp_env["shot1"])
    pv = (await client.post(BASE + "/preview", json=body)).json()
    counts_before = await _counts(sf)

    orig_stage = scene_store._stage_revision
    calls = {"n": 0}

    async def fail_second(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated mid-flight failure")
        return await orig_stage(*args, **kwargs)

    monkeypatch.setattr(scene_store, "_stage_revision", fail_second)
    with pytest.raises(RuntimeError, match="simulated mid-flight failure"):
        await experiments.create(
            "P",
            experiments.CreateExperimentRequest(**body, request_id="exp-atomic", preview_hash=pv["preview_hash"]),
        )
    # Zero ghost branches, zero orphan experiment!
    assert await _counts(sf) == counts_before

    # Retry with the same request_id succeeds cleanly!
    monkeypatch.setattr(scene_store, "_stage_revision", orig_stage)
    res = await client.post(BASE, json={**body, "request_id": "exp-atomic", "preview_hash": pv["preview_hash"]})
    assert res.status_code == 200
    assert len(res.json()["variants"]) == 4


@pytest.mark.asyncio
async def test_cascade_chain_shot_outro_and_whole_scene(exp_env):
    client = exp_env["client"]
    sf = exp_env["session_factory"]
    bid, s1, s2, s3 = exp_env["branch_id"], exp_env["shot1"], exp_env["shot2"], exp_env["shot3"]
    scene1_id = exp_env["scene1_id"]

    # Helper to append a test revision with a custom snapshot directly for cascade geometry verification
    async def add_rev(req_id: str, mutate):
        async with sf() as db:
            branch = await db.get(SceneBranch, bid)
            cur = await db.get(SceneRevision, (bid, branch.head))
            doc = deepcopy(cur.snapshot)
            mutate(doc)
            rev, _ = await scene_store._stage_revision(
                db, branch, scene_store.CreateBranch(request_id=req_id), doc, "test_fixture"
            )
            await db.commit()
            return rev.revision

    # Case 1: Shot 2 chained from Shot 1 tail
    r_chain2 = await add_rev(
        "chain-shot2",
        lambda d: (
            d["shots"][s2].update(source={"shot": s1}),
            d["shots"][s2]["takes"]["1"].update(
                source={"shot": s1},
                used_source=sg.tail_source(s1, "1", d["shots"][s1]["takes"]["1"]["media"]),
            ),
        ),
    )
    pv1 = (await client.post(BASE + "/preview", json=_payload(bid, r_chain2, s1))).json()
    b1 = next(v for v in pv1["variants"] if v["label"] == "B")
    assert any(c.get("shot_id") == s2 and c["reason"] == "chain_tail_dependency" for c in b1["cascade_redos"])

    # Case 2: Outro S2 (shot 3) chained from Scene 1 tail (shot 2)
    r_outro = await add_rev(
        "chain-outro",
        lambda d: (
            d["shots"][s3].update(source={"shot": s2}),
            d["shots"][s3]["takes"]["1"].update(
                source={"shot": s2},
                used_source=sg.tail_source(s2, "1", d["shots"][s2]["takes"]["1"]["media"]),
            ),
        ),
    )
    pv2 = (await client.post(BASE + "/preview", json=_payload(bid, r_outro, s1))).json()
    b2 = next(v for v in pv2["variants"] if v["label"] == "B")
    cascade_nodes = {c["node"] for c in b2["cascade_redos"]}
    assert f"shot:{s2}" in cascade_nodes and f"shot:{s3}" in cascade_nodes

    # Case 3: Scene 1 as whole_scene single file -> full redo & estimated_boundaries=True
    whole_file = exp_env["output_dir"] / "P" / "whole_s1.mp4"
    whole_file.write_bytes(b"whole-scene-8s")
    async with sf() as db:
        db.add(WebAsset(id="WHOLE1", project_id="P", rel_path="P/whole_s1.mp4", kind="video"))
        await db.commit()
    r_whole = await add_rev(
        "whole-s1",
        lambda d: (
            d["shots"][s2].update(source={"shot": s1}),
            d["scenes"][0].update(
                whole=sg.whole_version(
                    d,
                    d["scenes"][0],
                    {"asset_id": "WHOLE1", "sha256": _sha(whole_file), "tail": hashlib.sha256(b"tail").hexdigest()},
                    render_id="w1",
                    input_hash="h1",
                    source_revision=r_outro,
                    model="offline-kling3",
                    parameters={"audio": "off"},
                    latest={},
                )
            ),
            d["shots"][s3]["takes"]["1"].update(
                source={"shot": s2},
                used_source=d["scenes"][0]["whole"]["tail"],
            ),
            d.update(cut=sg.cut_inputs(d)),
        ),
    )
    pv3 = (await client.post(BASE + "/preview", json=_payload(bid, r_whole, s1))).json()
    b3 = next(v for v in pv3["variants"] if v["label"] == "B")
    whole_redo = [c for c in b3["cascade_redos"] if c["reason"] == "whole_scene_full_redo"]
    assert len(whole_redo) == 1
    assert whole_redo[0]["scene_id"] == scene1_id
    assert whole_redo[0]["estimated_boundaries"] is True
    assert set(whole_redo[0]["affected_shots"]) == {s1, s2}


@pytest.mark.asyncio
async def test_validation_errors_switches_and_access_control(exp_env, monkeypatch):
    client = exp_env["client"]
    sf = exp_env["session_factory"]
    bid, rev, s1 = exp_env["branch_id"], exp_env["revision"], exp_env["shot1"]

    # Reverted / identical to R -> 422
    same_hook = _payload(bid, rev, s1, variants=_variants(s1, narration="这只蓝色手冲杯"))
    assert (await client.post(BASE + "/preview", json=same_hook)).status_code == 422

    # Duplicate variants -> 422
    dup = _payload(
        bid,
        rev,
        s1,
        variants=[
            {"label": "A", "factor": "hook", "shot_id": s1, "narration": "新钩子一"},
            {"label": "B", "factor": "hook", "shot_id": s1, "narration": "新钩子一"},
            {"label": "C", "factor": "bgm", "bgm": {"filename": "chill_warm_pad.mp3"}},
        ],
    )
    assert (await client.post(BASE + "/preview", json=dup)).status_code == 422

    # Narration timeout -> 422
    long_narr = _payload(bid, rev, s1, variants=_variants(s1, narration="一" * 80))
    assert (await client.post(BASE + "/preview", json=long_narr)).status_code == 422

    # Invalid shot id -> 422
    assert (await client.post(BASE + "/preview", json=_payload(bid, rev, "badshot"))).status_code == 422

    # Out-of-bounds / traversal BGM -> 422
    assert (
        await client.post(
            BASE + "/preview",
            json=_payload(
                bid,
                rev,
                s1,
                variants=[
                    _variants(s1)[0],
                    _variants(s1)[1],
                    {"label": "C", "factor": "bgm", "bgm": {"filename": "chill_warm_pad.mp3", "in_sec": 35.0}},
                ],
            ),
        )
    ).status_code == 422
    assert (
        await client.post(
            BASE + "/preview",
            json=_payload(
                bid,
                rev,
                s1,
                variants=[
                    _variants(s1)[0],
                    _variants(s1)[1],
                    {"label": "C", "factor": "bgm", "bgm": {"filename": "../secret.mp3"}},
                ],
            ),
        )
    ).status_code == 422

    # Forbidden extra field (workspace_id) -> 422
    assert (await client.post(BASE + "/preview", json={**_payload(bid, rev, s1), "workspace_id": "other"})).status_code == 422

    # Busy branch (queued/pending order) -> 409
    async with sf() as db:
        db.add(
            SceneOrder(
                id="ORD_BUSY",
                workspace_id="default",
                project_id="P",
                branch_id=bid,
                revision=rev,
                request_id="req-busy",
                request_hash="e" * 64,
                status="pending",
                quote={"mode": "compose", "offline": True},
                actions=[],
                outcome={},
            )
        )
        await db.commit()
    assert (await client.post(BASE + "/preview", json=_payload(bid, rev, s1))).status_code == 409
    async with sf() as db:
        o = await db.get(SceneOrder, "ORD_BUSY")
        o.status = "cancelled"
        await db.commit()

    # Cross-project -> 404
    assert (await client.post("/api/v1/web/projects/Q/experiments/preview", json=_payload(bid, rev, s1))).status_code == 404

    # Cross-workspace -> 404
    async def outsider(*args, **kwargs):
        return Principal("other")

    monkeypatch.setattr(web_api, "_check_web_token", outsider)
    assert (await client.get(BASE)).status_code == 404
    assert (await client.post(BASE + "/preview", json=_payload(bid, rev, s1))).status_code == 404

    # Feature flag disabled -> 404
    monkeypatch.setattr(get_settings(), "experiment_workspaces", "")
    assert (await client.get(BASE + "/options")).status_code == 404


@pytest.mark.asyncio
async def test_legacy_untraced_frame_identity_and_product_price_vs_image(exp_env, monkeypatch):
    client = exp_env["client"]
    sf = exp_env["session_factory"]
    bid, rev, s1 = exp_env["branch_id"], exp_env["revision"], exp_env["shot1"]

    # 1. Remove compose + take orders -> legacy untraced baseline marks unknowns explicitly (no draft narration leak!)
    async with sf() as db:
        for oid in ("ORD_COMPOSE", "ORD_SHOT1"):
            row = await db.get(SceneOrder, oid)
            await db.delete(row)
        await db.commit()
    pv = (await client.post(BASE + "/preview", json=_payload(bid, rev, s1))).json()
    assert pv["baseline"]["source_revision"] is None
    assert pv["baseline"]["final"]["transition"] is None
    assert pv["baseline"]["has_unknowns"] is True
    shot1_frozen = next(sh for sh in pv["baseline"]["shots"] if sh["shot_id"] == s1)
    assert shot1_frozen["narration"] is None
    assert "narration" in shot1_frozen["unknown_fields"]
    a_var = next(v for v in pv["variants"] if v["label"] == "A")
    assert a_var["intentional_changes"][0]["before"] is None
    assert a_var["intentional_changes"][0]["before_provenance"] == "unknown"

    # 2. Same image bytes under a DIFFERENT asset ID produce identical source_identity sha256!
    dup_path = exp_env["output_dir"] / "P" / "f1_copy.png"
    dup_path.write_bytes(exp_env["files"]["f1"].read_bytes())
    assert _sha(dup_path) == _sha(exp_env["files"]["f1"])
    async with sf() as db:
        branch = await db.get(SceneBranch, bid)
        cur = await db.get(SceneRevision, (bid, branch.head))
        doc = deepcopy(cur.snapshot)
        sha_f1 = _sha(exp_env["files"]["f1"])
        doc["shots"][s1]["frames"]["F1_COPY"] = {"asset_id": "F1_COPY", "sha256": sha_f1, "number": 2}
        doc["shots"][s1]["source"] = {"frame": "F1_COPY"}
        doc["shots"][s1]["takes"]["1"]["source"] = {"frame": "F1_COPY"}
        doc["shots"][s1]["takes"]["1"]["used_source"] = {"frame": {"asset_id": "F1_COPY", "sha256": sha_f1, "number": 2}}
        db.add(WebAsset(id="F1_COPY", project_id="P", rel_path="P/f1_copy.png", kind="image"))
        rev_copy, _ = await scene_store._stage_revision(
            db, branch, scene_store.CreateBranch(request_id="same-bytes-id"), doc, "frame_copy"
        )
        await db.commit()
    pv_copy = (await client.post(BASE + "/preview", json=_payload(bid, rev_copy.revision, s1))).json()
    id_orig = next(sh for sh in pv["baseline"]["shots"] if sh["shot_id"] == s1)["source_identity"]
    id_copy = next(sh for sh in pv_copy["baseline"]["shots"] if sh["shot_id"] == s1)["source_identity"]
    assert id_orig == id_copy and id_orig["kind"] == "frame"

    # 3. Price-only product change keeps subject version & preview_hash unchanged; image change invalidates -> 409!
    img_bytes = io.BytesIO()
    Image.new("RGB", (32, 32), "#2563eb").save(img_bytes, format="PNG")
    product = ecom_library.create_product(
        {"title": "蓝色手冲杯", "details": "釉面蓝", "price": "99"},
        [("cup.png", img_bytes.getvalue())],
    )
    snap = subjects.snapshots([product["id"]])[0]
    async with sf() as db:
        branch = await db.get(SceneBranch, bid)
        cur = await db.get(SceneRevision, (bid, branch.head))
        doc = deepcopy(cur.snapshot)
        doc["subjects"][product["id"]] = snap["version"]
        doc["shots"][s1]["refs"] = [product["id"]]
        doc["shots"][s1]["takes"]["1"]["subjects"] = {product["id"]: snap["version"]}
        rev_prod, _ = await scene_store._stage_revision(
            db, branch, scene_store.CreateBranch(request_id="add-prod"), doc, "prod"
        )
        await db.commit()

    body_p = _payload(bid, rev_prod.revision, s1)
    pv_p1 = (await client.post(BASE + "/preview", json=body_p)).json()
    # Change ONLY price -> preview_hash MUST stay identical!
    ecom_library.update_product(product["id"], {"price": "199"})
    pv_p2 = (await client.post(BASE + "/preview", json=body_p)).json()
    assert pv_p2["preview_hash"] == pv_p1["preview_hash"]
    # Change product image -> stale preview_hash MUST return 409!
    img_bytes2 = io.BytesIO()
    Image.new("RGB", (32, 32), "#dc2626").save(img_bytes2, format="PNG")
    ecom_library.update_product(product["id"], {"price": "199"}, images=[("cup2.png", img_bytes2.getvalue())])
    stale_res = await client.post(BASE, json={**body_p, "request_id": "exp-stale-img", "preview_hash": pv_p1["preview_hash"]})
    assert stale_res.status_code == 409


@pytest.mark.asyncio
async def test_ownership_audit_and_legacy_duplicate_title_boundary(exp_env):
    sf = exp_env["session_factory"]
    async with sf() as db:
        # 5e adopted cut with NO VideoRecord row
        db.add(
            SceneBranchEvent(
                workspace_id="default",
                project_id="P",
                branch_id=exp_env["branch_id"],
                revision=exp_env["revision"],
                actor="tester",
                action="choose",
                request_id="choose-1",
                request_hash="f" * 64,
                details={"name": "基线", "final": {"asset_id": "FINAL"}},
            )
        )
        # 3 identically-titled legacy VideoRecord rows with NO WebProject.last_video_id link
        for vid in ("CUPA", "CUPB", "CUPC"):
            db.add(VideoRecord(id=vid, title="蓝色手冲杯同款测评", theme="手冲杯", source="manual"))
        await db.commit()

        audit = await build_ownership_audit(db)
        assert audit["read_only"] is True
        assert audit["auto_backfill"] is False
        assert audit["experiment_import_closed_before_6d"] is True
        assert audit["summary"]["video_records_unassigned"] == 3
        assert audit["summary"]["studio_adopted_without_video_record"] == 1
        assert len(audit["legacy_scope_audit"]) >= 7

    # Reproduce the exact legacy duplicate-title cross-match bug (preview only, no confirm write!)
    csv1 = "视频编号,作品ID,作品名称,播放量,完播率\nCUPA,ITEM1,蓝色手冲杯同款测评,1000,30%\nCUPB,ITEM2,蓝色手冲杯同款测评,2000,35%\nCUPC,ITEM3,蓝色手冲杯同款测评,3000,40%\n".encode()
    rep1 = await import_metrics_export(csv1, "douyin.csv", platform="douyin", dry_run=False, session_factory=sf)
    assert rep1.imported == 3
    rep_dup = await import_metrics_export(csv1, "douyin.csv", platform="douyin", dry_run=False, session_factory=sf)
    assert rep_dup.imported == 0

    csv_b = "视频编号,作品ID,作品名称,播放量,完播率\nCUPB,ITEM2,蓝色手冲杯同款测评,2500,38%\n".encode()
    rep_b = await import_metrics_export(csv_b, "douyin.csv", platform="douyin", dry_run=False, session_factory=sf)
    assert rep_b.imported == 1

    # 6d: the legacy title-only fallback must not assign three separate works to CUPB.
    csv_no_id = "作品ID,作品名称,播放量,完播率\nITEM1,蓝色手冲杯同款测评,1100,31%\nITEM2,蓝色手冲杯同款测评,2600,39%\nITEM3,蓝色手冲杯同款测评,3100,41%\n".encode()
    preview_bug = await import_metrics_export(csv_no_id, "douyin.csv", platform="douyin", dry_run=True, session_factory=sf)
    assert preview_bug.dry_run is True
    assert not preview_bug.plan.to_insert
    assert len(preview_bug.plan.ambiguous) == 3
    assert all(set(candidates) == {"CUPA","CUPB","CUPC"} for _, candidates in preview_bug.plan.ambiguous)
    # Confirm nothing written from risky preview (still exactly 4 snapshots)
    async with sf() as db:
        assert (await db.execute(select(func.count()).select_from(VideoMetric))).scalar_one() == 4
