"""Reproducible offline demo seed script for Stage 5e (Blue Pour-Over Cup A/B).

Safety guarantees (zero side effects on refusal or existing data):
- Requires explicit WEB_FAKE_PIPELINE=1, DATABASE_URL, and OUTPUT_DIR env vars.
- Validates project_id <= 16 chars and all derived asset IDs <= 16 chars (DB column limit).
- Refuses default / production database names (myaivideos, postgres, template0, template1).
- Verifies graph/studio/render workspace switches are enabled before writing any files.
- Never modifies an existing workspace's disabled flag or monthly_budget_cny.
- Refuses existing conflicting files in OUTPUT_DIR/<project_id> before any write.
- Refuses incomplete or non-demo existing projects (never falsely reports reused=True).
- Re-running on a fully completed demo project (valid branches, orders, decision, and
  final MP4 files matching SHA-256) returns read-only summary with reused=True.
- Prepares fixtures in a temporary staging directory and cleans up only newly created
  files if initialization fails.

Usage:
    DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:55434/scene5e \
    OUTPUT_DIR=/tmp/out5e \
    WEB_FAKE_PIPELINE=1 \
    SCENE_GRAPH_WORKSPACES=default \
    SCENE_STUDIO_WORKSPACES=default \
    SCENE_RENDER_WORKSPACES=default \
    PROJECT_BUDGET_CNY=200 \
    python -m scripts.scene_compare_demo CUP5EDEMO
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image

FORBIDDEN_DB_NAMES = frozenset({"myaivideos", "postgres", "template0", "template1"})
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,16}$")
DEMO_FILES = ("s1_frame.png", "s1_1.mp4", "s1_2.mp4", "s2_end.mp4")
DEMO_ORDERS = ("demo-ord-a-s1", "demo-ord-a-comp", "demo-ord-b-s1", "demo-ord-b-comp")
DEMO_DECISION_REQ = "demo-dec-1"
DEMO_MIN_BUDGET = 20.0


def _asset_id(project_id: str, suffix: str) -> str:
    """Deterministic 16-char uppercase ID fitting WebAsset.id VARCHAR(16)."""
    return hashlib.sha256(f"demo5e:{project_id}:{suffix}".encode()).hexdigest()[:16].upper()


def _validate_env(project_id: str) -> tuple[str, Path, str]:
    if not PROJECT_ID_RE.match(project_id):
        raise SystemExit(
            f"Invalid project_id: {project_id!r} (must be 3-16 chars of [A-Za-z0-9_-] to fit DB column limit)"
        )
    if os.getenv("WEB_FAKE_PIPELINE") != "1":
        raise SystemExit("Refusing to run without WEB_FAKE_PIPELINE=1 (offline mode only).")
    db_url = (os.getenv("DATABASE_URL") or "").strip()
    out_raw = (os.getenv("OUTPUT_DIR") or "").strip()
    if not db_url:
        raise SystemExit("Refusing to run without explicit DATABASE_URL (must not fall back to default config).")
    if not out_raw:
        raise SystemExit("Refusing to run without explicit OUTPUT_DIR (must not fall back to default config).")
    if db_url.startswith("postgres"):
        parsed = urlparse(db_url.replace("postgresql+asyncpg://", "postgresql://"))
        db_name = (parsed.path or "").lstrip("/")
        if not db_name or db_name.lower() in FORBIDDEN_DB_NAMES:
            raise SystemExit(f"Refusing to run against protected/default database name: {db_name!r}")
    elif not db_url.startswith("sqlite+aiosqlite:///"):
        raise SystemExit(f"Unsupported isolated DATABASE_URL scheme: {db_url.split(':', 1)[0]!r}")
    workspace_id = (os.getenv("DEMO_WORKSPACE_ID") or "default").strip()
    if not workspace_id or len(workspace_id) > 16:
        raise SystemExit("DEMO_WORKSPACE_ID must be 1-16 chars.")
    return db_url, Path(out_raw).resolve(), workspace_id


def _make_video(path: Path, seconds: int, color: str) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-nostdin", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s=720x1280:r=24:d={seconds}",
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(path),
        ],
        check=True,
        timeout=60,
    )


async def _verify_demo_complete(db, project_id: str, workspace_id: str, by_key: dict, out_dir: Path) -> list[str]:
    """Return a list of missing/incomplete items. Empty list means demo is 100% complete and reusable."""
    from db.models import SceneComparison, SceneOrder, SceneRevision, WebAsset
    from sqlalchemy import select
    from services.generation import scene_store as store

    issues: list[str] = []
    for key in ("demo-fork-a", "demo-fork-b"):
        b = by_key[key]
        if b.head < 3:
            issues.append(f"branch {key} head={b.head} (<3)")
            continue
        rev = await db.get(SceneRevision, (b.id, b.head))
        final_media = (rev.snapshot if rev else {}).get("final") if rev else None
        if not final_media or not final_media.get("asset_id"):
            issues.append(f"branch {key} missing final asset")
            continue
        asset = await db.get(WebAsset, final_media["asset_id"])
        if not asset or asset.project_id != project_id:
            issues.append(f"branch {key} final WebAsset missing")
            continue
        fpath = (out_dir / asset.rel_path).resolve()
        if not fpath.is_file() or not fpath.is_relative_to(out_dir):
            issues.append(f"branch {key} final file missing on disk")
        elif store._hash(fpath) != final_media.get("sha256"):
            issues.append(f"branch {key} final file SHA-256 mismatch")

    orders = (
        await db.execute(select(SceneOrder).filter_by(workspace_id=workspace_id, project_id=project_id))
    ).scalars().all()
    by_req = {o.request_id: o for o in orders}
    for req_id in DEMO_ORDERS:
        ord_row = by_req.get(req_id)
        if not ord_row or ord_row.status != "completed":
            issues.append(f"order {req_id} missing or not completed")

    dec = (
        await db.execute(
            select(SceneComparison).filter_by(
                workspace_id=workspace_id, project_id=project_id, request_id=DEMO_DECISION_REQ
            )
        )
    ).scalar_one_or_none()
    if not dec:
        issues.append(f"decision {DEMO_DECISION_REQ} missing")
    return issues


async def seed_demo(project_id: str = "CUP5EDEMO") -> dict:
    db_url, out_dir, workspace_id = _validate_env(project_id)

    from config.settings import get_settings

    get_settings.cache_clear()
    cfg = get_settings()
    if cfg.output_dir.resolve() != out_dir:
        raise SystemExit(f"Settings OUTPUT_DIR mismatch: {cfg.output_dir} != {out_dir}")

    from db import connection
    from db.models import ConversationState, SceneBranch, WebAsset, WebProject, Workspace
    from sqlalchemy import select
    from services.accounts import context
    from services.generation import (
        graph,
        scene_budget as budget,
        scene_compare,
        scene_graph as sg,
        scene_render as render,
        scene_store as store,
    )

    pdir = out_dir / project_id
    # Preflight 1: READ-ONLY database check BEFORE creating directories or writing files!
    async with connection.get_session_factory()() as db:
        ws = await db.get(Workspace, workspace_id)
        existing_project = await db.get(WebProject, project_id)
        if existing_project:
            if existing_project.workspace_id != workspace_id:
                raise SystemExit(f"Project {project_id!r} already exists in another workspace; refusing to overwrite.")
            existing_branches = (
                await db.execute(select(SceneBranch).filter_by(project_id=project_id, workspace_id=workspace_id))
            ).scalars().all()
            by_key = {b.creation_key: b for b in existing_branches}
            if {"baseline", "demo-fork-a", "demo-fork-b"}.issubset(by_key):
                problems = await _verify_demo_complete(db, project_id, workspace_id, by_key, out_dir)
                if problems:
                    raise SystemExit(
                        f"Demo project {project_id!r} exists but is INCOMPLETE ({'; '.join(problems)}); refusing to report reused=True."
                    )
                token_ro = context.set_current(context.Principal(workspace_id, user_id="demo-reviewer"))
                try:
                    g = await store.read(project_id, by_key["demo-fork-a"].id)
                    return {
                        "project_id": project_id,
                        "reused": True,
                        "baseline_branch_id": by_key["baseline"].id,
                        "branch_a_id": by_key["demo-fork-a"].id,
                        "branch_b_id": by_key["demo-fork-b"].id,
                        "scene_s1_id": g["scenes"][0]["id"],
                        "scene_s2_id": g["scenes"][1]["id"],
                    }
                finally:
                    context.reset_current(token_ro)
            raise SystemExit(f"Project {project_id!r} already exists with non-demo or incomplete state; refusing to modify.")

        if ws is not None:
            if ws.disabled:
                raise SystemExit(f"Workspace {workspace_id!r} already exists and is disabled; refusing to modify.")
            if ws.monthly_budget_cny is not None and float(ws.monthly_budget_cny) < DEMO_MIN_BUDGET:
                raise SystemExit(
                    f"Workspace {workspace_id!r} monthly_budget_cny={ws.monthly_budget_cny} is below demo minimum {DEMO_MIN_BUDGET}; refusing to modify."
                )

    # Preflight 2: confirm feature switches are enabled for this workspace BEFORE writing files or creating branches!
    token_check = context.set_current(context.Principal(workspace_id, user_id="demo-reviewer"))
    try:
        if not (store.enabled() and store.studio_enabled() and budget.enabled()):
            raise SystemExit(
                f"Workspace {workspace_id!r} requires SCENE_GRAPH_WORKSPACES, SCENE_STUDIO_WORKSPACES, "
                "and SCENE_RENDER_WORKSPACES enabled (plus WEB_FAKE_PIPELINE=1) before seeding demo."
            )
    finally:
        context.reset_current(token_check)

    # Preflight 3: check disk for ANY conflicting target files BEFORE writing!
    if pdir.exists():
        conflicts = [name for name in DEMO_FILES if (pdir / name).exists()]
        if conflicts:
            raise SystemExit(f"Refusing to overwrite existing files in {pdir}: {conflicts}")

    # Validate all derived asset IDs fit DB column limits (VARCHAR(16))
    asset_ids = {suffix: _asset_id(project_id, suffix) for suffix in ("f", "s1-1", "s1-2", "s2")}
    for aid in asset_ids.values():
        if len(aid) > 16:
            raise SystemExit(f"Derived asset_id exceeds 16 chars: {aid!r}")

    # Stage fixture files in a temporary directory first; clean up ONLY our own created files on failure.
    staging = Path(tempfile.mkdtemp(prefix=".demo5e-stage-", dir=out_dir))
    created_files: list[Path] = []
    created_pdir = False
    token = context.set_current(context.Principal(workspace_id, user_id="demo-reviewer"))
    try:
        st_frame = staging / "s1_frame.png"
        Image.new("RGB", (720, 1280), "#2563eb").save(st_frame)
        st_s1_1 = staging / "s1_1.mp4"
        st_s1_2 = staging / "s1_2.mp4"
        st_s2 = staging / "s2_end.mp4"
        _make_video(st_s1_1, 4, "#1d4ed8")
        _make_video(st_s1_2, 4, "#3b82f6")
        _make_video(st_s2, 4, "#0f172a")

        if not pdir.exists():
            pdir.mkdir(parents=True, exist_ok=True)
            created_pdir = True
        for name in DEMO_FILES:
            dest = pdir / name
            if dest.exists():
                raise SystemExit(f"Refusing to overwrite existing file: {dest}")
            shutil.move(str(staging / name), str(dest))
            created_files.append(dest)

        frame_path = pdir / "s1_frame.png"
        s1_1 = pdir / "s1_1.mp4"
        s1_2 = pdir / "s1_2.mp4"
        s2 = pdir / "s2_end.mp4"

        async with connection.get_session_factory()() as db:
            ws = await db.get(Workspace, workspace_id)
            if ws is None:
                db.add(Workspace(id=workspace_id, name="离线演示工作区", monthly_budget_cny=500.0, disabled=False))
            db.add(
                WebProject(
                    id=project_id,
                    conversation_id=project_id,
                    workspace_id=workspace_id,
                    status="completed",
                    title="蓝色手冲杯（5e演示）",
                )
            )
            await db.flush()
            for suffix, rel, kind, mime in (
                ("f", f"{project_id}/s1_frame.png", "image", "image/png"),
                ("s1-1", f"{project_id}/s1_1.mp4", "video", "video/mp4"),
                ("s1-2", f"{project_id}/s1_2.mp4", "video", "video/mp4"),
                ("s2", f"{project_id}/s2_end.mp4", "video", "video/mp4"),
            ):
                aid = asset_ids[suffix]
                db.add(WebAsset(id=aid, project_id=project_id, rel_path=rel, kind=kind, mime_type=mime, title=f"{project_id}:{suffix}"))
            clips = [
                {
                    "clip_no": 1, "scene_id": "S1", "location": "bar",
                    "scene_summary": "推近蓝色手冲杯，展示杯身釉面",
                    "narration_segment": "这只蓝色手冲杯", "duration_sec": 4,
                    "character_key": "none", "subject_refs": [], "current_version": 1,
                    "frame_options": [{"n": 1, "path": str(frame_path)}],
                    "versions": [{
                        "n": 1, "path": str(s1_1), "first_frame_source": "picked",
                        "visual": {"frame_pick": 1}, "subject_versions": {},
                        "script": graph.script_version({"scene_summary": "推近蓝色手冲杯，展示杯身釉面"}),
                        "model": "seed-mock",
                    }],
                },
                {
                    "clip_no": 2, "scene_id": "S1", "location": "bar",
                    "scene_summary": "俯拍热水注入蓝色手冲杯",
                    "narration_segment": "细水流稳定萃取", "duration_sec": 4,
                    "character_key": "none", "subject_refs": [], "current_version": 1,
                    "frame_options": [],
                    "versions": [{
                        "n": 1, "path": str(s1_2), "first_frame_source": "chain",
                        "chained_from": 1, "subject_versions": {},
                        "script": graph.script_version({"scene_summary": "俯拍热水注入蓝色手冲杯"}),
                        "model": "seed-mock",
                    }],
                },
                {
                    "clip_no": 3, "scene_id": "S2", "location": "table",
                    "scene_summary": "蓝色手冲杯成品定格收尾",
                    "narration_segment": "每天一杯好咖啡", "duration_sec": 4,
                    "character_key": "none", "subject_refs": [], "current_version": 1,
                    "frame_options": [{"n": 1, "path": str(frame_path)}],
                    "versions": [{
                        "n": 1, "path": str(s2), "first_frame_source": "picked",
                        "visual": {"frame_pick": 1}, "subject_versions": {},
                        "script": graph.script_version({"scene_summary": "蓝色手冲杯成品定格收尾"}),
                        "model": "seed-mock",
                    }],
                },
            ]
            db.add(
                ConversationState(
                    conversation_id=project_id,
                    payload={"completed_review": {"enriched_clips": clips, "subjects": [], "voice_key": "zh-mock"}},
                )
            )
            await db.commit()

        base = await store.create(project_id, store.CreateBranch(request_id="demo-base"))
        bid0 = base["branch_id"]
        s1a, s1b, _ = base["scenes"]
        merged = await store.command(
            project_id,
            bid0,
            sg.Command(request_id="demo-merge-s1", revision=1, action="merge", scene_id=s1a["id"], source_id=s1b["id"]),
        )
        sid1, sid2 = merged["scenes"][0]["id"], merged["scenes"][1]["id"]
        ba = await store.create(project_id, store.CreateBranch(request_id="demo-fork-a", parent_id=bid0, revision=2, name="方案A-逐镜"))
        bb = await store.create(project_id, store.CreateBranch(request_id="demo-fork-b", parent_id=bid0, revision=2, name="方案B-整场"))
        aid_b, bid_b = ba["branch_id"], bb["branch_id"]

        async def run_one(branch_id: str, q: dict, req_id: str) -> dict:
            row, ticket = await budget.reserve(
                project_id,
                branch_id,
                budget.Confirm(
                    revision=q["revision"], scope=q["scope"], transition=q["transition"],
                    scene_id=q["scene_id"], mode=q["mode"], request_id=req_id,
                    quote_id=q["quote_id"], input_hash=q["input_hash"], version=q["version"],
                    maximum_cny=q["total_cny"],
                ),
            )
            await render.run(row, ticket)
            return await budget.get(project_id, row.id)

        qa = (await budget.preview(project_id, aid_b, sid1, budget.Options(revision=1, scope="new")))["per_shot"]
        oa = await run_one(aid_b, qa, "demo-ord-a-s1")
        await render.select_candidate(project_id, aid_b, render.Select(revision=1, order_id=oa["order_id"], request_id="demo-sel-a-s1"))
        qca = (await budget.preview(project_id, aid_b, None, budget.Options(revision=2, scope="refresh")))["compose"]
        oca = await run_one(aid_b, qca, "demo-ord-a-comp")
        await render.select_candidate(project_id, aid_b, render.Select(revision=2, order_id=oca["order_id"], request_id="demo-sel-a-comp"))

        qb = (await budget.preview(project_id, bid_b, sid1, budget.Options(revision=1, scope="new")))["whole_scene"]
        ob = await run_one(bid_b, qb, "demo-ord-b-s1")
        await render.select_candidate(project_id, bid_b, render.Select(revision=1, order_id=ob["order_id"], request_id="demo-sel-b-s1"))
        qcb = (await budget.preview(project_id, bid_b, None, budget.Options(revision=2, scope="refresh")))["compose"]
        ocb = await run_one(bid_b, qcb, "demo-ord-b-comp")
        await render.select_candidate(project_id, bid_b, render.Select(revision=2, order_id=ocb["order_id"], request_id="demo-sel-b-comp"))

        cmp_scene = await scene_compare.read_comparison(project_id, scope="scene", scene_id=sid1, left_branch_id=aid_b, right_branch_id=bid_b)
        cmp_final = await scene_compare.read_comparison(project_id, scope="final", left_branch_id=aid_b, right_branch_id=bid_b)
        fc = cmp_final["comparison"]
        decision = await scene_compare.record_decision(
            project_id,
            scene_compare.Decision(
                request_id=DEMO_DECISION_REQ,
                presentation_id=fc["presentation_id"],
                comparison_hash=fc["comparison_hash"],
                scope="final",
                left_branch_id=aid_b,
                left_revision=3,
                right_branch_id=bid_b,
                right_revision=3,
                choice="right",
                checklist={item["key"]: "pass" for item in scene_compare.CHECKLIST_ITEMS},
                note="可重复演示脚本生成：S2 复用且无回执保留待核实提示，两路 12s 均通过离线验收。",
                expected_left_head=3,
                expected_right_head=3,
                left_asset_ids=fc["left"]["asset_ids"],
                right_asset_ids=fc["right"]["asset_ids"],
            ),
        )
        return {
            "project_id": project_id,
            "reused": False,
            "baseline_branch_id": bid0,
            "branch_a_id": aid_b,
            "branch_b_id": bid_b,
            "scene_s1_id": sid1,
            "scene_s2_id": sid2,
            "quotes": {"A_s1": qa, "A_compose": qca, "B_s1": qb, "B_compose": qcb},
            "orders": {"A_s1": oa, "A_compose": oca, "B_s1": ob, "B_compose": ocb},
            "comparison_scene": cmp_scene["comparison"],
            "comparison_final": cmp_final["comparison"],
            "decision": decision,
        }
    except BaseException:
        # Clean up ONLY files/directory created by this failed invocation!
        for fp in created_files:
            try:
                fp.unlink(missing_ok=True)
            except OSError:
                pass
        if created_pdir and pdir.exists():
            try:
                if not any(pdir.iterdir()):
                    pdir.rmdir()
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        context.reset_current(token)
        await connection.close_db()


if __name__ == "__main__":
    pid = sys.argv[1] if len(sys.argv) > 1 else "CUP5EDEMO"
    res = asyncio.run(seed_demo(pid))
    print(json.dumps({"ok": True, "reused": res.get("reused", False), "project_id": res["project_id"], "A": res["branch_a_id"], "B": res["branch_b_id"], "S1": res["scene_s1_id"]}, ensure_ascii=False))
