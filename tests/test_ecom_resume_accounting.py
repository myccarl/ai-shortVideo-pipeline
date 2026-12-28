"""Job-level holds, pending speech and affordable groups under repeated resumes."""
import asyncio
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from db.models import UsageCharge
from pipeline.ecommerce_video import audio
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.models import Shot
from services.accounts import usage
from services.accounts.context import Principal, reset_current, set_current
from services.ecom import web_jobs
from tests.test_ecom_web import _png
from tests.test_workspaces import W, _customer, env, web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _charges(env, ws, ref):
    async with env["session_factory"]() as db:
        q = select(UsageCharge).filter_by(kind="ecom", workspace_id=ws, ref_id=ref).order_by(UsageCharge.id)
        return [(row.status, row.amount_cny) for row in (await db.execute(q)).scalars().all()]


@pytest.mark.parametrize("rollover", [False, True])
async def test_resume_after_settlement_loss_no_additive_reserve(env, rollover):
    ws, _ = await _customer(env["client"], "续跑", "maker", 15)
    tok = set_current(Principal(ws, user_id="maker"))
    ref = "web-hold"
    try:
        await usage.reserve("ecom", ref, 15)
        if rollover:
            async with env["session_factory"]() as db:
                row = (await db.execute(select(UsageCharge).filter_by(ref_id=ref))).scalar_one()
                row.created_at = usage.month_start() - timedelta(hours=1)
                await db.commit()
            await usage.reserve("project", "other", 0.083)
            with pytest.raises(usage.QuotaExceeded):
                await usage.reserve_ecom_resume(ref, 15, .082, title="跨月")
            assert await _charges(env, ws, ref) == [("reserved", 15)]
            await usage.release("project", "other")
        for _ in range(2):
            await usage.reserve_ecom_resume(ref, 15, .082, title="原作业")
            expected = [("settled", Decimal("0.082")), ("reserved", Decimal("14.918"))]
            assert await _charges(env, ws, ref) == (expected if rollover else [("reserved", 15)])
        await usage.settle("ecom", ref, 1.082)
        with pytest.raises(usage.QuotaExceeded):
            await usage.reserve_ecom_resume(ref, 15, .082, title="过时断点")
        await usage.reserve_ecom_resume(ref, 15, 1.082, title="下一轮")
        await usage.settle("ecom", ref, 1.082)
        assert sum(amount for _, amount in await _charges(env, ws, ref)) == Decimal("1.082")
    finally:
        reset_current(tok)


@pytest.mark.parametrize("interrupted", [True, False])
async def test_pending_voice_rechecked_under_job_lock_before_any_hold(env, monkeypatch, interrupted):
    client = env["client"]
    ws, headers = await _customer(client, "冷启动", "maker", 15)
    tok = set_current(Principal(ws, user_id="maker"))
    try:
        inputs = [("cup.png", _png())]
        job = web_jobs.create_job(web_jobs.validate_request(title="杯", details="杯", images=inputs), inputs)
        web_jobs._update_state(job, status="running" if interrupted else "failed")
        file = web_jobs.job_dir(job) / "manifest.json"
        shots = [{"voice_receipt": {"session_id": "paid"}}, {"voice_pending": {"session_id": "waiting"}}]
        file.write_text(json.dumps({"script": {"shots": shots}}))
        await usage.reserve("ecom", job, 15)
    finally:
        reset_current(tok)
    url = f"{W}/ecom/jobs/{job}"
    monkeypatch.setattr(usage, "reserve_ecom_resume", lambda *a, **kw: pytest.fail("reserved before review"))
    initial = (await client.get(url, headers=headers)).json()
    assert initial["voice_pending"] and not initial["resumable"]
    assert "镜头 2" in initial["error"] and "waiting" in initial["error"] and "paid" not in initial["error"]
    responses = await asyncio.gather(*(client.post(url + "/resume", headers=headers) for _ in range(5)))
    assert all(r.status_code == 409 for r in responses)
    assert await _charges(env, ws, job) == [("reserved", 15)]
    assert job not in web_jobs._TASKS


@pytest.mark.parametrize("budget", [.08, .0829])
async def test_voice_checks_whole_pending_group_before_first_send(tmp_path, monkeypatch, budget):
    ledger = CostLedger(budget=budget)
    ledger.add("llm", .08, "已结算")
    def unexpected(**kw):
        pytest.fail("TTS called on an unaffordable group")
    monkeypatch.setattr(audio, "synthesize_with_fallback", unexpected)
    monkeypatch.setattr(CostLedger, "tts_cost", staticmethod(lambda chars: .001))
    shots = [Shot(index=i, role="hook", type="hero", narration="口播") for i in range(3)]
    with pytest.raises(ValueError, match="预算"):
        await audio.synthesize_shots(shots, tmp_path, ledger)
    assert ledger.total == .08 and not any(s.voice_pending for s in shots)
