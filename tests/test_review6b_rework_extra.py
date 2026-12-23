"""Adjacent regression & real subprocess crash recovery tests for Stage 6b round-1 rework."""
from __future__ import annotations

import asyncio
import copy
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from config.settings import get_settings
from db import connection
from db.models import (
    ExperimentBatch,
    ExperimentBatchAction,
    SceneBranch,
    SceneOrder,
    SceneRevision,
    UsageCharge,
    WebAsset,
    Workspace,
)
from scripts import experiment_batch_demo as demo
from services.accounts import context, usage
from services.generation import experiment_batch as eb, experiments as exp_mod, scene_graph as sg, scene_store as store
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401


def _action(batch, kind, owner):
    return next(a for a in batch["actions"] if a["kind"] == kind and a["owner_label"] == owner)


@pytest.mark.asyncio
async def test_single_project_resume_net_delta_exact_cent_and_short_by_one_cent(batch_env):
    pid, exp_id, sf = batch_env["project_id"], batch_env["exp_id"], batch_env["sf"]
    q = await eb.quote_experiment(pid, exp_id)
    req = eb.BatchConfirmRequest(
        request_id="delta-exact",
        maximum_cny=q["total_limit_cny"],
        **{k: q[k] for k in ("quote_id", "input_hash", "rule_version", "rate_version")},
    )

    def fail_b(stage, bid, key, meta):
        if stage == "before_submit" and meta["owner"] == "B" and meta["kind"] == "video":
            raise RuntimeError("stop before B")

    eb.set_fault_hook(fail_b)
    try:
        b = await eb.confirm_batch(pid, exp_id, req, execute_inline=True)
    finally:
        eb.set_fault_hook(None)
    assert b["status"] == "partial_failed"
    assert b["settled_cny"] == 0.51 and b["released_cny"] == 2.92

    # Short by ¥0.01 -> 402 QuotaExceeded, zero residual state change!
    async with sf() as db:
        ws = await db.get(Workspace, "default")
        ws.monthly_budget_cny = Decimal("0.27") + Decimal("0.51") + Decimal("2.91")
        await db.commit()
    with pytest.raises(usage.QuotaExceeded):
        await eb.resume_batch(pid, exp_id, b["id"])
    async with sf() as db:
        after_fail = await db.get(ExperimentBatch, b["id"])
        assert after_fail.status == "partial_failed"

    # Exact cent ¥2.92 -> succeeds!
    async with sf() as db:
        ws = await db.get(Workspace, "default")
        ws.monthly_budget_cny = Decimal("0.27") + Decimal("0.51") + Decimal("2.92")
        await db.commit()
    done = await eb.resume_batch(pid, exp_id, b["id"])
    assert done["status"] == "completed" and done["conservation_ok"] is True


@pytest.mark.asyncio
async def test_recover_queued_submitted_and_persisted_media_receipt_idempotent(batch_env, monkeypatch):
    pid, exp_id, sf = batch_env["project_id"], batch_env["exp_id"], batch_env["sf"]
    q = await eb.quote_experiment(pid, exp_id)
    req = eb.BatchConfirmRequest(
        request_id="rec-modes",
        maximum_cny=q["total_limit_cny"],
        **{k: q[k] for k in ("quote_id", "input_hash", "rule_version", "rate_version")},
    )
    # 1) Queued unstarted batch -> recover() cancels & releases 100%
    b = await eb.confirm_batch(pid, exp_id, req, execute_inline=False)
    worker = eb._batch_workers.pop(b["id"], None)
    if worker:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass
    async with sf() as db:
        row = await db.get(ExperimentBatch, b["id"])
        row.status = "queued"
        acts = list((await db.execute(select(ExperimentBatchAction).filter_by(batch_id=b["id"]))).scalars().all())
        for a in acts:
            a.state = "ready"
            a.settled_cny = None
            a.unverified_cny = Decimal("0")
            a.released_cny = Decimal("0")
        await db.commit()

    # Even with studio/render disabled, recover() MUST work cleanly!
    monkeypatch.setattr(get_settings(), "scene_render_workspaces", "")
    monkeypatch.setattr(get_settings(), "scene_studio_workspaces", "")
    await eb.recover()
    async with sf() as db:
        row = await db.get(ExperimentBatch, b["id"])
        assert row.status == "cancelled"
        assert float(row.released_cny) == float(row.total_limit_cny)

    # 2) Simulate running batch with 1 submitted+no-receipt action (unknown) + 1 submitted WITH valid persisted media receipt (done)
    async with sf() as db:
        row = await db.get(ExperimentBatch, b["id"])
        row.status = "running"
        acts = list((await db.execute(select(ExperimentBatchAction).filter_by(batch_id=b["id"]).order_by(ExperimentBatchAction.seq))).scalars().all())
        vid_a = next(a for a in acts if a.kind == "video")
        post_a = next(a for a in acts if a.kind == "post" and a.owner_label == "A")
        r_asset = (await db.execute(select(WebAsset).filter_by(project_id=pid, title="R_final.mp4"))).scalar_one()
        r_sha = store._hash(Path(batch_env["r_final_path"]))
        vid_a.state = "submitted"
        vid_a.task_id = "crash-task-unknown"
        vid_a.receipt = {"payload": (vid_a.receipt or {}).get("payload", {})}
        post_a.state = "submitted"
        post_a.task_id = "crash-task-persisted"
        post_a.receipt = {
            "payload": (post_a.receipt or {}).get("payload", {}),
            "media": {"asset_id": r_asset.id, "sha256": r_sha},
        }
        await db.commit()

    await eb.recover()
    await eb.recover()  # idempotent 2nd run
    async with sf() as db:
        row = await db.get(ExperimentBatch, b["id"])
        assert row.status == "unverified"
        vid_after = await db.get(ExperimentBatchAction, vid_a.id)
        post_after = await db.get(ExperimentBatchAction, post_a.id)
        assert vid_after.state == "unknown" and float(vid_after.unverified_cny) == float(vid_after.limit_cny)
        assert post_after.state == "done" and float(post_after.settled_cny) == float(post_after.limit_cny)


@pytest.mark.asyncio
async def test_manual_branch_edit_during_execution_is_never_overwritten(batch_env):
    pid, exp_id, sf = batch_env["project_id"], batch_env["exp_id"], batch_env["sf"]
    q = await eb.quote_experiment(pid, exp_id)
    v_b = q["variants"]["B"]
    shot1 = batch_env["shots"]["shot1"]
    edited = False

    def mid_edit_hook(stage, bid, key, meta):
        nonlocal edited
        if not edited and stage == "before_submit" and meta["owner"] == "B" and meta["kind"] == "post":
            edited = True
            # Synchronously bump head using a separate loop is avoided; inject edit via coroutine scheduled directly
            raise RuntimeError("pause before edit")

    req = eb.BatchConfirmRequest(
        request_id="mid-edit-test",
        maximum_cny=q["total_limit_cny"],
        **{k: q[k] for k in ("quote_id", "input_hash", "rule_version", "rate_version")},
    )
    eb.set_fault_hook(mid_edit_hook)
    try:
        b = await eb.confirm_batch(pid, exp_id, req, execute_inline=True)
    finally:
        eb.set_fault_hook(None)
    assert b["status"] == "partial_failed"
    # Manual edit B branch to r2 BEFORE resume/post
    await store.command(pid, v_b["branch_id"], sg.Command(
        revision=v_b["branch_revision"], request_id="user-edit-r2", action="edit", shot_id=shot1, visual="执行中用户手动改词"
    ))
    with pytest.raises(store.Conflict):
        await eb.resume_batch(pid, exp_id, b["id"])
    async with sf() as db:
        br = await db.get(SceneBranch, v_b["branch_id"])
        rev = await db.get(SceneRevision, (br.id, br.head))
        assert rev.snapshot["shots"][shot1]["visual"] == "执行中用户手动改词"


@pytest.mark.pg
@pytest.mark.asyncio
async def test_pg_project_id_widths_12_13_16_and_safe_downgrade_and_subprocess_recover(tmp_path: Path, monkeypatch):
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://") or os.environ.get("REVIEW_ISOLATED") != "1":
        pytest.skip("requires isolated PostgreSQL and REVIEW_ISOLATED=1")

    engine = create_async_engine(url)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    orig_sf = connection.get_session_factory
    cfg = get_settings()
    ws = "w6b_" + uuid4().hex[:8]
    old_vals = {
        "out": cfg.output_dir,
        "sg": cfg.scene_graph_workspaces,
        "st": cfg.scene_studio_workspaces,
        "sr": cfg.scene_render_workspaces,
        "ex": cfg.experiment_workspaces,
        "pb": cfg.project_budget_cny,
    }
    monkeypatch.setattr(connection, "get_session_factory", lambda: sf)
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("DEMO_WORKSPACE_ID", ws)
    cfg.output_dir = tmp_path
    cfg.scene_graph_workspaces = ws
    cfg.scene_studio_workspaces = ws
    cfg.scene_render_workspaces = ws
    cfg.experiment_workspaces = ws
    cfg.project_budget_cny = 100.0
    tok = context.set_current(context.Principal(workspace_id=ws, user_id="pgcheck", username="pgcheck", is_admin=True))
    try:
        # 1) Test 12-, 13-, and 16-char project IDs (unique per run so re-runs never collide across workspaces)!
        pids_by_len = [
            f"C{uuid4().hex[:11].upper()}",
            f"C{uuid4().hex[:12].upper()}",
            f"C{uuid4().hex[:15].upper()}",
        ]
        assert [len(x) for x in pids_by_len] == [12, 13, 16]
        for pid in pids_by_len:
            seeded = await demo.seed(pid)
            q = await eb.quote_experiment(pid, seeded["experiment_id"])
            req = eb.BatchConfirmRequest(
                request_id=f"len-{pid}",
                maximum_cny=q["total_limit_cny"],
                **{k: q[k] for k in ("quote_id", "input_hash", "rule_version", "rate_version")},
            )
            b = await eb.confirm_batch(pid, seeded["experiment_id"], req, execute_inline=True)
            assert b["status"] == "completed" and b["project_id"] == pid
            listed = await eb.list_batches(pid, seeded["experiment_id"])
            assert listed["batches"][0]["id"] == b["id"]

        # 2) Real child subprocess leaves a submitted batch row in PG, exits abruptly, parent runs recover()!
        pid_sub = f"S{uuid4().hex[:15].upper()}"
        assert len(pid_sub) == 16
        seeded_sub = await demo.seed(pid_sub)
        q_sub = await eb.quote_experiment(pid_sub, seeded_sub["experiment_id"])
        child_code = f"""
import asyncio, os, sys
from decimal import Decimal
from sqlalchemy import select
from config.settings import get_settings
from db import connection
from db.models import ExperimentBatch, ExperimentBatchAction
from services.accounts import context
from services.generation import experiment_batch as eb

async def main():
    cfg = get_settings()
    cfg.output_dir = __import__("pathlib").Path({str(tmp_path)!r})
    cfg.scene_graph_workspaces = {ws!r}
    cfg.scene_studio_workspaces = {ws!r}
    cfg.scene_render_workspaces = {ws!r}
    cfg.experiment_workspaces = {ws!r}
    tok = context.set_current(context.Principal(workspace_id={ws!r}, user_id="sub", username="sub", is_admin=True))
    try:
        req = eb.BatchConfirmRequest(
            request_id="sub-crash",
            maximum_cny={q_sub['total_limit_cny']!r},
            quote_id={q_sub['quote_id']!r},
            input_hash={q_sub['input_hash']!r},
            rule_version={q_sub['rule_version']!r},
            rate_version={q_sub['rate_version']!r},
        )
        def crash(stage, bid, key, meta):
            if stage == "after_submit_no_receipt" and meta["kind"] == "video":
                os._exit(42)
        eb.set_fault_hook(crash)
        await eb.confirm_batch({pid_sub!r}, {seeded_sub['experiment_id']!r}, req, execute_inline=True)
    finally:
        context.reset_current(tok)

asyncio.run(main())
"""
        env = dict(os.environ)
        env["DATABASE_URL"] = url
        env["WEB_FAKE_PIPELINE"] = "1"
        env["REVIEW_ISOLATED"] = "1"
        env["OUTPUT_DIR"] = str(tmp_path)
        env["DEMO_WORKSPACE_ID"] = ws
        env["PYTHONPATH"] = str(Path.cwd())
        proc = subprocess.run([sys.executable, "-c", child_code], env=env, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 42, f"Expected abrupt os._exit(42), got {proc.returncode}: {proc.stderr}"

        # Before recover: batch is stuck in running with submitted video!
        async with sf() as db:
            stuck = (await db.execute(select(ExperimentBatch).filter_by(project_id=pid_sub))).scalar_one()
            assert stuck.status == "running"
            stuck_id = stuck.id

        # Disable generation & run startup recover() in parent process
        cfg.scene_render_workspaces = ""
        cfg.scene_studio_workspaces = ""
        await eb.recover()
        async with sf() as db:
            after = await db.get(ExperimentBatch, stuck_id)
            assert after.status == "unverified"
            assert float(after.unverified_cny) > 0
            # Verify child order & conservation
            acts = list((await db.execute(select(ExperimentBatchAction).filter_by(batch_id=stuck_id))).scalars().all())
            ser = eb._serialize_batch(after, acts)
            assert ser["conservation_ok"] is True

        # 3) Verify migration 031 safe downgrade refuses to truncate 16-char project_id rows!
        import importlib
        mig031 = importlib.import_module("db.migrations.versions.031_widen_experiment_batch_project_id")
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        async with engine.connect() as conn:
            def _try_downgrade(sync_conn):
                mc = MigrationContext.configure(sync_conn)
                op_obj = Operations(mc)
                old_op = mig031.op
                mig031.op = op_obj
                try:
                    mig031.downgrade()
                finally:
                    mig031.op = old_op
            with pytest.raises(RuntimeError, match="Cannot safely downgrade"):
                await conn.run_sync(_try_downgrade)
    finally:
        context.reset_current(tok)
        connection.get_session_factory = orig_sf
        cfg.output_dir = old_vals["out"]
        cfg.scene_graph_workspaces = old_vals["sg"]
        cfg.scene_studio_workspaces = old_vals["st"]
        cfg.scene_render_workspaces = old_vals["sr"]
        cfg.experiment_workspaces = old_vals["ex"]
        cfg.project_budget_cny = old_vals["pb"]
        await engine.dispose()
