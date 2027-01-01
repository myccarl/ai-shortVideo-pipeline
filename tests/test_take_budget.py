"""4c purchase contracts. Only local fixtures, including the video provider."""
import asyncio
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from api import web_api
from config.settings import get_settings
from db.models import UsageCharge, WebProject, Workspace
from layers.L3_visual import image_to_video as i2v
from layers.L3_visual.image_to_video import generate_clip as real_loop
from layers.L3_visual.providers import registry
from services.accounts import usage
from services.generation import take_budget as tb, take_review
from services.generation.gate import GenerationQueue
from tests.test_frame_review import setup
from tests.test_product_subjects import pipeline_spy as pipeline_spy
from tests.test_web_api import web_env as web_env

pytestmark = pytest.mark.asyncio
BODY = dict(action="regenerate", note="暖色", candidates=2)


async def ready(env, picked=False):
    c, _, url, frames = await setup(env)
    if picked:
        await c.post(frames, json={"n": 1})
        await c.post(frames+"/pick", json={"n": 1})
    assert (await c.post(url+"/generate")).is_success
    return c, url, url+"/clips/0"


async def confirm(c, clip, body=BODY, request="buy"):
    response = await c.post(clip+"/take-quote", json=body)
    assert response.status_code == 200, response.text
    q = response.json()
    return q, dict(body, request_id=request, quote_id=q["quote_id"], max_cost_cny=q["total_cny"])


async def receipt(c, url, response):
    assert response.status_code == 202, response.text
    data = (await c.get(url+"/take-batches/"+response.json()["batch_id"])).json()
    assert "/tmp/" not in str(data) and "output_dir" not in str(data)
    return data


async def test_exact_cap_reprice_idempotency_and_no_multiplication(web_env, pipeline_spy):
    c, url, clip = await ready(web_env, picked=True)
    cfg = get_settings()
    pipeline_spy.setattr(cfg, "first_frame_candidates", 4)
    pipeline_spy.setattr(cfg, "video_candidates", 3)
    spy = AsyncMock(wraps=registry.generate_video)
    pipeline_spy.setattr(registry, "generate_video", spy)
    q, body = await confirm(c, clip)
    assert q["source"] == "picked" and q["image_cny"] == q["retry_cny"] == q["compose_cny"] == 0
    assert q["total_cny"] == round(q["video_cny"] + q["review_cny"], 2)
    budget = round(q["spent_cny"]+q["reserved_cny"]+q["total_cny"], 2)
    pipeline_spy.setattr(cfg, "project_budget_cny", budget-.01)
    low, proposal = await confirm(c, clip)
    assert not low["affordable"]
    assert (await c.post(clip+"/review", json=proposal)).status_code == 402
    pipeline_spy.setattr(cfg, "project_budget_cny", budget)
    q, body = await confirm(c, clip)
    assert q["affordable"] and q["project_remaining_cny"] == q["total_cny"]
    assert (await c.post(clip+"/review", json={**body, "max_cost_cny": q["total_cny"]-.01})).status_code == 402
    assert (await c.post(clip+"/review", json={**body, "candidates": 3})).status_code == 409
    old = cfg.vl_critic_cost_cny
    pipeline_spy.setattr(cfg, "vl_critic_cost_cny", old+.01)
    assert (await c.post(clip+"/review", json=body)).status_code == 409
    pipeline_spy.setattr(cfg, "vl_critic_cost_cny", old)
    spy.assert_not_called()
    batch = await receipt(c, url, await c.post(clip+"/review", json=body))
    assert batch["status"] == "done" and batch["settled_cny"] == q["total_cny"]
    assert (await c.post(clip+"/review", json=body)).json()["replayed"]
    assert (await c.post(clip+"/review", json={**body, "note": "另一个"})).status_code == 409
    assert spy.await_count == 2 and all(not call.kwargs["allow_fallback"] for call in spy.await_args_list)
    assert len({call.kwargs["image_path"] for call in spy.await_args_list}) == 1
    versions = (await c.get(url)).json()["shots"][0]["versions"][1:]
    assert all(v["inputs"]["first_frame"] == "picked:#1" for v in versions)
    assert len({v["url"] for v in versions}) == 2
    assert len({r["id"] for r in batch["receipts"]}) == 4
    assert (await c.get(url+"/graph-check")).json()["ok"]


async def test_partial_return_review_failure_and_release(web_env, pipeline_spy):
    c, url, clip = await ready(web_env)
    q, body = await confirm(c, clip, dict(BODY, candidates=3, retries_per_take=1))
    real = registry.generate_video
    calls = []

    async def partial(**kwargs):
        calls.append(kwargs["output_path"])
        if len(calls) == 2:
            raise RuntimeError("secret vendor error")
        return await real(**kwargs)

    pipeline_spy.setattr(registry, "generate_video", partial)
    pipeline_spy.setattr(take_review, "extract_video_keyframes", lambda *args, **kw: [])
    batch = await receipt(c, url, await c.post(clip+"/review", json=body))
    assert batch["status"] == "partial" and batch["failed"] == [2]
    assert [v["slot"] for v in batch["versions"]] == [1, 3]
    assert batch["settled_cny"] == round(q["image_cny"] + 3*q["rates"]["image_check"] + 2*q["rates"]["video"], 2)
    assert batch["released_cny"] > q["retry_cny"] and len(calls) == 3
    shot = (await c.get(url)).json()["shots"][0]
    assert shot["take_ranking"]["order"] == []
    assert shot["versions"][-1]["evaluation"]["status"] == "manual"
    assert "secret" not in str(batch)
    from services.generation import selections
    project = url.split("/")[-1]
    review = (await web_api._get_state_store().get("web:" + project)).payload["pending_visual_clip_review"]
    await selections.present(project, 0, review, "video", "partial", [2, 3])
    shown = await selections._lookup(project, presentation_id="partial", kind="show")
    assert float(shown.cost) == batch["settled_cny"]
    assert (await c.get(url+"/graph-check")).json()["ok"]


async def test_chain_retry_is_independent_and_version_rollback(web_env, pipeline_spy):
    pipeline_spy.setattr(get_settings(), "first_frame_strategy", "chain")
    c, url, first = await ready(web_env)
    assert (await c.post(first+"/review", json={"action": "continue"})).is_success
    clip = url+"/clips/1"
    q, body = await confirm(c, clip, dict(BODY, retries_per_take=1))
    assert q["source"] == "chain" and q["chained_from"] == 1 and not q["image_cny"]
    original = take_review.inspect
    seen = []

    async def review(run, path, prompt, tail):
        data = await original(run, path, prompt, tail)
        seen.append((bool(tail), data.get("continuity")))
        if len(seen) == 1:
            data["artifact"] = True
        return data

    pipeline_spy.setattr(take_review, "inspect", review)
    batch = await receipt(c, url, await c.post(clip+"/review", json=body))
    assert batch["status"] == "done" and seen == [(True, 82), (False, None), (True, 82)]
    assert len([r for r in batch["receipts"] if r["kind"] == "video"]) == 3
    assert 0 < batch["released_cny"] < q["retry_cny"]
    shot = (await c.get(url)).json()["shots"][1]
    assert not shot["take_ranking"]
    assert [v["chained_from"] for v in shot["versions"]] == [1, None, 1]
    assert shot["versions"][1]["inputs"]["first_frame"] == "fresh"
    for n in (2, 3, 1):
        selected = await c.post(clip+f"/versions/{n}/select")
        assert selected.is_success
        assert bool(selected.json()["shots"][1]["first_frame_url"]) == (n == 2)
        assert (await c.get(url+"/graph-check")).json()["ok"]


async def test_queue_cancel_and_recovery_of_outstanding_submission(web_env, pipeline_spy):
    c, url, clip = await ready(web_env)
    q, body = await confirm(c, clip)
    queue = GenerationQueue(capacity=1)
    pipeline_spy.setattr(web_api, "get_generation_queue", lambda: queue)
    async with queue.slot("other"):
        task = asyncio.create_task(c.post(clip+"/review", json=body))
        for _ in range(100):
            batch = await tb.find(url.split("/")[-1], request_id="buy")
            if batch and batch.id in web_api._waiters:
                break
            await asyncio.sleep(.01)
        cancelled = await c.post(url+"/take-batches/"+batch.id+"/cancel")
        assert cancelled.json()["billing_status"] == "released"
        assert cancelled.json()["released_cny"] == q["total_cny"]
        assert (await asyncio.wait_for(task, 2)).is_success
    assert not queue.holds(url.split("/")[-1])
    proj = await web_api._load_project_or_404(url.split("/")[-1])
    batch = await tb.reserve(proj, q, "crash", "key", q["total_cny"])
    await tb.checkpoint(batch, status="running")
    run = tb.Run(batch)
    run.slot = 1
    await run.begin("image")
    await run.image_ready()
    pipeline_spy.setattr(get_settings(), "take_budget_enabled", False)
    await tb.recover()
    await tb.recover()
    interrupted = await tb.find(proj.id, id=batch.id)
    assert interrupted.status == "interrupted" and interrupted.outcome["billing_status"] == "unverified"
    assert interrupted.outcome["settled_cny"] == q["rates"]["image"] + q["rates"]["image_check"]
    assert len((await c.get(url)).json()["shots"][0]["versions"]) == 1


async def test_competing_holds_and_workspace_isolation(web_env):
    async with web_env["session_factory"]() as db:
        db.add(Workspace(id="default", name="default", monthly_budget_cny=Decimal("2.99")))
        for n in ("p1", "p2"):
            db.add(WebProject(id=n, conversation_id="web:"+n, workspace_id="default", status="reviewing"))
        await db.commit()
    plan = dict(total_cny=1.50, affordable=True, action="regenerate", index=0)
    tasks = [tb.reserve(await web_api._load_project_or_404(p), plan, "same", "x", 1.50) for p in ("p1","p2")]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert sum(isinstance(r, usage.QuotaExceeded) for r in results) == 1
    batch = next(r for r in results if not isinstance(r, BaseException))
    other = "p2" if batch.project_id == "p1" else "p1"
    assert (await web_env["client"].get(f"/api/v1/web/projects/{other}/take-batches/{batch.id}")).status_code == 404
    await tb.finish(batch, "cancelled")
    async with web_env["session_factory"]() as db:
        row = (await db.execute(select(UsageCharge))).scalar_one()
        assert row.status == "released" and not row.amount_cny


async def test_real_loop_never_multiplies_or_falls_back(web_env, pipeline_spy):
    """Use the production loop with local image/video adapters and a failed critic."""
    from types import SimpleNamespace
    from tests.test_ecom_web import _png
    from layers.L3_visual.providers.base import ImageResult

    c, url, clip = await ready(web_env)
    cfg = get_settings()
    for attr, value in (("first_frame_candidates", 3), ("video_candidates", 4), ("text_artifact_max_retries", 4),
                        ("consistency_max_auto_retries", 3)):
        pipeline_spy.setattr(cfg, attr, value)
    images = []
    calls = []

    async def generate(**kw):
        images.append(kw["output_path"])
        Path(kw["output_path"]).write_bytes(_png())
        return ImageResult(url="", clip_passed=False, clip_score=.1, cost_cny=0.01)

    def critic(paths, prompt):
        assert len(paths) == 3
        calls.append(paths)
        raise RuntimeError("offline")

    spy = AsyncMock(wraps=registry.generate_video)
    pipeline_spy.setattr(i2v, "generate_clip", real_loop)
    pipeline_spy.setattr(i2v, "generate_image", generate)
    pipeline_spy.setattr(i2v, "inspect_text_artifacts", lambda *_: SimpleNamespace(has_artifacts=False))
    pipeline_spy.setattr(registry, "generate_video", spy)
    pipeline_spy.setattr(take_review, "call_glm4v_multi", critic)
    q, body = await confirm(c, clip)
    batch = await receipt(c, url, await c.post(clip+"/review", json=body))
    assert batch["status"] == "done" and len(images) == len(calls) == spy.await_count == 2
    assert [r["actual_cny"] for r in batch["receipts"] if r["kind"] == "image"] == [0.01, 0.01]
    assert all(not call.kwargs["allow_fallback"] for call in spy.await_args_list)
    assert batch["billing_status"] == "unverified"
    assert all(not Path(p).exists() for paths in calls for p in paths)
    shot = (await c.get(url)).json()["shots"][0]
    assert not shot["take_ranking"]["recommended"]
    assert all(v["evaluation"]["status"] == "manual" for v in shot["versions"][1:])


async def test_all_failed_releases_without_replacing_preview(web_env, pipeline_spy):
    c, url, clip = await ready(web_env, picked=True)
    q, body = await confirm(c, clip)
    pipeline_spy.setattr(registry, "generate_video", AsyncMock(side_effect=RuntimeError("failed")))
    batch = await receipt(c, url, await c.post(clip+"/review", json=body))
    assert batch["status"] == "failed" and batch["billing_status"] == "released"
    assert batch["released_cny"] == q["total_cny"] and batch["failed"] == [1, 2]
    detail = (await c.get(url)).json()
    assert detail["status"] == "reviewing" and detail["shots"][0]["current_version"] == 1
    assert (await c.get(url+"/graph-check")).json()["ok"]


async def test_upstream_switch_invalidates_locked_quote_and_refreshes_only_dependents(web_env, pipeline_spy):
    pipeline_spy.setattr(get_settings(), "first_frame_strategy", "chain")
    c, url, first = await ready(web_env)
    for i in range(2):
        await c.post(url+f"/clips/{i}/review", json={"action":"continue"})
    second = url+"/clips/1"
    q, order = await confirm(c, second, dict(BODY, action="reshoot", rechain=True), "old")
    assert q["chained_from"] == 1
    assert (await c.post(first+"/reshoot", json={"note":"暖一点"})).is_success
    assert (await c.post(first+"/versions/2/select")).is_success
    assert (await c.post(second+"/reshoot", json=order)).status_code == 409
    q, order = await confirm(c, second, dict(BODY, action="reshoot", rechain=True), "new")
    assert q["chained_from"] == 2 and q["image_cny"] == 0
    batch = await receipt(c, url, await c.post(second+"/reshoot", json=order))
    assert batch["status"] == "done"
    detail = (await c.get(url)).json()
    assert detail["shots"][1]["current_version"] == 1
    assert all(v["chained_from"] == 2 for v in detail["shots"][1]["versions"][1:])
    assert detail["shots"][1]["take_ranking"]["recommended"] == 3
    for n in (2, 1, 3):
        chosen = (await c.post(second+f"/versions/{n}/select")).json()
        assert chosen["shots"][1]["chain_stale"] == (n == 1)
        assert (await c.get(url+"/graph-check")).json()["ok"]
    assert [i["kind"] for i in (await c.get(url+"/refresh-plan")).json()["items"]] == ["recompose"]


async def test_single_initial_plan_settles_separately_and_stale_quote_cannot_run(web_env, pipeline_spy):
    pipeline_spy.setattr(get_settings(), "video_candidates", 4)
    c, url, clip = await ready(web_env)
    q, body = await confirm(c, clip)
    assert q["max_video_calls"] == 2
    batch = await receipt(c, url, await c.post(clip+"/review", json=body))
    assert batch["status"] == "done"
    assert (await c.post(clip+"/review", json={**body, "request_id": "different"})).status_code == 409
    for i in range(2):
        await c.post(url+f"/clips/{i}/review", json={"action": "continue"})
    assert (await c.get(url)).json()["status"] == "completed"
    async with web_env["session_factory"]() as db:
        rows = (await db.execute(select(UsageCharge))).scalars().all()
        assert {r.kind for r in rows} == {"project", "clip_regen"}
        assert all(r.status == "settled" for r in rows)
        assert len({r.ref_id for r in rows}) == 2


async def test_missing_price_or_pending_submission_never_spawns_another_video(web_env, pipeline_spy):
    from layers.L3_visual.providers.base import ProviderPendingError

    c, url, clip = await ready(web_env, picked=True)
    price = get_settings().vl_critic_cost_cny
    pipeline_spy.setattr(get_settings(), "vl_critic_cost_cny", 0)
    assert (await c.post(clip+"/take-quote", json=BODY)).status_code == 409
    pipeline_spy.setattr(get_settings(), "vl_critic_cost_cny", price)
    q, body = await confirm(c, clip, dict(BODY, retries_per_take=1))
    video = AsyncMock(side_effect=ProviderPendingError("submitted"))
    pipeline_spy.setattr(registry, "generate_video", video)
    batch = await receipt(c, url, await c.post(clip+"/review", json=body))
    assert batch["billing_status"] == "unverified" and batch["receipts"][0]["state"] == "unknown"
    assert batch["settled_cny"] == q["rates"]["video"]
    assert (await c.post(clip+"/review", json=body)).json()["replayed"]
    assert video.await_count == 1


async def test_overrun_keeps_first_take_and_caps_user_hold(web_env, pipeline_spy):
    c, url, clip = await ready(web_env, picked=True)
    q, body = await confirm(c, clip)
    generate = registry.generate_video

    async def measured(**kw):
        result = await generate(**kw)
        result.cost_is_estimate = False
        result.cost_cny = q["rates"]["video"] + 1
        return result

    pipeline_spy.setattr(i2v, "generate_clip", real_loop)
    pipeline_spy.setattr(registry, "generate_video", measured)
    pipeline_spy.setattr(take_review, "call_glm4v_multi", lambda *_: "")
    batch = await receipt(c, url, await c.post(clip+"/review", json=body))
    assert batch["status"] == "partial" and batch["billing_status"] == "unverified"
    assert len(batch["receipts"]) == 1 and batch["receipts"][0]["overrun"]
    assert batch["settled_cny"] == q["rates"]["video"] < batch["receipts"][0]["actual_cny"]
    assert (await c.get(url+"/graph-check")).json()["ok"]


async def test_c15_merchant_increment_does_not_rebill_the_master(web_env):
    async with web_env["session_factory"]() as db:
        db.add(Workspace(id="default", name="default", monthly_budget_cny=Decimal("9.99")))
        await db.commit()
    await usage.reserve("ecom", "original", 8.20)
    await usage.settle("ecom", "original", 8.20)
    with pytest.raises(usage.QuotaExceeded):
        await usage.reserve("take", "S2", 1.80)
    assert (await usage.summary())["remaining_cny"] == 1.79
    async with web_env["session_factory"]() as db:
        ws = await db.get(Workspace, "default")
        ws.monthly_budget_cny = Decimal("10.00")
        await db.commit()
    await usage.reserve("take", "S2", 1.80)
    assert (await usage.summary())["remaining_cny"] == 0
    await usage.settle("take", "S2", 1.25)
    result = await usage.summary()
    assert result["spent_cny"] == 9.45 and result["remaining_cny"] == 0.55
