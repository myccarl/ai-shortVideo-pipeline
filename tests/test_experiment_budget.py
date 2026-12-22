"""Stage 6b tests for batch quoting, shared deduplication, integer-cent math, atomic reservation & quotas."""
from __future__ import annotations

from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from config.settings import get_settings
from db.models import ExperimentBatch, ExperimentBatchAction, SceneOrder, UsageCharge, Workspace
from scripts import experiment_batch_demo as demo6b
from services.accounts import context
from services.generation import experiment_batch as eb
from tests.test_web_api import web_env  # noqa: F401


@pytest_asyncio.fixture
async def batch_env(web_env, tmp_path, monkeypatch):
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    db_url = f"sqlite:///{tmp_path / 'batch_test.db'}"

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("OUTPUT_DIR", str(out_dir))
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setenv("SCENE_GRAPH_WORKSPACES", "default")
    monkeypatch.setenv("SCENE_STUDIO_WORKSPACES", "default")
    monkeypatch.setenv("SCENE_RENDER_WORKSPACES", "default")
    monkeypatch.setenv("EXPERIMENT_WORKSPACES", "default")

    cfg = get_settings()
    monkeypatch.setattr(cfg, "output_dir", out_dir)
    monkeypatch.setattr(cfg, "scene_graph_workspaces", "default")
    monkeypatch.setattr(cfg, "scene_studio_workspaces", "default")
    monkeypatch.setattr(cfg, "scene_render_workspaces", "default")
    monkeypatch.setattr(cfg, "experiment_workspaces", "default")
    monkeypatch.setattr(cfg, "project_budget_cny", 100.0)

    eb.set_fault_hook(None)
    eb.clear_tts_call_log()

    seeded = await demo6b.seed("CUP6BTST")
    yield {
        "client": web_env["client"],
        "sf": web_env["session_factory"],
        "out_dir": out_dir,
        "project_id": "CUP6BTST",
        "exp_id": seeded["experiment_id"],
        "branch_r": seeded["branch_r"],
        "r_final_path": seeded["r_final_path"],
        "shots": seeded["shots"],
        "dry_voices": seeded["dry_voices"],
        "base": f"/api/v1/web/projects/CUP6BTST/experiments/{seeded['experiment_id']}",
    }
    eb.set_fault_hook(None)


def test_integer_cent_helpers_avoid_binary_float_drift():
    assert eb.to_cents(0.1) + eb.to_cents(0.2) == 30
    assert eb.cents_yuan(30) == 0.30
    assert eb.to_cents("2.345") == 235
    assert eb.cents_decimal(235) == Decimal("2.3500")


@pytest.mark.asyncio
async def test_main_case_quote_is_read_only_and_reports_0_1_0_videos(batch_env):
    c, base, sf = batch_env["client"], batch_env["base"], batch_env["sf"]
    res = await c.post(base + "/quote", json={})
    assert res.status_code == 200, res.text
    q = res.json()
    assert q["is_simulated"] is True
    assert q["can_confirm"] is True
    assert q["affordable"] is True
    # Fixed 12s blue-cup main case: A=0, B=1, C=0 new video actions!
    assert q["variants"]["A"]["new_video_count"] == 0
    assert q["variants"]["B"]["new_video_count"] == 1
    assert q["variants"]["C"]["new_video_count"] == 0
    # Reuses existing picked first frames (0 new images across A/B/C)!
    assert q["variants"]["A"]["new_image_count"] == 0
    assert q["variants"]["B"]["new_image_count"] == 0
    assert q["variants"]["C"]["new_image_count"] == 0
    # Only A needs 1 new dry voice (shot 1); B & C reuse all 3 dry voices (0 TTS calls)!
    assert q["variants"]["A"]["new_voice_count"] == 1
    assert q["variants"]["B"]["new_voice_count"] == 0
    assert q["variants"]["C"]["new_voice_count"] == 0
    # Total limit equals exact integer-cent sum of deduplicated actions!
    assert q["total_limit_cents"] == sum(a["limit_cents"] for a in q["actions"])
    # Quote MUST NOT create any batch, action, or usage_charge rows!
    async with sf() as db:
        assert (await db.execute(select(func.count()).select_from(ExperimentBatch))).scalar_one() == 0
        assert (await db.execute(select(func.count()).select_from(ExperimentBatchAction))).scalar_one() == 0
        assert (await db.execute(select(func.count()).select_from(UsageCharge))).scalar_one() == 1  # baseline R only


@pytest.mark.asyncio
async def test_confirm_short_by_one_cent_returns_402_and_zero_writes(batch_env):
    c, base, sf = batch_env["client"], batch_env["base"], batch_env["sf"]
    q = (await c.post(base + "/quote", json={})).json()
    short_max = eb.cents_yuan(q["total_limit_cents"] - 1)
    res = await c.post(
        base + "/confirm",
        json={
            "request_id": "short-1cent",
            "quote_id": q["quote_id"],
            "input_hash": q["input_hash"],
            "rule_version": q["rule_version"],
            "rate_version": q["rate_version"],
            "maximum_cny": short_max,
        },
    )
    assert res.status_code == 402, res.text
    async with sf() as db:
        assert (await db.execute(select(func.count()).select_from(ExperimentBatch))).scalar_one() == 0


@pytest.mark.asyncio
async def test_confirm_workspace_budget_short_by_one_cent_returns_402(batch_env):
    c, base, sf = batch_env["client"], batch_env["base"], batch_env["sf"]
    q = (await c.post(base + "/quote", json={})).json()
    # Baseline spent 0.27; set workspace monthly budget to 0.27 + total - 0.01 (1 cent short!).
    tight_budget = eb.cents_decimal(27 + q["total_limit_cents"] - 1)
    async with sf() as db:
        ws = await db.get(Workspace, "default")
        ws.monthly_budget_cny = tight_budget
        await db.commit()
    res = await c.post(
        base + "/confirm",
        json={
            "request_id": "ws-short-1cent",
            "quote_id": q["quote_id"],
            "input_hash": q["input_hash"],
            "rule_version": q["rule_version"],
            "rate_version": q["rate_version"],
            "maximum_cny": q["total_limit_cny"],
        },
    )
    assert res.status_code == 402, res.text
    async with sf() as db:
        assert (await db.execute(select(func.count()).select_from(ExperimentBatch))).scalar_one() == 0


@pytest.mark.asyncio
async def test_confirm_stale_quote_and_same_id_diff_params_return_409(batch_env):
    c, base, sf = batch_env["client"], batch_env["base"], batch_env["sf"]
    q = (await c.post(base + "/quote", json={})).json()
    stale = await c.post(
        base + "/confirm",
        json={
            "request_id": "stale-q",
            "quote_id": "0" * 64,
            "input_hash": q["input_hash"],
            "rule_version": q["rule_version"],
            "rate_version": q["rate_version"],
            "maximum_cny": q["total_limit_cny"],
        },
    )
    assert stale.status_code == 409

    # Valid confirm (inline) then replay same ID with same vs different params
    req = eb.BatchConfirmRequest(
        request_id="idem-batch-1",
        quote_id=q["quote_id"],
        input_hash=q["input_hash"],
        rule_version=q["rule_version"],
        rate_version=q["rate_version"],
        maximum_cny=q["total_limit_cny"],
    )
    first = await eb.confirm_batch("CUP6BTST", batch_env["exp_id"], req, execute_inline=True)
    replay = await eb.confirm_batch("CUP6BTST", batch_env["exp_id"], req, execute_inline=True)
    assert replay["id"] == first["id"]
    diff_req = eb.BatchConfirmRequest(**{**req.model_dump(), "maximum_cny": q["total_limit_cny"] + 1.0})
    with pytest.raises(Exception, match="其他批次参数"):
        await eb.confirm_batch("CUP6BTST", batch_env["exp_id"], diff_req, execute_inline=True)


@pytest.mark.asyncio
async def test_missing_baseline_receipt_keeps_history_paid_null(batch_env):
    c, base, sf = batch_env["client"], batch_env["base"], batch_env["sf"]
    async with sf() as db:
        r_ord = (await db.execute(select(SceneOrder).filter_by(branch_id=batch_env["branch_r"]))).scalar_one()
        r_ord.outcome = {**r_ord.outcome, "settled_cny": None}
        await db.commit()
    q = (await c.post(base + "/quote", json={})).json()
    assert q["history_paid_cny"] is None
    assert q["unknowns"]
    # New batch total limit is still deterministic so it can be quoted!
    assert q["total_limit_cents"] > 0


@pytest.mark.asyncio
async def test_cross_workspace_cannot_quote_or_list_batches(batch_env):
    tok = context.set_current(context.Principal(workspace_id="other", user_id="u2", username="u2"))
    try:
        with pytest.raises(LookupError):
            await eb.quote_experiment("CUP6BTST", batch_env["exp_id"])
        with pytest.raises(LookupError):
            await eb.list_batches("CUP6BTST", batch_env["exp_id"])
    finally:
        context.reset_current(tok)
