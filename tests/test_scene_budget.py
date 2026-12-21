import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import select

from config.settings import get_settings
from db.models import SceneOrder, UsageCharge, Workspace
from services.accounts import usage
from services.generation import scene_budget as budget, scene_render as render, scene_store as store
from services.generation.gate import get_generation_queue
from tests.scene_jobs import PID, ROOT, body, job, quotes, reserve, sample_media  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def workspace(job, amount):
    async with job["session_factory"]() as db:
        db.add(Workspace(id="default", name="test", monthly_budget_cny=Decimal(str(amount))))
        await db.commit()


async def test_read_only_dual_quotes_and_reuse(job):
    d = await quotes(job)
    a, b = d["per_shot"], d["whole_scene"]
    assert a["input_hash"] == b["input_hash"] and a["quote_id"] != b["quote_id"]
    assert [x["source"] for x in a["steps"]] == ["picked", "tail"]
    assert a["breakdown_cny"]["video"] == b["breakdown_cny"]["video"] == 4.84
    assert a["history_cny"] == 1.5 and b["retry_limit"] == 0
    assert len([x for x in b["actions"] if x["kind"] == "video"]) == 1
    assert d["combined"]["total_cny"] == 10.43
    reuse = (await quotes(job, "refresh"))["per_shot"]
    assert all(s["reuse"] for s in reuse["steps"]) and reuse["total_cny"] == 0
    async with job["session_factory"]() as db:
        for cls in SceneOrder, UsageCharge:
            assert not (await db.execute(select(cls))).scalars().all()


@pytest.mark.parametrize("funds", [0, 5.08, 5.09])
async def test_quota_boundary(job, funds):
    await workspace(job, funds)
    q = await quotes(job)
    assert not q["combined"]["affordable"]
    if funds < 5.09:
        with pytest.raises(usage.QuotaExceeded):
            await reserve(job, "whole_scene")
        assert (await usage.summary())["spent_cny"] == 0
    else:
        row, ticket = await reserve(job, "whole_scene")
        assert (await usage.summary())["remaining_cny"] == 0
        cancelled = await render.cancel(PID, row.id)
        assert cancelled["status"] == "cancelled" and cancelled["released_cny"] == 5.09
        await render.run(row, ticket)
        assert (await usage.summary())["remaining_cny"] == 5.09


@pytest.mark.parametrize(
    "change",
    [
        {"maximum_cny": 5.08},
        {"version": "stale"},
        {"input_hash": "a" * 64},
        {"quote_id": "b" * 64},
        {"revision": 1},
    ],
)
async def test_confirm_guard(job, change):
    q = (await quotes(job))["whole_scene"]
    result = await job["client"].post(f"{ROOT}/branches/{job['bid']}/renders", json=body(q, **change))
    assert result.status_code == (402 if "maximum_cny" in change else 409)
    assert (await usage.summary())["spent_cny"] == 0


async def test_replay_and_queue_reprice(job, monkeypatch):
    q = (await quotes(job))["whole_scene"]
    req = budget.Confirm(**body(q))
    row, ticket = await budget.reserve(PID, job["bid"], req)
    repeat, none = await budget.reserve(PID, job["bid"], req)
    assert repeat.id == row.id and none is None
    with pytest.raises(store.Conflict):
        await budget.reserve(PID, job["bid"], req.model_copy(update={"maximum_cny": 7.0}))
    monkeypatch.setattr(get_settings(), "scene_mock_whole_usd_per_sec", 0.2)
    await render.run(row, ticket)
    final = await budget.get(PID, row.id)
    assert final["status"] == "expired" and final["settled_cny"] == 0
    assert all(a["state"] == "released" for a in final["actions"])


async def test_concurrent_replay_and_limit(job):
    req = budget.Confirm(**body((await quotes(job))["whole_scene"]))
    pairs = await asyncio.gather(*(budget.reserve(PID, job["bid"], req) for _ in range(3)))
    assert len({p.id for p, _ in pairs}) == 1
    assert sum(bool(t) for _, t in pairs) == 1
    with pytest.raises(store.Conflict):
        await reserve(job)
    row, ticket = next(pair for pair in pairs if pair[1])
    await render.cancel(PID, row.id)
    get_generation_queue().drop(ticket)
    assert (await usage.summary())["spent_cny"] == 0


async def test_project_limit_and_disabled_sandbox(job, monkeypatch):
    monkeypatch.setattr(get_settings(), "project_budget_cny", 6.58)
    with pytest.raises(usage.QuotaExceeded):
        await reserve(job, "whole_scene")
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "0")
    with pytest.raises(LookupError):
        await quotes(job)
    assert not get_generation_queue().holds(PID)


async def test_workspace_visibility_and_unavailable_rates(job, monkeypatch):
    from services.accounts import context

    monkeypatch.setattr(get_settings(), "scene_mock_whole_usd_per_sec", 0)
    plan = await quotes(job)
    assert not plan["whole_scene"]["affordable"] and "combined" not in plan
    assert plan["per_shot"]["affordable"]
    row, ticket = await reserve(job)
    token = context.set_current(context.Principal("another"))
    try:
        assert not budget.enabled()
        for call in (budget.get, render.cancel, render.resume):
            with pytest.raises(LookupError):
                await call(PID, row.id)
        with pytest.raises(LookupError):
            await quotes(job)
    finally:
        context.reset_current(token)
        await render.cancel(PID, row.id)
        get_generation_queue().drop(ticket)


async def test_missing_picked_frame_blocks_both_plans(job):
    from pathlib import Path

    (Path(job["output_dir"]) / PID / "0.png").unlink()
    plan = await quotes(job)
    assert set(plan) == {"whole_scene", "per_shot"}
    assert all("unavailable" in v for v in plan.values())
    assert (await usage.summary())["spent_cny"] == 0
