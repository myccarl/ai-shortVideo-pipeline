"""Stage 5e end-to-end acceptance: Blue pour-over cup, A/B compare, negative matrix & 4b/4d isolation."""

from __future__ import annotations

import subprocess
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from PIL import Image
from sqlalchemy import select

from api import web_api
from config.settings import get_settings
from db.models import (
    ApprovalAudit,
    ConversationState,
    SceneComparison,
    SceneOrder,
    SelectionEvent,
    UsageCharge,
    WebAsset,
    WebProject,
    Workspace,
)
from services.accounts import context, usage
from services.generation import (
    graph,
    scene_budget as budget,
    scene_compare,
    scene_composition as comp,
    scene_render as render,
    scene_store as store,
    scene_studio as studio,
    subjects,
)
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio

PID = "CUP5E"
ROOT = f"/api/v1/web/projects/{PID}"
ALL_PASS = {item["key"]: "pass" for item in scene_compare.CHECKLIST_ITEMS}


def _make_video(path: Path, seconds: int, color: str) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s=720x1280:r=24:d={seconds}",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
        timeout=60,
    )


@pytest_asyncio.fixture
async def cup_env(web_env, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "scene_graph_workspaces", "default")
    monkeypatch.setattr(cfg, "scene_studio_workspaces", "default")
    monkeypatch.setattr(cfg, "scene_render_workspaces", "default")
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setattr(cfg, "project_budget_cny", 200.0)
    monkeypatch.setattr(subjects, "latest_versions", lambda _: {"cup-blue": "v1"})

    out = web_env["output_dir"]
    pdir = out / PID
    pdir.mkdir(parents=True, exist_ok=True)
    frame_path = pdir / "s1_frame.png"
    Image.new("RGB", (720, 1280), "#2563eb").save(frame_path)
    s1_a_path = pdir / "s1_1.mp4"
    s1_b_path = pdir / "s1_2.mp4"
    s2_path = pdir / "s2_end.mp4"
    _make_video(s1_a_path, 4, "#1d4ed8")
    _make_video(s1_b_path, 4, "#3b82f6")
    _make_video(s2_path, 4, "#0f172a")

    async with web_env["session_factory"]() as db:
        ws = await db.get(Workspace, "default")
        if ws:
            ws.monthly_budget_cny = 500.0
        db.add(WebProject(id=PID, conversation_id=PID, workspace_id="default", status="completed", title="蓝色手冲杯"))
        db.add(WebProject(id="LEGACY", conversation_id="LEGACY", workspace_id="default", status="completed", title="旧成片"))
        db.add(WebProject(id="OTHERWS", conversation_id="OTHERWS", workspace_id="other", status="completed", title="跨工作区"))
        await db.flush()

        for aid, rel, kind, mime in (
            ("f-cup", f"{PID}/s1_frame.png", "image", "image/png"),
            ("v-s1-1", f"{PID}/s1_1.mp4", "video", "video/mp4"),
            ("v-s1-2", f"{PID}/s1_2.mp4", "video", "video/mp4"),
            ("v-s2", f"{PID}/s2_end.mp4", "video", "video/mp4"),
        ):
            db.add(WebAsset(id=aid, project_id=PID, rel_path=rel, kind=kind, mime_type=mime, title=aid))

        clips = [
            {
                "clip_no": 1,
                "scene_id": "S1",
                "location": "bar",
                "scene_summary": "推近蓝色手冲杯，展示杯身釉面",
                "narration_segment": "这只蓝色手冲杯",
                "duration_sec": 4,
                "character_key": "none",
                "subject_refs": ["cup-blue"],
                "current_version": 1,
                "frame_options": [{"n": 1, "path": str(frame_path)}],
                "versions": [
                    {
                        "n": 1,
                        "path": str(s1_a_path),
                        "first_frame_source": "picked",
                        "visual": {"frame_pick": 1},
                        "subject_versions": {"cup-blue": "v1"},
                        "script": graph.script_version({"scene_summary": "推近蓝色手冲杯，展示杯身釉面"}),
                        "model": "seed-mock",
                    }
                ],
            },
            {
                "clip_no": 2,
                "scene_id": "S1",
                "location": "bar",
                "scene_summary": "俯拍热水注入蓝色手冲杯",
                "narration_segment": "细水流稳定萃取",
                "duration_sec": 4,
                "character_key": "none",
                "subject_refs": ["cup-blue"],
                "current_version": 1,
                "frame_options": [],
                "versions": [
                    {
                        "n": 1,
                        "path": str(s1_b_path),
                        "first_frame_source": "chain",
                        "chained_from": 1,
                        "subject_versions": {"cup-blue": "v1"},
                        "script": graph.script_version({"scene_summary": "俯拍热水注入蓝色手冲杯"}),
                        "model": "seed-mock",
                    }
                ],
            },
            {
                "clip_no": 3,
                "scene_id": "S2",
                "location": "table",
                "scene_summary": "蓝色手冲杯成品定格收尾",
                "narration_segment": "每天一杯好咖啡",
                "duration_sec": 4,
                "character_key": "none",
                "subject_refs": ["cup-blue"],
                "current_version": 1,
                "frame_options": [{"n": 1, "path": str(frame_path)}],
                "versions": [
                    {
                        "n": 1,
                        "path": str(s2_path),
                        "first_frame_source": "picked",
                        "visual": {"frame_pick": 1},
                        "subject_versions": {"cup-blue": "v1"},
                        "script": graph.script_version({"scene_summary": "蓝色手冲杯成品定格收尾"}),
                        "model": "seed-mock",
                    }
                ],
            },
        ]
        review = {
            "enriched_clips": clips,
            "subjects": [{"id": "cup-blue", "kind": "product", "title": "蓝色手冲杯", "appearance": "蓝色釉面", "version": "v1"}],
            "voice_key": "zh-mock",
        }
        db.add(ConversationState(conversation_id=PID, payload={"completed_review": review}))
        db.add(
            ConversationState(
                conversation_id="LEGACY",
                payload={"completed_review": {"enriched_clips": [{"clip_no": 1, "scene_summary": "old", "versions": []}]}, "last_video_path": str(s2_path)},
            )
        )
        await db.commit()
    return web_env


async def _post(client, url: str, status: int = 200, **body):
    payload = body if url.endswith("/quote") else {"request_id": uuid4().hex, **body}
    res = await client.post(url, json=payload)
    assert res.status_code == status, f"{url} -> {res.status_code}: {res.text[:400]}"
    return res.json()


async def _run_order(client, bid: str, q: dict, compose: bool = False) -> dict:
    path = f"{ROOT}/branches/{bid}" + ("/compose" if compose else "/renders")
    row, ticket = await budget.reserve(
        PID,
        bid,
        budget.Confirm(
            revision=q["revision"],
            scope=q["scope"],
            transition=q["transition"],
            scene_id=q["scene_id"],
            mode=q["mode"],
            request_id=uuid4().hex,
            quote_id=q["quote_id"],
            input_hash=q["input_hash"],
            version=q["version"],
            maximum_cny=q["total_cny"],
        ),
    )
    await render.run(row, ticket)
    return await budget.get(PID, row.id)


async def _setup_blue_cup_ab(client, monkeypatch):
    # Count real render calls for per-shot vs whole-scene
    calls = {"per_shot_video": 0, "whole_scene_video": 0}
    orig_submit = render.submit

    def spy_submit(row, action, contract, frame):
        if action["kind"] == "video":
            if row.quote["mode"] == "whole_scene":
                calls["whole_scene_video"] += 1
            else:
                calls["per_shot_video"] += 1
        return orig_submit(row, action, contract, frame)

    monkeypatch.setattr(render, "submit", spy_submit)

    # 1. Baseline & merge shot 1+2 into S1; keep shot 3 as independent S2
    base = await _post(client, f"{ROOT}/branches")
    bid0 = base["branch_id"]
    s1a, s1b, s2 = base["scenes"]
    merged = await _post(
        client, f"{ROOT}/branches/{bid0}/commands", revision=1, action="merge", scene_id=s1a["id"], source_id=s1b["id"]
    )
    sid1 = merged["scenes"][0]["id"]
    sid2 = merged["scenes"][1]["id"]
    assert merged["charged_cny"] == 0

    # 2. Fork A (per_shot) and B (whole_scene) from same baseline rev 2
    branch_a = await _post(client, f"{ROOT}/branches", parent_id=bid0, revision=2, name="方案A-逐镜")
    branch_b = await _post(client, f"{ROOT}/branches", parent_id=bid0, revision=2, name="方案B-整场")
    aid, bid = branch_a["branch_id"], branch_b["branch_id"]

    # 3. Quote both paths on A; confirming ONLY A must NOT start B
    qa = (await _post(client, f"{ROOT}/branches/{aid}/scenes/{sid1}/quote", revision=1, scope="new"))["per_shot"]
    order_a = await _run_order(client, aid, qa)
    assert order_a["status"] == "completed"
    assert calls == {"per_shot_video": 2, "whole_scene_video": 0}
    assert (await client.get(f"{ROOT}/branches/{bid}/renders")).json()["orders"] == []

    await _post(client, f"{ROOT}/branches/{aid}/select", revision=1, order_id=order_a["order_id"])
    # Compose A (reuses independent S2, no S2 video call!)
    qca = (await _post(client, f"{ROOT}/branches/{aid}/compose/quote", revision=2, scope="refresh"))["compose"]
    order_ca = await _run_order(client, aid, qca, compose=True)
    assert order_ca["status"] == "completed"
    await _post(client, f"{ROOT}/branches/{aid}/select", revision=2, order_id=order_ca["order_id"])

    # 4. Quote & run B whole_scene (ONE 8s task!)
    qb = (await _post(client, f"{ROOT}/branches/{bid}/scenes/{sid1}/quote", revision=1, scope="new"))["whole_scene"]
    order_b = await _run_order(client, bid, qb)
    assert order_b["status"] == "completed"
    assert calls == {"per_shot_video": 2, "whole_scene_video": 1}

    await _post(client, f"{ROOT}/branches/{bid}/select", revision=1, order_id=order_b["order_id"])
    qcb = (await _post(client, f"{ROOT}/branches/{bid}/compose/quote", revision=2, scope="refresh"))["compose"]
    order_cb = await _run_order(client, bid, qcb, compose=True)
    assert order_cb["status"] == "completed"
    await _post(client, f"{ROOT}/branches/{bid}/select", revision=2, order_id=order_cb["order_id"])

    return dict(
        base=bid0,
        aid=aid,
        bid=bid,
        sid1=sid1,
        sid2=sid2,
        calls=calls,
        order_a=order_a,
        order_b=order_b,
        order_ca=order_ca,
        order_cb=order_cb,
    )


async def test_blue_cup_ab_compare_decision_isolation_and_free_switch(cup_env, monkeypatch):
    client = cup_env["client"]
    ctx = await _setup_blue_cup_ab(client, monkeypatch)
    aid, bid, sid1, sid2 = ctx["aid"], ctx["bid"], ctx["sid1"], ctx["sid2"]

    # Scene-level A/B read (strictly read-only)
    before_spend = (await usage.summary())["spent_cny"]
    res_s = await client.get(
        f"{ROOT}/comparisons",
        params={"scope": "scene", "scene_id": sid1, "left_branch_id": aid, "right_branch_id": bid},
    )
    assert res_s.status_code == 200, res_s.text
    s_data = res_s.json()
    sc = s_data["comparison"]
    assert sc["left"]["mode"] == "per_shot"
    assert sc["right"]["mode"] == "whole_scene"
    assert sc["left"]["measured_seconds"] == pytest.approx(8.0, abs=0.15)
    assert sc["right"]["measured_seconds"] == pytest.approx(8.0, abs=0.15)
    assert sc["left"]["boundaries_verified"] is True
    assert sc["right"]["boundaries_verified"] is False
    assert sc["right"]["estimated_boundaries"] is True
    assert all(seg["estimated"] for seg in sc["right"]["segments"])
    assert sc["left"]["costs"]["cost_basis"] == "simulated"
    assert sc["left"]["costs"]["measured_coverage"] == 0.0
    assert sc["left"]["costs"]["simulated_coverage"] == 1.0
    assert sc["right"]["costs"]["paid_cny"] == ctx["order_b"]["settled_cny"]
    assert sc["diff"]["cross_mode"] is True
    assert sc["diff"]["excluded_from_4b"] is True
    assert sc["diff"]["auto_approval_eligible"] is False
    assert (await usage.summary())["spent_cny"] == before_spend

    # Final-cut A/B read (12s vs 12s, S2 reused!)
    res_f = await client.get(
        f"{ROOT}/comparisons",
        params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid},
    )
    assert res_f.status_code == 200
    fc = res_f.json()["comparison"]
    assert fc["left"]["measured_seconds"] == pytest.approx(12.0, abs=0.15)
    assert fc["right"]["measured_seconds"] == pytest.approx(12.0, abs=0.15)
    assert fc["right"]["estimated_boundaries"] is True
    assert fc["left"]["estimated_boundaries"] is False

    # Reading created NO comparison decisions, NO 4b events, NO 4d audit
    async with cup_env["session_factory"]() as db:
        assert (await db.execute(select(SceneComparison))).scalars().all() == []
        assert (await db.execute(select(SelectionEvent))).scalars().all() == []
        assert (await db.execute(select(ApprovalAudit))).scalars().all() == []

    # Swap left/right produces a different presentation_id
    swapped = (
        await client.get(
            f"{ROOT}/comparisons",
            params={"scope": "final", "left_branch_id": bid, "right_branch_id": aid},
        )
    ).json()["comparison"]
    assert swapped["presentation_id"] != fc["presentation_id"]
    assert swapped["display_order"][0]["branch_id"] == bid

    # Record decision validations: neither/issue requires note
    await _post(
        client,
        f"{ROOT}/comparisons/decisions",
        status=422,
        presentation_id=fc["presentation_id"],
        comparison_hash=fc["comparison_hash"],
        scope="final",
        left_branch_id=aid,
        left_revision=3,
        right_branch_id=bid,
        right_revision=3,
        choice="neither",
        checklist=ALL_PASS,
        note="",
    )
    # Tampered hash rejected
    await _post(
        client,
        f"{ROOT}/comparisons/decisions",
        status=409,
        presentation_id=fc["presentation_id"],
        comparison_hash="0" * 64,
        scope="final",
        left_branch_id=aid,
        left_revision=3,
        right_branch_id=bid,
        right_revision=3,
        choice="right",
        checklist=ALL_PASS,
        note="ok",
    )
    # Forged asset IDs rejected
    await _post(
        client,
        f"{ROOT}/comparisons/decisions",
        status=409,
        presentation_id=fc["presentation_id"],
        comparison_hash=fc["comparison_hash"],
        scope="final",
        left_branch_id=aid,
        left_revision=3,
        right_branch_id=bid,
        right_revision=3,
        choice="right",
        checklist=ALL_PASS,
        left_asset_ids=["forged-id"],
    )
    # Stale head rejected
    await _post(
        client,
        f"{ROOT}/comparisons/decisions",
        status=409,
        presentation_id=fc["presentation_id"],
        comparison_hash=fc["comparison_hash"],
        scope="final",
        left_branch_id=aid,
        left_revision=3,
        right_branch_id=bid,
        right_revision=3,
        choice="right",
        checklist=ALL_PASS,
        expected_left_head=1,
    )

    # Save valid decision + replay idempotency
    req_body = dict(
        request_id="dec-final-1",
        presentation_id=fc["presentation_id"],
        comparison_hash=fc["comparison_hash"],
        scope="final",
        left_branch_id=aid,
        left_revision=3,
        right_branch_id=bid,
        right_revision=3,
        choice="right",
        checklist=ALL_PASS,
        note="整场连贯性满足预期，人工采用 B",
        expected_left_head=3,
        expected_right_head=3,
        left_asset_ids=fc["left"]["asset_ids"],
        right_asset_ids=fc["right"]["asset_ids"],
    )
    dec1 = await _post(client, f"{ROOT}/comparisons/decisions", **req_body)
    dec2 = await _post(client, f"{ROOT}/comparisons/decisions", **req_body)
    assert dec1["id"] == dec2["id"] and dec2["replayed"] is True and dec1["charged_cny"] == 0
    await _post(client, f"{ROOT}/comparisons/decisions", status=409, **{**req_body, "choice": "left"})

    # 4b & 4d remain completely clean!
    async with cup_env["session_factory"]() as db:
        assert len((await db.execute(select(SceneComparison))).scalars().all()) == 1
        assert (await db.execute(select(SelectionEvent))).scalars().all() == []
        assert (await db.execute(select(ApprovalAudit))).scalars().all() == []

    # Free switch to B then back to A (zero extra charge!)
    idx_b = next(b for b in (await client.get(f"{ROOT}/studio")).json()["branches"] if b["id"] == bid)
    await _post(client, f"{ROOT}/branches/{bid}/lifecycle", action="choose", revision=idx_b["head"], meta_version=idx_b["meta_version"])
    idx_a = next(b for b in (await client.get(f"{ROOT}/studio")).json()["branches"] if b["id"] == aid)
    await _post(client, f"{ROOT}/branches/{aid}/lifecycle", action="choose", revision=idx_a["head"], meta_version=idx_a["meta_version"])
    assert (await usage.summary())["spent_cny"] == before_spend

    # Edit B's pouring shot -> ONLY B's S1 & final stale; A and independent S2 untouched
    b_graph = (await client.get(f"{ROOT}/branches/{bid}/graph")).json()
    pour_id = b_graph["scenes"][0]["members"][1]
    original_visual = b_graph["shots"][pour_id]["visual"]
    edited = await _post(
        client, f"{ROOT}/branches/{bid}/commands", revision=3, action="edit", shot_id=pour_id, visual="改写：快速倾倒热水"
    )
    assert set(edited["planned"]) == {"scene:" + sid1, "final"}
    a_graph = (await client.get(f"{ROOT}/branches/{aid}/graph")).json()
    assert a_graph["ready"] is True and not a_graph["planned"]

    # Narration-only edit on A does NOT stale shot video
    a_s2_shot = a_graph["scenes"][1]["members"][0]
    nar_edit = await _post(
        client, f"{ROOT}/branches/{aid}/commands", revision=3, action="edit", shot_id=a_s2_shot, narration="新旁白：风味更佳"
    )
    assert "shot:" + a_s2_shot not in nar_edit["planned"]
    assert "final" in nar_edit["planned"]

    # Revert B visual -> recovers ready with zero cost
    reverted = await _post(
        client, f"{ROOT}/branches/{bid}/commands", revision=4, action="edit", shot_id=pour_id, visual=original_visual
    )
    assert reverted["ready"] is True and not reverted["planned"]
    assert (await usage.summary())["spent_cny"] == before_spend

    # Variant: S2 chains S1's tail frame -> editing B's S1 puts S2 into planned dependencies!
    link_req = "link-s1-s2-variant"
    preview_res = await _post(
        client,
        f"{ROOT}/branches/{bid}/studio/preview",
        request_id=link_req,
        revision=5,
        action="connect",
        port="scene_tail",
        source=sid1,
        target=b_graph["scenes"][1]["members"][0],
    )
    await _post(
        client,
        f"{ROOT}/branches/{bid}/studio",
        request_id=link_req,
        revision=5,
        action="connect",
        port="scene_tail",
        source=sid1,
        target=b_graph["scenes"][1]["members"][0],
        preview_hash=preview_res["preview_hash"],
    )
    chained_edit = await _post(
        client, f"{ROOT}/branches/{bid}/commands", revision=6, action="edit", shot_id=pour_id, visual="再次修改注水"
    )
    assert "shot:" + b_graph["scenes"][1]["members"][0] in chained_edit["planned"]
    assert "final" in chained_edit["planned"]


async def test_unequal_duration_and_unverified_cost_never_zero(cup_env, monkeypatch):
    client = cup_env["client"]
    ctx = await _setup_blue_cup_ab(client, monkeypatch)
    aid, bid, sid2 = ctx["aid"], ctx["bid"], ctx["sid2"]

    # Exclude S2 on B and re-compose -> 8s final vs A's 12s final
    disc_req = "disc-s2-unequal"
    prev = await _post(
        client, f"{ROOT}/branches/{bid}/studio/preview", request_id=disc_req, revision=3, action="disconnect", port="output", source=sid2, target="final"
    )
    await _post(
        client,
        f"{ROOT}/branches/{bid}/studio",
        request_id=disc_req,
        revision=3,
        action="disconnect",
        port="output",
        source=sid2,
        target="final",
        preview_hash=prev["preview_hash"],
    )
    qc8 = (await _post(client, f"{ROOT}/branches/{bid}/compose/quote", revision=4, scope="refresh"))["compose"]
    o8 = await _run_order(client, bid, qc8, compose=True)
    assert o8["status"] == "completed"
    await _post(client, f"{ROOT}/branches/{bid}/select", revision=4, order_id=o8["order_id"])

    comp_data = (
        await client.get(
            f"{ROOT}/comparisons", params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid}
        )
    ).json()["comparison"]
    assert comp_data["left"]["measured_seconds"] == pytest.approx(12.0, abs=0.15)
    assert comp_data["right"]["measured_seconds"] == pytest.approx(8.0, abs=0.15)
    assert comp_data["diff"]["duration_diff_sec"] == pytest.approx(-4.0, abs=0.15)

    # Inject an unverified order on B -> must NOT display unverified cost as 0!
    async with cup_env["session_factory"]() as db:
        db.add(
            SceneOrder(
                id="unverified-order-5e",
                workspace_id="default",
                project_id=PID,
                branch_id=bid,
                revision=5,
                request_id="unv-req-5e",
                request_hash="a" * 64,
                status="unverified",
                quote={"mode": "whole_scene", "scene_id": ctx["sid1"], "total_cny": 9.99, "offline": False},
                actions=[{"key": "k0", "kind": "video", "step": 0, "state": "unknown", "limit_cny": 9.99}],
                outcome={"billing_status": "unverified", "settled_cny": 0.0, "unverified_cny": 9.99, "released_cny": 0.0},
            )
        )
        await db.commit()

    unv = (
        await client.get(
            f"{ROOT}/comparisons", params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid}
        )
    ).json()["comparison"]
    assert unv["right"]["costs"]["branch_unverified_cny"] == 9.99
    assert any(item["order_id"] == "unverified-order-5e" for item in unv["right"]["costs"]["unverified_items"])


async def test_five_negative_cases_and_switch_off_regression(cup_env, monkeypatch):
    client = cup_env["client"]
    base = await _post(client, f"{ROOT}/branches")
    bid = base["branch_id"]
    s1a, s1b, s2 = base["scenes"]

    # Negative 1: single shot cannot use whole_scene
    q1 = await _post(client, f"{ROOT}/branches/{bid}/scenes/{s2['id']}/quote", revision=1, scope="new")
    assert "unavailable" in q1["whole_scene"] and q1["per_shot"]["quote_id"]

    # Negative 2: exceeding native limit (>15s total / >512 chars) blocks whole_scene
    long_branch = await _post(client, f"{ROOT}/branches", parent_id=bid, revision=1, name="超限分支")
    lid = long_branch["branch_id"]
    merged = await _post(
        client, f"{ROOT}/branches/{lid}/commands", revision=1, action="merge", scene_id=s1a["id"], source_id=s1b["id"]
    )
    sid_big = merged["scenes"][0]["id"]
    await _post(
        client,
        f"{ROOT}/branches/{lid}/commands",
        revision=2,
        action="edit",
        shot_id=s1a["members"][0],
        visual="杯身细节" * 140,  # > 512 chars
    )
    q2 = await _post(client, f"{ROOT}/branches/{lid}/scenes/{sid_big}/quote", revision=3, scope="new")
    assert "unavailable" in q2["whole_scene"]

    # Negative 3: product version changes mid-flight -> blocks confirm with 409
    q_ok = (await _post(client, f"{ROOT}/branches/{bid}/scenes/{s2['id']}/quote", revision=1, scope="new"))["per_shot"]
    monkeypatch.setattr(subjects, "latest_versions", lambda _: {"cup-blue": "v2"})
    stale_view = (await client.get(f"{ROOT}/branches/{bid}/graph")).json()
    assert "subject" in stale_view["planned"].get("shot:" + s2["members"][0], [])
    with pytest.raises(store.Conflict):
        await budget.reserve(
            PID,
            bid,
            budget.Confirm(
                revision=1,
                scope="new",
                transition="cut",
                scene_id=s2["id"],
                mode="per_shot",
                request_id="midflight-subj",
                quote_id=q_ok["quote_id"],
                input_hash=q_ok["input_hash"],
                version=q_ok["version"],
                maximum_cny=q_ok["total_cny"],
            ),
        )
    monkeypatch.setattr(subjects, "latest_versions", lambda _: {"cup-blue": "v1"})

    # Negative 4: workspace policy temporarily closed -> 404 on compare/render, project still readable
    cfg = get_settings()
    monkeypatch.setattr(cfg, "scene_render_workspaces", "")
    assert (await client.post(f"{ROOT}/branches/{bid}/scenes/{s2['id']}/quote", json={"revision": 1})).status_code == 404
    monkeypatch.setattr(cfg, "scene_studio_workspaces", "")
    assert (await client.get(f"{ROOT}/comparisons")).status_code == 404
    monkeypatch.setattr(cfg, "scene_graph_workspaces", "")
    detail = await client.get(ROOT)
    assert detail.status_code == 200
    assert detail.json()["scene_graph_enabled"] is False
    assert detail.json()["scene_studio_enabled"] is False
    assert detail.json()["scene_render_enabled"] is False
    assert detail.json()["studio_selection"] is None

    # Negative 5: legacy project without per-shot snapshot cannot create baseline
    monkeypatch.setattr(cfg, "scene_graph_workspaces", "default")
    monkeypatch.setattr(cfg, "scene_studio_workspaces", "default")
    assert (await client.get("/api/v1/web/projects/LEGACY/branches")).json()["has_snapshot"] is False
    assert (
        await client.post("/api/v1/web/projects/LEGACY/branches", json={"request_id": "bad"})
    ).status_code == 409

    # Cross-project / cross-workspace isolation -> 404
    assert (await client.get("/api/v1/web/projects/OTHERWS/comparisons")).status_code == 404
    assert (
        await client.get(
            "/api/v1/web/projects/LEGACY/comparisons",
            params={"left_branch_id": bid, "right_branch_id": lid},
        )
    ).status_code == 404


# ---------------------------------------------------------------------------
# Regression tests for Codex independent review (issues 1, 2, 3, 4, 7, 8)
# ---------------------------------------------------------------------------


async def test_review_issue1_choose_guards_revision_and_final_asset(cup_env, monkeypatch):
    """Issue 1: Historical revision cannot silently adopt head; stale expected final rejected."""
    client = cup_env["client"]
    ctx = await _setup_blue_cup_ab(client, monkeypatch)
    bid = ctx["bid"]

    # Record initial choice on A rev 3
    idx_a = next(b for b in (await client.get(f"{ROOT}/studio")).json()["branches"] if b["id"] == ctx["aid"])
    await _post(
        client,
        f"{ROOT}/branches/{ctx['aid']}/lifecycle",
        action="choose",
        revision=idx_a["head"],
        meta_version=idx_a["meta_version"],
    )

    # Edit B to rev 4 (invalidates B's final)
    b_graph = (await client.get(f"{ROOT}/branches/{bid}/graph")).json()
    pour_id = b_graph["scenes"][0]["members"][1]
    await _post(client, f"{ROOT}/branches/{bid}/commands", revision=3, action="edit", shot_id=pour_id, visual="修改注水")
    idx_b = next(b for b in (await client.get(f"{ROOT}/studio")).json()["branches"] if b["id"] == bid)
    assert idx_b["head"] == 4

    # Attempting to adopt historical rev 3 must fail 409 (must not adopt head 4)
    await _post(
        client,
        f"{ROOT}/branches/{bid}/lifecycle",
        status=409,
        action="choose",
        revision=3,
        meta_version=idx_b["meta_version"],
    )

    # Attempting to adopt B head 4 with require_valid_final=True or old expected_final_asset_id must fail 409
    b3_final = b_graph["final"]["asset_id"]
    await _post(
        client,
        f"{ROOT}/branches/{bid}/lifecycle",
        status=409,
        action="choose",
        revision=4,
        meta_version=idx_b["meta_version"],
        require_valid_final=True,
        expected_final_asset_id=b3_final,
    )

    # Workbench selection must remain A rev 3 untouched
    studio_idx = (await client.get(f"{ROOT}/studio")).json()
    chosen_branches = [b for b in studio_idx["branches"] if b["chosen"]]
    assert len(chosen_branches) == 1 and chosen_branches[0]["id"] == ctx["aid"]


async def test_review_issue2_and_3_old_cut_provenance_and_stale_select_blocked(cup_env, monkeypatch):
    """Issue 2 & 3: Switching takes / editing text / bumping product does NOT drift old cut's provenance; stale video cannot be selected as current."""
    client = cup_env["client"]
    ctx = await _setup_blue_cup_ab(client, monkeypatch)
    aid, bid = ctx["aid"], ctx["bid"]

    fc0 = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    orig_a_final = fc0["left"]["asset_ids"][0]
    orig_a_known_paid = fc0["left"]["costs"]["known_paid_cny"]
    orig_a_orders = set(fc0["left"]["costs"]["order_ids"])
    orig_b_pour_text = next(s["visual"] for s in fc0["right"]["input_snapshot"]["shots"] if s["clip_no"] == 2)

    # Switch A's shot 2 and shot 1 back to v1 WITHOUT re-composing
    a_g = (await client.get(f"{ROOT}/branches/{aid}/graph")).json()
    shot1, shot2 = a_g["scenes"][0]["members"]
    for idx_rev, target_shot in ((3, shot2), (4, shot1)):
        pv = await _post(
            client, f"{ROOT}/branches/{aid}/studio/preview", request_id=f"sw-{idx_rev}", revision=idx_rev, action="version", target=target_shot, version=1
        )
        await _post(
            client,
            f"{ROOT}/branches/{aid}/studio",
            request_id=f"sw-{idx_rev}",
            revision=idx_rev,
            action="version",
            target=target_shot,
            version=1,
            preview_hash=pv["preview_hash"],
        )

    # Edit B's pouring shot text (rev 4)
    b_g = (await client.get(f"{ROOT}/branches/{bid}/graph")).json()
    pour_id = b_g["scenes"][0]["members"][1]
    await _post(client, f"{ROOT}/branches/{bid}/commands", revision=3, action="edit", shot_id=pour_id, visual="改写后的注水画面")

    # Bump product version v1 -> v2 live
    monkeypatch.setattr(subjects, "latest_versions", lambda _: {"cup-blue": "v2"})

    fc1 = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    # Provenance & orders of the OLD final MP4 must NOT drift!
    assert fc1["left"]["asset_ids"][0] == orig_a_final
    assert fc1["left"]["costs"]["known_paid_cny"] == orig_a_known_paid
    assert set(fc1["left"]["costs"]["order_ids"]) == orig_a_orders
    assert fc1["right"]["input_snapshot"]["subjects"]["cup-blue"] == "v1"
    assert next(s["visual"] for s in fc1["right"]["input_snapshot"]["shots"] if s["clip_no"] == 2) == orig_b_pour_text

    # Issue 3: B rev 4 is playable (old file exists) but NOT selectable for current input!
    assert fc1["right"]["playable"] is True
    assert fc1["right"]["ready"] is False
    assert fc1["right"]["selectable_for_current"] is False
    assert fc1["right"]["stale_for_current"] is True

    # Selecting stale right side must be rejected with 409
    await _post(
        client,
        f"{ROOT}/comparisons/decisions",
        status=409,
        presentation_id=fc1["presentation_id"],
        comparison_hash=fc1["comparison_hash"],
        scope="final",
        left_branch_id=aid,
        left_revision=5,
        right_branch_id=bid,
        right_revision=4,
        choice="right",
        checklist=ALL_PASS,
        note="尝试把旧片冒充新修订选中",
    )

    # Choosing "neither" with note IS allowed (historical commentary)
    dec_neither = await _post(
        client,
        f"{ROOT}/comparisons/decisions",
        presentation_id=fc1["presentation_id"],
        comparison_hash=fc1["comparison_hash"],
        scope="final",
        left_branch_id=aid,
        left_revision=5,
        right_branch_id=bid,
        right_revision=4,
        choice="neither",
        checklist={**ALL_PASS, "shot_coverage": "issue"},
        note="旧片未包含新版注水描述，仅作历史点评",
    )
    assert dec_neither["choice"] == "neither" and dec_neither["historical_review"] is True

    # Restore B text and product version -> B recovers selectable_for_current=True!
    monkeypatch.setattr(subjects, "latest_versions", lambda _: {"cup-blue": "v1"})
    await _post(client, f"{ROOT}/branches/{bid}/commands", revision=4, action="edit", shot_id=pour_id, visual=orig_b_pour_text)
    fc_rec = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    assert fc_rec["right"]["selectable_for_current"] is True

    # Appending an excluded draft scene on B must NOT mark B's valid final cut stale
    ap = await _post(
        client, f"{ROOT}/branches/{bid}/studio/preview", request_id="draft-s3", revision=5, action="append", target=ctx["sid2"], visual="草稿收尾", seconds=4
    )
    await _post(
        client,
        f"{ROOT}/branches/{bid}/studio",
        request_id="draft-s3",
        revision=5,
        action="append",
        target=ctx["sid2"],
        visual="草稿收尾",
        seconds=4,
        preview_hash=ap["preview_hash"],
    )
    fc_draft = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    assert fc_draft["right"]["selectable_for_current"] is True


async def test_review_issue4_unreceipted_reused_s2_and_common_hashes(cup_env, monkeypatch):
    """Issue 4: Legacy S2 without receipt MUST stay in unverified_items; final compares shared component hashes."""
    client = cup_env["client"]
    ctx = await _setup_blue_cup_ab(client, monkeypatch)
    aid, bid = ctx["aid"], ctx["bid"]

    fc = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    for side in (fc["left"], fc["right"]):
        costs = side["costs"]
        # S2 has no SceneOrder receipt, so total cost CANNOT be reported as verified!
        assert costs["total_cost_verified"] is False
        assert costs["cost_basis"] == "unverified"
        assert costs["paid_cny"] is None
        assert costs["known_paid_cny"] is not None and costs["known_paid_cny"] > 0
        assert costs["has_unknown_legacy_cost"] is True
        assert any(u["kind"] == "legacy" for u in costs["unverified_items"])
        assert len(side["reused_items"]) >= 1
    # S2 is genuinely reused across A and B -> must appear in common_asset_hashes!
    assert len(fc["diff"]["common_asset_hashes"]) >= 1
    assert fc["diff"]["cost_diff_cny"] is None


async def test_review_issue7_single_side_split_and_both_missing(cup_env, monkeypatch):
    """Issue 7: Single-side split must not crash with UnboundLocalError; both missing returns 422."""
    client = cup_env["client"]
    ctx = await _setup_blue_cup_ab(client, monkeypatch)
    aid, bid, sid1 = ctx["aid"], ctx["bid"], ctx["sid1"]

    # Split S1 on A only -> creates a new scene ID absent in B
    a_g = (await client.get(f"{ROOT}/branches/{aid}/graph")).json()
    second_shot = a_g["scenes"][0]["members"][1]
    split = await _post(
        client, f"{ROOT}/branches/{aid}/commands", revision=3, action="split", scene_id=sid1, shot_id=second_shot
    )
    new_sid = split["scenes"][1]["id"]

    res = await client.get(
        f"{ROOT}/comparisons",
        params={"scope": "scene", "scene_id": new_sid, "left_branch_id": aid, "right_branch_id": bid},
    )
    assert res.status_code == 200, res.text
    cmp_data = res.json()["comparison"]
    assert cmp_data["left"]["available"] is True
    assert cmp_data["right"]["available"] is False
    assert cmp_data["right"]["mode"] == "unavailable"
    assert "不存在" in cmp_data["right"]["unavailable_reason"]

    # Non-existent scene on BOTH sides -> 422
    res_both = await client.get(
        f"{ROOT}/comparisons",
        params={"scope": "scene", "scene_id": "nonexistent-scene-id", "left_branch_id": aid, "right_branch_id": bid},
    )
    assert res_both.status_code == 422


async def test_review_issue8_diff_summary_consistent_with_hash(cup_env, monkeypatch):
    """Issue 8: raw_input_equal must strictly match len(raw_input_diffs) == 0 across modes, subjects, and order."""
    client = cup_env["client"]
    ctx = await _setup_blue_cup_ab(client, monkeypatch)
    aid, bid, sid1 = ctx["aid"], ctx["bid"], ctx["sid1"]

    # Same script, different render mode (per_shot vs whole_scene)
    sc = (
        await client.get(
            f"{ROOT}/comparisons", params={"scope": "scene", "scene_id": sid1, "left_branch_id": aid, "right_branch_id": bid}
        )
    ).json()["comparison"]
    assert sc["diff"]["raw_input_equal"] is True
    assert sc["diff"]["raw_input_diffs"] == []
    assert sc["diff"]["input_hash_equal"] is True
    assert len(sc["diff"]["internal_version_diffs"]) >= 1

    # Reordering scenes on B WITHOUT re-composing: old final MP4 still matches A's order, while draft differs and B is stale!
    b_g = (await client.get(f"{ROOT}/branches/{bid}/graph")).json()
    rev_order = [b_g["scenes"][1]["id"], b_g["scenes"][0]["id"]]
    await _post(client, f"{ROOT}/branches/{bid}/commands", revision=3, action="reorder", order=rev_order)
    fc_ord = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    assert fc_ord["diff"]["raw_input_equal"] is True
    assert fc_ord["right"]["stale_for_current"] is True
    assert any(d["field"] == "shot_order" for d in fc_ord["diff"]["draft_input_diffs"])

    # After re-composing B at rev 4, the new final MP4 MUST report raw_input_equal=False and shot_order diff!
    qcb4 = (await _post(client, f"{ROOT}/branches/{bid}/compose/quote", revision=4, scope="refresh"))["compose"]
    ocb4 = await _run_order(client, bid, qcb4, compose=True)
    await _post(client, f"{ROOT}/branches/{bid}/select", revision=4, order_id=ocb4["order_id"])
    fc_re = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    assert fc_re["diff"]["raw_input_equal"] is False
    assert len(fc_re["diff"]["raw_input_diffs"]) >= 1
    assert any(d["field"] == "shot_order" for d in fc_re["diff"]["raw_input_diffs"])


# ---------------------------------------------------------------------------
# Round-2 regression tests (Codex round-2 review: 3 P1 + 2 P2)
# ---------------------------------------------------------------------------


async def test_r2_issue2_per_shot_scene_provenance_and_draft_isolation(cup_env, monkeypatch):
    """R2 Issue 2: Editing shot 2 text without re-rendering must NOT change per-shot scene actual input_snapshot."""
    client = cup_env["client"]
    ctx = await _setup_blue_cup_ab(client, monkeypatch)
    aid, bid, sid1 = ctx["aid"], ctx["bid"], ctx["sid1"]

    sc0 = (
        await client.get(
            f"{ROOT}/comparisons", params={"scope": "scene", "scene_id": sid1, "left_branch_id": aid, "right_branch_id": bid}
        )
    ).json()["comparison"]
    orig_assets = sc0["left"]["asset_ids"]
    orig_shot2 = next(s for s in sc0["left"]["input_snapshot"]["shots"] if s["clip_no"] == 2)
    orig_visual = orig_shot2["visual"]

    # Edit A's shot 2 visual text WITHOUT regenerating
    a_g = (await client.get(f"{ROOT}/branches/{aid}/graph")).json()
    shot2_id = a_g["scenes"][0]["members"][1]
    await _post(client, f"{ROOT}/branches/{aid}/commands", revision=3, action="edit", shot_id=shot2_id, visual="改写后的第二镜草稿")

    sc1 = (
        await client.get(
            f"{ROOT}/comparisons", params={"scope": "scene", "scene_id": sid1, "left_branch_id": aid, "right_branch_id": bid}
        )
    ).json()["comparison"]
    assert sc1["left"]["asset_ids"] == orig_assets
    after_shot2 = next(s for s in sc1["left"]["input_snapshot"]["shots"] if s["clip_no"] == 2)
    draft_shot2 = next(s for s in sc1["left"]["draft_snapshot"]["shots"] if s["clip_no"] == 2)
    assert after_shot2["visual"] == orig_visual
    assert draft_shot2["visual"] == "改写后的第二镜草稿"
    assert sc1["left"]["selectable_for_current"] is False
    assert sc1["left"]["stale_for_current"] is True

    # Selecting stale per-shot left side must be rejected with 409
    await _post(
        client,
        f"{ROOT}/comparisons/decisions",
        status=409,
        presentation_id=sc1["presentation_id"],
        comparison_hash=sc1["comparison_hash"],
        scope="scene",
        scene_id=sid1,
        left_branch_id=aid,
        left_revision=4,
        right_branch_id=bid,
        right_revision=3,
        choice="left",
        checklist=ALL_PASS,
        note="尝试误选过期逐镜",
    )


async def test_r2_issue5_draft_input_diffs_detects_text_change_and_clears_on_revert(cup_env, monkeypatch):
    """R2 Issue 5: Editing B shot 2 visual keeps raw_input_diffs clean on old final cut, while draft_input_diffs reports shot 2 visual."""
    client = cup_env["client"]
    ctx = await _setup_blue_cup_ab(client, monkeypatch)
    aid, bid = ctx["aid"], ctx["bid"]

    b_g = (await client.get(f"{ROOT}/branches/{bid}/graph")).json()
    pour_id = b_g["scenes"][0]["members"][1]
    orig_visual = b_g["shots"][pour_id]["visual"]
    await _post(client, f"{ROOT}/branches/{bid}/commands", revision=3, action="edit", shot_id=pour_id, visual="草稿新注水文案")

    fc = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    assert fc["diff"]["raw_input_equal"] is True
    assert any(d.get("shot_id") == pour_id and d["field"] == "visual" for d in fc["diff"]["draft_input_diffs"])

    # Revert -> draft visual diff disappears
    await _post(client, f"{ROOT}/branches/{bid}/commands", revision=4, action="edit", shot_id=pour_id, visual=orig_visual)
    fc_rev = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "final", "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    assert not any(d.get("shot_id") == pour_id and d["field"] == "visual" for d in fc_rev["diff"]["draft_input_diffs"])


async def test_r2_issue3_demo_script_safety_guards(web_env, tmp_path, monkeypatch):
    """R2 Issue 3: Demo script refuses missing isolation env, default DB names, existing conflicting files, existing non-demo project, and never mutates existing workspace."""
    from scripts import scene_compare_demo as demo
    from db import connection as db_conn

    # 1. Missing explicit DATABASE_URL or OUTPUT_DIR -> SystemExit before touching anything
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("OUTPUT_DIR", raising=False)
    with pytest.raises(SystemExit):
        await demo.seed_demo("CUPDEMO_T1")

    # 2. Refuses default daily DB name "myaivideos"
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/myaivideos")
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "out_guard"))
    with pytest.raises(SystemExit):
        await demo.seed_demo("CUPDEMO_T2")

    # 3. Conflicting existing file in isolated output dir -> refused, file bytes untouched!
    monkeypatch.setattr(db_conn, "get_session_factory", lambda: web_env["session_factory"])
    out_dir = tmp_path / "out_conflict"
    pdir = out_dir / "CUPDEMO_T3"
    pdir.mkdir(parents=True)
    sentinel = pdir / "s1_frame.png"
    sentinel.write_bytes(b"KEEP-ME-INTACT")

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@127.0.0.1:55439/scene5e_guard")
    monkeypatch.setenv("OUTPUT_DIR", str(out_dir))
    monkeypatch.setenv("SCENE_GRAPH_WORKSPACES", "default")
    monkeypatch.setenv("SCENE_STUDIO_WORKSPACES", "default")
    monkeypatch.setenv("SCENE_RENDER_WORKSPACES", "default")
    get_settings.cache_clear()
    with pytest.raises(SystemExit):
        await demo.seed_demo("CUPDEMO_T3")
    assert sentinel.read_bytes() == b"KEEP-ME-INTACT"

    # 4. Existing disabled workspace with custom budget MUST NOT be enabled or overwritten!
    async with web_env["session_factory"]() as db:
        ws = await db.get(Workspace, "default")
        if ws is None:
            db.add(Workspace(id="default", name="停用工作区", monthly_budget_cny=12.34, disabled=True))
        else:
            ws.monthly_budget_cny = 12.34
            ws.disabled = True
        await db.commit()

    out_dir2 = tmp_path / "out_ws"
    out_dir2.mkdir()
    monkeypatch.setenv("OUTPUT_DIR", str(out_dir2))
    get_settings.cache_clear()
    with pytest.raises(SystemExit):
        await demo.seed_demo("CUPDEMO_T4")

    async with web_env["session_factory"]() as db:
        ws = await db.get(Workspace, "default")
        assert ws.disabled is True
        assert float(ws.monthly_budget_cny) == pytest.approx(12.34)
    assert not (out_dir2 / "CUPDEMO_T4" / "s1_frame.png").exists()

    # 5. Existing unrelated project with same ID -> refused cleanly, zero overwrite!
    async with web_env["session_factory"]() as db:
        ws = await db.get(Workspace, "default")
        ws.disabled = False
        ws.monthly_budget_cny = 200.0
        db.add(WebProject(id="CUPDEMO_T5", conversation_id="CUPDEMO_T5", workspace_id="default", status="completed", title="已有项目"))
        await db.commit()
    with pytest.raises(SystemExit):
        await demo.seed_demo("CUPDEMO_T5")
    assert not (out_dir2 / "CUPDEMO_T5" / "s1_frame.png").exists()
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Round-3 regression tests (Codex round-3 review: 2 P1 + 2 P2)
# ---------------------------------------------------------------------------


async def test_r3_issue1_distinct_picked_first_frame_differs_and_same_bytes_equal(cup_env, monkeypatch):
    """R3 Issue 1: Different picked first frame content MUST break raw_input_equal; reused_items must trace actual frame."""
    client = cup_env["client"]
    out = cup_env["output_dir"]
    pdir = out / PID
    alt_frame = pdir / "s1_frame_alt.png"
    same_frame = pdir / "s1_frame_copy.png"
    Image.new("RGB", (720, 1280), "#ef4444").save(alt_frame)
    same_frame.write_bytes((pdir / "s1_frame.png").read_bytes())

    # Register two extra frame options on clip 1 BEFORE baseline creation
    async with cup_env["session_factory"]() as db:
        db.add(WebAsset(id="f-alt", project_id=PID, rel_path=f"{PID}/s1_frame_alt.png", kind="image", mime_type="image/png", title="alt"))
        db.add(WebAsset(id="f-copy", project_id=PID, rel_path=f"{PID}/s1_frame_copy.png", kind="image", mime_type="image/png", title="copy"))
        state = await db.get(ConversationState, PID)
        payload = deepcopy(state.payload)
        payload["completed_review"]["enriched_clips"][0]["frame_options"].extend([
            {"n": 2, "path": str(alt_frame)},
            {"n": 3, "path": str(same_frame)},
        ])
        state.payload = payload
        await db.commit()

    ctx = await _setup_blue_cup_ab(client, monkeypatch)
    aid, bid, sid1 = ctx["aid"], ctx["bid"], ctx["sid1"]
    a_g = (await client.get(f"{ROOT}/branches/{aid}/graph")).json()
    shot1 = a_g["scenes"][0]["members"][0]

    # Switch A shot 1 to distinct frame (f-alt) WITHOUT re-shooting yet
    pv = await _post(
        client, f"{ROOT}/branches/{aid}/studio/preview", request_id="r3-alt", revision=3, action="connect", port="frame", source="f-alt", target=shot1
    )
    await _post(
        client, f"{ROOT}/branches/{aid}/studio", request_id="r3-alt", revision=3, action="connect", port="frame", source="f-alt", target=shot1, preview_hash=pv["preview_hash"]
    )

    sc_before = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "scene", "scene_id": sid1, "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    # Draft diffs MUST report source_identity change immediately!
    assert any(d.get("shot_id") == shot1 and d["field"] == "source_identity" for d in sc_before["diff"]["draft_input_diffs"])
    # Reused items for the OLD rendered shot must NOT claim f-alt before re-shoot!
    assert not any(r.get("asset_id") == "f-alt" for r in sc_before["left"]["reused_items"])

    # Re-render A's S1 with f-alt and select it
    qa = (await _post(client, f"{ROOT}/branches/{aid}/scenes/{sid1}/quote", revision=4, scope="refresh"))["per_shot"]
    oa = await _run_order(client, aid, qa)
    await _post(client, f"{ROOT}/branches/{aid}/select", revision=4, order_id=oa["order_id"])

    sc_after = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "scene", "scene_id": sid1, "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    assert sc_after["diff"]["raw_input_equal"] is False
    assert any(d.get("shot_id") == shot1 and d["field"] == "source_identity" for d in sc_after["diff"]["raw_input_diffs"])

    # Switch A shot 1 to same-bytes copy frame (f-copy), re-render -> raw_input_equal MUST be True!
    pv2 = await _post(
        client, f"{ROOT}/branches/{aid}/studio/preview", request_id="r3-copy", revision=5, action="connect", port="frame", source="f-copy", target=shot1
    )
    await _post(
        client, f"{ROOT}/branches/{aid}/studio", request_id="r3-copy", revision=5, action="connect", port="frame", source="f-copy", target=shot1, preview_hash=pv2["preview_hash"]
    )
    qa2 = (await _post(client, f"{ROOT}/branches/{aid}/scenes/{sid1}/quote", revision=6, scope="refresh"))["per_shot"]
    oa2 = await _run_order(client, aid, qa2)
    await _post(client, f"{ROOT}/branches/{aid}/select", revision=6, order_id=oa2["order_id"])

    sc_same = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "scene", "scene_id": sid1, "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    assert sc_same["diff"]["raw_input_equal"] is True


async def test_r3_issue3_legacy_shot_narration_and_refs_not_leaked_from_draft(cup_env, monkeypatch):
    """R3 Issue 3: Editing only narration on untraced legacy S2 must NOT leak draft narration into actual input_snapshot."""
    client = cup_env["client"]
    ctx = await _setup_blue_cup_ab(client, monkeypatch)
    aid, bid, sid2 = ctx["aid"], ctx["bid"], ctx["sid2"]

    a_g = (await client.get(f"{ROOT}/branches/{aid}/graph")).json()
    s2_shot = a_g["scenes"][1]["members"][0]
    await _post(client, f"{ROOT}/branches/{aid}/commands", revision=3, action="edit", shot_id=s2_shot, narration="全新未录制旁白")

    sc = (
        await client.get(f"{ROOT}/comparisons", params={"scope": "scene", "scene_id": sid2, "left_branch_id": aid, "right_branch_id": bid})
    ).json()["comparison"]
    actual_s2 = sc["left"]["input_snapshot"]["shots"][0]
    draft_s2 = sc["left"]["draft_snapshot"]["shots"][0]
    assert actual_s2["narration"] is None
    assert draft_s2["narration"] == "全新未录制旁白"
    assert any(d.get("shot_id") == s2_shot and d["field"] == "narration" for d in sc["diff"]["draft_input_diffs"])


async def test_r3_issue2_and_4_demo_incomplete_and_project_id_bounds(web_env, tmp_path, monkeypatch):
    """R3 Issue 2 & 4: Demo refuses incomplete existing project instead of reporting reused=True; validates <=16 char project ID and cleans up staging files on failure."""
    from scripts import scene_compare_demo as demo
    from db import connection as db_conn
    from db.models import SceneBranch

    monkeypatch.setattr(db_conn, "get_session_factory", lambda: web_env["session_factory"])
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@127.0.0.1:55439/scene5e_r3")
    out_dir = tmp_path / "out_r3"
    out_dir.mkdir()
    monkeypatch.setenv("OUTPUT_DIR", str(out_dir))
    monkeypatch.setenv("SCENE_GRAPH_WORKSPACES", "default")
    monkeypatch.setenv("SCENE_STUDIO_WORKSPACES", "default")
    monkeypatch.setenv("SCENE_RENDER_WORKSPACES", "default")
    get_settings.cache_clear()

    # Issue 4: 17-char project ID rejected before creating dir/files
    with pytest.raises(SystemExit):
        await demo.seed_demo("A" * 17)
    assert not (out_dir / ("A" * 17)).exists()

    # Issue 4: 11, 12, 16-char IDs pass validation (and derived asset IDs stay <= 16 chars)
    for pid_ok in ("CUP5EDEMO11", "CUP5EDEMO123", "CUP5EDEMO1234567"):
        demo._validate_env(pid_ok)
        for suffix in ("f", "s1-1", "s1-2", "s2"):
            assert len(demo._asset_id(pid_ok, suffix)) <= 16

    # Issue 2: Incomplete existing demo (3 branches present, head=1, 0 orders, 0 decisions) MUST fail, NOT reused=True!
    async with web_env["session_factory"]() as db:
        db.add(WebProject(id="CUPLOW", conversation_id="CUPLOW", workspace_id="default", status="completed", title="low"))
        await db.flush()
        for ck, nm in (("baseline", "基线"), ("demo-fork-a", "A"), ("demo-fork-b", "B")):
            db.add(SceneBranch(id=ck[:12], workspace_id="default", project_id="CUPLOW", creation_key=ck, name=nm, head=1))
        await db.commit()
    with pytest.raises(SystemExit):
        await demo.seed_demo("CUPLOW")

    # Issue 2: Disabled render switch refuses BEFORE creating project dir/files!
    monkeypatch.setenv("SCENE_RENDER_WORKSPACES", "")
    get_settings.cache_clear()
    with pytest.raises(SystemExit):
        await demo.seed_demo("CUPNOREND")
    assert not (out_dir / "CUPNOREND").exists()
    get_settings.cache_clear()
