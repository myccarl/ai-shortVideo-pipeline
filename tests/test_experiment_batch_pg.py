"""Stage 6b edge-case & real PostgreSQL concurrency tests."""
from __future__ import annotations

import asyncio
import copy
import os
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from config.settings import get_settings
from db import connection
from db.models import (
    Base,
    ExperimentBatch,
    SceneBranch,
    SceneOrder,
    SceneRevision,
    UsageCharge,
    WebProject,
    Workspace,
)
from scripts import experiment_batch_demo as demo6b
from services.accounts import context, usage
from services.generation import (
    experiment_batch as eb,
    experiments as exp_mod,
    scene_graph as sg,
    scene_store as store,
)
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401


@pytest.mark.asyncio
async def test_missing_dry_voices_explicitly_quoted_and_deduplicated(batch_env):
    """When baseline R lacks dry_voices receipts, quote MUST list voice actions & deduplicate shared shots."""
    c, base, sf = batch_env["client"], batch_env["base"], batch_env["sf"]
    async with sf() as db:
        r_ord = (await db.execute(select(SceneOrder).filter_by(branch_id=batch_env["branch_r"]))).scalar_one()
        r_ord.outcome = {**r_ord.outcome, "dry_voices": []}
        await db.commit()

    q = (await c.post(base + "/quote", json={})).json()
    voice_actions = [a for a in q["actions"] if a["kind"] == "voice"]
    # 4 unique (shot, text) pairs across A/B/C: shot1(hook for A), shot1(orig for B&C shared!), shot2(shared), shot3(shared)
    assert len(voice_actions) == 4, voice_actions
    assert q["variants"]["A"]["new_voice_count"] == 3  # A owns shot1-hook + shot2 + shot3
    assert q["variants"]["B"]["new_voice_count"] == 1  # B owns shot1-orig (reused by C!)
    assert q["variants"]["C"]["new_voice_count"] == 0  # C reuses all 3 dry voices from A/B!
    assert q["shared_savings_cny"] > 0


@pytest.mark.asyncio
async def test_read_only_quote_and_list_work_when_render_switch_disabled(batch_env, monkeypatch):
    c, base = batch_env["client"], batch_env["base"]
    cfg = get_settings()
    monkeypatch.setenv("SCENE_RENDER_WORKSPACES", "")
    monkeypatch.setattr(cfg, "scene_render_workspaces", "")

    q_resp = await c.post(base + "/quote", json={})
    assert q_resp.status_code == 200, q_resp.text
    q = q_resp.json()
    assert q["variants"]["B"]["new_video_count"] == 1

    list_resp = await c.get(base + "/batches")
    assert list_resp.status_code == 200, list_resp.text
    assert list_resp.json()["batches"] == []

    confirm_resp = await c.post(
        base + "/confirm",
        json={
            "request_id": "blocked-when-disabled",
            "quote_id": q["quote_id"],
            "input_hash": q["input_hash"],
            "rule_version": q["rule_version"],
            "rate_version": q["rate_version"],
            "maximum_cny": q["total_limit_cny"],
        },
    )
    assert confirm_resp.status_code == 404


@pytest.mark.asyncio
async def test_chained_shot_downstream_expands_video_actions_in_quote(batch_env):
    """When shot 2 is chained to shot 1 tail, changing shot 1 in B MUST quote 2 video actions (shot 1 + shot 2)."""
    sf, pid, br_r = batch_env["sf"], batch_env["project_id"], batch_env["branch_r"]
    shots = batch_env["shots"]
    k1, k2 = shots["shot1"], shots["shot2"]

    async with sf() as db:
        br = await db.get(SceneBranch, br_r)
        rev = await db.get(SceneRevision, (br_r, br.head))
        doc = copy.deepcopy(rev.snapshot)
        doc["shots"][k2]["source"] = {"shot": k1}
        doc["shots"][k2]["takes"]["1"]["used_source"] = sg.binding(doc, k2)
        rev.snapshot = doc
        rev.projection = sg.projection(doc)
        await db.commit()

    p_req = exp_mod.PreviewRequest(
        name="链式传播报价测试",
        parent_branch_id=br_r,
        parent_revision=1,
        platform="douyin",
        account="chain-test",
        traffic_type="organic",
        window_hours=72,
        primary_metric="completion_rate",
        variants=[
            exp_mod.VariantSpec(label="A", factor="hook", shot_id=k1, narration="手冲总发苦？"),
            exp_mod.VariantSpec(label="B", factor="opening_shot", shot_id=k1, visual="俯拍蓝色手冲杯，链式传播验证"),
            exp_mod.VariantSpec(
                label="C",
                factor="bgm",
                bgm=exp_mod.BgmSpec(filename="chill_warm_pad.mp3", in_sec=0.0, volume_ratio=0.3, fade_in_sec=0.5, fade_out_sec=0.5),
            ),
        ],
    )
    prev = await exp_mod.preview(pid, p_req)
    exp_out = await exp_mod.create(
        pid,
        exp_mod.CreateExperimentRequest(**p_req.model_dump(), request_id="chain-exp-1", preview_hash=prev["preview_hash"]),
    )
    q = await eb.quote_experiment(pid, exp_out["id"])
    assert q["variants"]["A"]["new_video_count"] == 0
    assert q["variants"]["B"]["new_video_count"] == 2  # shot 1 + chained shot 2!
    assert q["variants"]["C"]["new_video_count"] == 0


@pytest.mark.pg
@pytest.mark.asyncio
async def test_pg_concurrent_same_id_and_competing_workspace_budget(tmp_path: Path, monkeypatch):
    url = os.getenv("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        pytest.skip("needs PostgreSQL")
    engine = create_async_engine(url, connect_args={"timeout": 5}, pool_size=8, max_overflow=8)
    try:
        try:
            async with engine.connect() as c:
                await c.execute(select(1))
        except (OSError, asyncio.TimeoutError):
            pytest.skip("PostgreSQL unavailable")

        ws = "pg6b_" + uuid4().hex[:8]
        out_dir = tmp_path / "pg_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("DATABASE_URL", url)
        monkeypatch.setenv("OUTPUT_DIR", str(out_dir))
        monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
        monkeypatch.setenv("DEMO_WORKSPACE_ID", ws)

        cfg = get_settings()
        monkeypatch.setattr(cfg, "output_dir", out_dir)
        monkeypatch.setattr(cfg, "scene_graph_workspaces", ws)
        monkeypatch.setattr(cfg, "scene_studio_workspaces", ws)
        monkeypatch.setattr(cfg, "scene_render_workspaces", ws)
        monkeypatch.setattr(cfg, "experiment_workspaces", ws)
        monkeypatch.setattr(cfg, "project_budget_cny", 100.0)

        sf = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(connection, "get_session_factory", lambda: sf)

        p1 = "P1" + uuid4().hex[:6].upper()
        p2 = "P2" + uuid4().hex[:6].upper()

        tok = context.set_current(context.Principal(workspace_id=ws, user_id="pgtest", username="pgtest", is_admin=True))
        try:
            # Seed workspace with huge budget first, then set tight budget for competition test.
            async with sf() as db:
                db.add(Workspace(id=ws, name="PG6B Concurrency", monthly_budget_cny=500.0, disabled=False))
                await db.commit()

            s1 = await demo6b.seed(p1)
            s2 = await demo6b.seed(p2)

            q1 = await eb.quote_experiment(p1, s1["experiment_id"])
            q2 = await eb.quote_experiment(p2, s2["experiment_id"])

            # 1) Concurrent duplicate same-id confirms on P1 -> exactly 1 batch & 1 UsageCharge
            dup_req = eb.BatchConfirmRequest(
                request_id="pg-same-id",
                quote_id=q1["quote_id"],
                input_hash=q1["input_hash"],
                rule_version=q1["rule_version"],
                rate_version=q1["rate_version"],
                maximum_cny=q1["total_limit_cny"],
            )
            r_dup = await asyncio.gather(
                eb.confirm_batch(p1, s1["experiment_id"], dup_req, execute_inline=True),
                eb.confirm_batch(p1, s1["experiment_id"], dup_req, execute_inline=True),
                return_exceptions=True,
            )
            ok_dup = [r for r in r_dup if isinstance(r, dict)]
            assert len(ok_dup) == 2 or (len(ok_dup) == 1 and any(isinstance(r, store.Conflict) for r in r_dup)), r_dup
            async with sf() as db:
                b_cnt = (await db.execute(select(func.count(ExperimentBatch.id)).filter_by(workspace_id=ws, project_id=p1))).scalar()
                u_cnt = (await db.execute(select(func.count(UsageCharge.id)).filter_by(workspace_id=ws, kind="experiment_batch"))).scalar()
            assert b_cnt == 1
            assert u_cnt == 1

            # 2) Two competing projects fight for workspace monthly budget that fits ONLY 1 more batch!
            async with sf() as db:
                # Account for already spent baseline charges (0.27 * 2) + P1 batch settled
                w = await db.get(Workspace, ws)
                cur_used = (await db.execute(select(func.coalesce(func.sum(UsageCharge.amount_cny), 0)).filter_by(workspace_id=ws))).scalar()
                w.monthly_budget_cny = float(Decimal(str(cur_used)) + Decimal(str(q2["total_limit_cny"])) + Decimal("0.01"))
                await db.commit()

            s3 = await demo6b.seed("P3" + uuid4().hex[:6].upper())
            # Refresh q2/q3 after seed added 0.27 baseline order for P3 (account for it in budget!)
            q2b = await eb.quote_experiment(p2, s2["experiment_id"])
            q3b = await eb.quote_experiment(s3["project_id"], s3["experiment_id"])
            async with sf() as db:
                w = await db.get(Workspace, ws)
                cur_used = (await db.execute(select(func.coalesce(func.sum(UsageCharge.amount_cny), 0)).filter_by(workspace_id=ws))).scalar()
                w.monthly_budget_cny = float(Decimal(str(cur_used)) + Decimal(str(q2b["total_limit_cny"])) + Decimal("0.01"))
                await db.commit()

            req2 = eb.BatchConfirmRequest(
                request_id="pg-comp-p2",
                quote_id=q2b["quote_id"],
                input_hash=q2b["input_hash"],
                rule_version=q2b["rule_version"],
                rate_version=q2b["rate_version"],
                maximum_cny=q2b["total_limit_cny"],
            )
            req3 = eb.BatchConfirmRequest(
                request_id="pg-comp-p3",
                quote_id=q3b["quote_id"],
                input_hash=q3b["input_hash"],
                rule_version=q3b["rule_version"],
                rate_version=q3b["rate_version"],
                maximum_cny=q3b["total_limit_cny"],
            )
            comp_res = await asyncio.gather(
                eb.confirm_batch(p2, s2["experiment_id"], req2, execute_inline=True),
                eb.confirm_batch(s3["project_id"], s3["experiment_id"], req3, execute_inline=True),
                return_exceptions=True,
            )
            oks = [r for r in comp_res if isinstance(r, dict)]
            quotas = [r for r in comp_res if isinstance(r, usage.QuotaExceeded)]
            assert len(oks) == 1, comp_res
            assert len(quotas) == 1, comp_res
        finally:
            context.reset_current(tok)
    finally:
        await engine.dispose()
