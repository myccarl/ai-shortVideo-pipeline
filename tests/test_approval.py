"""4d. All media and observations are isolated fixtures. No remote adapters."""
import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from api import account_api, web_api
from config.settings import get_settings
from db.models import SelectionEvent
from services.accounts import store
from services.generation import approval_policy as rules, auto_approval as auto, frame_review as fr
from services.generation import take_budget as tb
from services.generation.gate import GenerationQueue
from tests.test_frame_review import setup, shot
from tests.test_product_subjects import pipeline_spy  # noqa: F401
from tests.test_take_budget import confirm, ready
from tests.test_web_api import web_env  # noqa: F401
from tests.test_workspaces import _customer

pytestmark = pytest.mark.asyncio
ROOT = "/api/v1/web/admin/workspaces/"
FRAME = ROOT + "default/approvals/frame"
VIDEO = ROOT + "default/approvals/video"


async def admin(env):
    env["app"].include_router(account_api.router)
    await store.list_workspaces()
    return env["client"]


async def seed(env, project, stage="frame", n=100, covered=100, hits=85, ws="default", prefix="s", **kw):
    # Test-only adopted outcomes. Vary model, window and exclusions independently.
    target = rules.binding(stage)
    async with env["session_factory"]() as db:
        for i in range(n):
            key = prefix + stage + str(i)
            data = dict(workspace_id=ws, project_id=project, stage=stage, clip_index=0,
                        round_id=key, event_key=key, presentation_id=key, kind="adopt", blind=True,
                        exclusion="", source="manual", created_at=rules.now()-timedelta(minutes=1),
                        model=target["model"], rule_version=target["rule"], category="杯子",
                        snapshot=dict(review_binding=fr.digest(target), simulated=False, batch_id=key,
                                      input_hash=key, order=[1, 2], eligible=[1, 2], ranking=[1, 2],
                                      ids={"1": key+"a", "2": key+"b"}, actor="fixture", visible=False),
                        chosen=1 if i < hits else 2, recommended=1 if i < covered else None,
                        cost=1, measured=0, elapsed_ms=100)
            db.add(SelectionEvent(**{**data, **kw}))
        await db.commit()


def fixture_images(patch, scores=(94, 84)):
    async def evaluate(record, prompt, products, character):
        record.pop("simulated", None)
        v = scores[(record["n"]-1) % len(scores)]
        return dict(status="eligible", total=v, valid=True, artifact=False, product=v, quality=v, match=v,
                    character=95, products=[dict(id=p["id"], version=p["version"], title=p["title"], score=v)
                                             for p in products], model=rules.binding("frame")["reviewer"],
                    rule_version=fr.RULE, product_threshold=get_settings().product_consistency_threshold,
                    reasons=["fixture"], calls=3, elapsed_ms=2, estimated_cny=.75, actual_cny=None)
    patch.setattr(fr, "evaluate", evaluate)


async def enable(env, url, stage="frame", **settings):
    c = await admin(env)
    path = FRAME if stage == "frame" else VIDEO
    await seed(env, url.split("/")[-1], stage)
    assert (await c.put(path, json=dict(revision=0, mode="observe"))).is_success
    r = await c.put(path, json=dict(revision=1, mode="auto", calibrated=True, **settings))
    assert r.is_success, r.text


async def test_default_permissions_thresholds_scope_and_rolling_window(web_env):
    c = await admin(web_env)
    ws, headers = await _customer(c, "审核组", "qa4d")
    c, _, url, frames = await setup(web_env)
    pid = url.split("/")[-1]
    r = (await c.get(FRAME)).json()
    assert r["policy"]["mode"] == "off" and r["evidence"]["agreement_ci"] is None
    assert (await c.post(frames, json={"n": 2})).is_success
    assert not (await c.get(FRAME)).json()["items"]
    for method, path, data in [("GET", FRAME, None), ("PUT", FRAME, dict(revision=0, mode="observe")),
                               ("POST", FRAME+"/1/inspect", {"result": "mismatch"})]:
        assert (await c.request(method, path, json=data, headers=headers)).status_code == 403
    assert (await c.get(ROOT+"gone/approvals/frame")).status_code == 404
    assert (await c.put(FRAME, json=dict(mode="auto", revision=0, calibrated=True))).status_code == 409
    assert (await c.put(FRAME, json=dict(mode="observe", revision=0, sample_percent=9))).status_code == 422
    assert (await c.put(FRAME, json=dict(mode="observe", revision=0))).is_success
    await seed(web_env, pid, n=99)
    for i, kw in enumerate([dict(source="policy"), dict(blind=False), dict(exclusion="simulated"),
                             dict(created_at=rules.now()-timedelta(days=31)), dict(model="old"),
                             dict(rule_version="old"), dict(snapshot={"simulated": True})]):
        await seed(web_env, pid, n=1, prefix=str(i), **kw)
    body = dict(revision=1, mode="auto", calibrated=True)
    assert (await c.put(FRAME, json=body)).status_code == 409
    assert (await c.get(FRAME)).json()["evidence"]["samples"] == 99
    await seed(web_env, pid, n=1, prefix="last", hits=0)
    stats = (await c.get(FRAME)).json()["evidence"]
    assert stats["agreement"] == .85 and stats["ready"] and stats["agreement_ci"][0] < .85
    assert (await c.put(FRAME, json={**body, "calibrated": False})).status_code == 409
    assert (await c.put(FRAME, json=body)).is_success
    assert (await c.put(FRAME, json=body)).status_code == 409
    assert (await c.get(VIDEO)).json()["evidence"]["samples"] == 0
    assert (await c.get(ROOT+ws+"/approvals/frame")).json()["evidence"]["samples"] == 0
    await seed(web_env, pid, n=1, prefix="miss", hits=0)
    assert (await c.get(FRAME)).json()["policy"]["mode"] == "paused"


async def test_observe_blind_no_write_or_retry_then_manual_adoption(web_env, pipeline_spy):
    c = await admin(web_env)
    c, _, url, frames = await setup(web_env)
    fixture_images(pipeline_spy)
    assert (await c.put(FRAME, json=dict(revision=0, mode="observe"))).is_success
    await c.post(frames, json={"n": 2, "blind": True})
    d = await shot(c, url)
    assert not d["frame_pick"] and not d["frame_ranking"]
    log = (await c.get(FRAME)).json()
    row = log["items"][0]
    assert log["would_pass"] == 1
    assert row["kind"] == "observe" and row["details"]["would_pass"]
    assert (await c.post(url+"/clips/0/presentations",
                         json=dict(stage="frame", presentation_id="a", order=[1,2]))).is_success
    await c.post(frames+"/pick", json=dict(n=1, presentation_id="a"))
    await c.post(url+"/generate")
    assert (await c.get(FRAME)).json()["evidence"]["hits"] == 1


async def test_auto_pick_override_inspection_and_emergency_stop(web_env, pipeline_spy):
    c, _, url, frames = await setup(web_env)
    await enable(web_env, url, sample_percent=100)
    fixture_images(pipeline_spy)
    for _ in range(2):
        await c.post(frames, json={"n": 2, "request_id": "same"})
    d = await shot(c, url)
    assert d["frame_pick"] == 1 and d["approval"]["frame"]["chosen"] == 1
    report = (await c.get(FRAME+"?samples_only=true")).json()
    assert report["sampled"] == len(report["items"]) == 1
    row = report["items"][0]
    assert row["details"]["margin"] == 10 and "/tmp/" not in str(row)
    path = FRAME+"/"+str(row["id"])
    assert (await c.get(path+"/media")).is_success
    assert (await c.get(path+"/media?ref=0")).is_success
    assert (await c.get(path+"/media?ref=1")).status_code == 404
    assert (await c.get(path.replace("/frame/", "/video/")+"/media")).status_code == 404
    assert (await c.post(frames+"/pick", json=dict(n=2))).is_success
    assert (await shot(c, url))["approval"]["frame"]["veto"]
    r = await c.post(path+"/inspect", json={"result": "mismatch", "note": "颜色错误"})
    assert r.json()["mode"] == "paused"
    assert (await c.post(path+"/inspect", json={"result": "accepted"})).status_code == 409
    log = (await c.get(FRAME)).json()
    assert log["reviewed"] == 1
    assert log["counts"]["override"] == log["counts"]["mismatch"] == log["counts"]["pause"] == 1
    assert (await shot(c, url))["frame_pick"] == 2
    assert (await c.put(FRAME, json={"revision": 3, "mode": "off"})).is_success
    assert (await c.get(FRAME)).json()["sampled"] == 1


@pytest.mark.parametrize("cap,expected", [(0,2), (1.90,4)])
async def test_low_score_single_extra_round_only_with_consent(web_env, pipeline_spy, cap, expected):
    c, _, url, frames = await setup(web_env)
    await enable(web_env, url, retry_enabled=True, extra_limit_cny=2)
    fixture_images(pipeline_spy, (86, 72))
    for _ in range(2):
        await c.post(frames, json=dict(n=2, extra_max_cny=cap, request_id="one"))
    d = await shot(c, url)
    assert len(d["frame_options"]) == expected and not d["frame_pick"]
    counts = (await c.get(FRAME)).json()["counts"]
    assert counts.get("retry", 0) == (1 if cap else 0) and counts["manual"] == 1


async def test_retry_budget_and_guardrails(web_env, pipeline_spy):
    c, _, url, frames = await setup(web_env)
    await enable(web_env, url, retry_enabled=True, extra_limit_cny=2)
    fixture_images(pipeline_spy, (86, 72))
    pipeline_spy.setattr(get_settings(), "project_budget_cny", 3.79)
    await c.post(frames, json=dict(n=2, extra_max_cny=1.9, request_id="cap"))
    assert len((await shot(c, url))["frame_options"]) == 2
    assert (await c.get(FRAME)).json()["items"][0]["details"]["reason"] == "预算不足"
    pipeline_spy.setattr(get_settings(), "glm_vision_model", "other")
    assert (await c.get(FRAME)).json()["policy"]["mode"] == "paused"


async def test_queue_switch_and_veto(web_env, pipeline_spy):
    c, _, url, frames = await setup(web_env)
    await enable(web_env, url)
    fixture_images(pipeline_spy)
    queue = GenerationQueue(capacity=1)
    pipeline_spy.setattr(web_api, "get_generation_queue", lambda: queue)
    async with queue.slot("other"):
        task = asyncio.create_task(c.post(frames, json={"n": 2}))
        for _ in range(150):
            if queue.holds(url.split("/")[-1]):
                break
            await asyncio.sleep(.01)
        assert queue.holds(url.split("/")[-1])
        assert (await c.put(FRAME, json=dict(mode="off", revision=2))).is_success
    assert (await asyncio.wait_for(task, 5)).is_success
    assert not (await shot(c, url))["frame_pick"]
    assert (await c.get(FRAME)).json()["items"][0]["kind"] == "manual"


def fixture_videos(patch, points):
    annotate = tb.Run.annotate

    def scripted(self, take, path):
        annotate(self, take, path)
        target = rules.binding("video")
        take["inputs"]["model"] = target["model"]
        take["evaluation"].update(model=target["reviewer"], total=points[self.slot-1])
    patch.setattr(tb.Run, "annotate", scripted)


@pytest.mark.parametrize("points,extra", [((96, 78), False), ((86, 72), True)])
async def test_video_controlled_pick_and_one_repeat(web_env, pipeline_spy, points, extra):
    c, url, clip = await ready(web_env, picked=True)
    await enable(web_env, url, "video", retry_enabled=True, extra_limit_cny=30)
    fixture_videos(pipeline_spy, points)
    q, body = await confirm(c, clip)
    if extra:
        body["extra_max_cny"] = q["total_cny"]
    assert (await c.post(clip+"/review", json=body)).is_success
    detail = (await c.get(url)).json()
    d = detail["shots"][0]
    report = (await c.get(VIDEO)).json()
    assert detail["status"] == "reviewing" and not detail["final_video"]
    assert (await c.get(url+"/graph-check")).json()["ok"]
    if extra:
        assert len(d["versions"]) == 5 and report["counts"]["retry"] == 1
        assert report["counts"]["manual"] == 1
    else:
        assert report["counts"]["pass"] == 1 and d["current_version"] == 2
        assert (await c.post(clip+"/versions/3/select")).is_success
        assert (await c.get(VIDEO)).json()["counts"]["override"] == 1


async def test_video_blind_separate_real_decision(web_env, pipeline_spy):
    c, url, clip = await ready(web_env)
    await admin(web_env)
    fixture_videos(pipeline_spy, (96, 78))
    assert (await c.put(VIDEO, json=dict(mode="observe", revision=0))).is_success
    q, body = await confirm(c, clip, dict(action="regenerate", candidates=2, note="光", blind=True))
    assert (await c.post(clip+"/review", json={**body, "blind": False})).status_code == 409
    assert (await c.post(clip+"/review", json=body)).is_success
    d = await shot(c, url)
    assert d["current_version"] == 3 and not d["take_ranking"]
    assert all(v["blind"] and v["evaluation"] is None for v in d["versions"][1:])
    assert (await c.post(clip+"/presentations", json=dict(stage="video", presentation_id="b", order=[2,3]))).is_success
    assert (await c.post(clip+"/versions/2/select", json=dict(presentation_id="b"))).is_success
    for i in range(2):
        assert (await c.post(url+f"/clips/{i}/review", json=dict(action="continue"))).is_success
    assert (await c.get(VIDEO)).json()["evidence"]["hits"] == 1
    assert not (await c.get(FRAME)).json()["evidence"]["samples"]


async def test_incomplete_stale_or_veto_never_changes_pick(web_env, pipeline_spy):
    c, _, url, frames = await setup(web_env)
    await enable(web_env, url)
    fixture_images(pipeline_spy)
    control = url+"/clips/0/approval/frame"
    assert (await c.post(control+"?veto=true")).is_success
    await c.post(frames, json={"n":2})
    assert not (await shot(c, url))["frame_pick"]
    assert (await c.post(control+"?veto=false")).is_success
    pipeline_spy.setattr(auto, "unchanged", lambda *_: False)
    await c.post(frames, json={"n":2})
    assert not (await shot(c, url))["frame_pick"]
    assert (await c.get(FRAME)).json()["items"][0]["details"]["reason"] == "输入已变化"


async def test_margin_partial_bad_score_and_disqualifiers():
    e = dict(status="eligible", total=90, start=92, middle=89, end=89, artifact=False)
    rows = [dict(n=1, batch="b", comparison_id="c", evaluation=e),
            dict(n=2, batch="b", comparison_id="c", evaluation={**e, "total": 80})]

    def reason():
        return auto.score(rows, "video", rules.Settings().model_dump(), [], None)[0]

    assert reason() == ""
    rows[1]["evaluation"]["total"] = 80.01
    assert "领先" in reason()
    for item in ({"artifact": True}, {"start": None}, {"total": float("nan")}, {"status": "manual"}):
        rows[1]["evaluation"] = {**e, **item}
        assert reason()
    rows[1]["evaluation"] = {**e, "total": 80}
    rows[1]["first_frame_source"] = "chain"
    assert "接拍" in reason()
    rows[1]["comparison_id"] = "d"
    assert "输入" in reason()


async def test_unverified_usage_pauses_without_rebuying(web_env, pipeline_spy):
    from layers.L3_visual.providers import registry
    from layers.L3_visual.providers.base import ProviderPendingError
    c, url, clip = await ready(web_env)
    await enable(web_env, url, "video")
    video = AsyncMock(side_effect=ProviderPendingError("pending"))
    pipeline_spy.setattr(registry, "generate_video", video)
    _, body = await confirm(c, clip)
    await c.post(clip+"/review", json=body)
    assert (await c.get(VIDEO)).json()["policy"]["reason"] == "计费异常"
    assert video.await_count == 1


async def test_coverage_floor_and_exclusion_of_simulated_choices(web_env, pipeline_spy):
    c = await admin(web_env)
    c, _, url, frames = await setup(web_env)
    await seed(web_env, url.split("/")[-1], covered=89, hits=89)
    assert not (await c.get(FRAME)).json()["evidence"]["ready"]
    assert (await c.put(FRAME, json=dict(mode="observe", revision=0))).is_success
    assert (await c.post(frames, json={"n":4})).is_success
    assert not (await shot(c, url))["frame_pick"]
    assert (await c.get(FRAME)).json()["items"][0]["details"]["simulated"]


async def test_disabled_tracking_halts_after_observation_and_cross_workspace_access(web_env, pipeline_spy):
    c, _, url, frames = await setup(web_env)
    await enable(web_env, url)
    fixture_images(pipeline_spy)
    _, headers = await _customer(c, "跨区", "other4d")
    assert (await c.post(url+"/clips/0/approval/frame?veto=true", headers=headers)).status_code == 404
    assert (await c.post(frames, json=dict(n=2, extra_max_cny=1.9))).status_code == 409
    pipeline_spy.setattr(get_settings(), "selection_tracking_enabled", False)
    await c.post(frames, json={"n":2})
    assert (await c.get(FRAME)).json()["policy"]["mode"] == "paused"
    assert not (await shot(c, url))["frame_pick"]


async def test_sample_floor_and_random_draws(web_env, pipeline_spy):
    c, _, url, frames = await setup(web_env)
    await enable(web_env, url)
    fixture_images(pipeline_spy)
    pipeline_spy.setattr(auto.secrets, "randbelow", lambda _: 99)
    await c.post(frames, json={"n":2})
    assert (await c.get(FRAME)).json()["sampled"] == 1
    async with web_env["session_factory"]() as db:
        p = await rules.policy(db, "default", "frame")
        assert not await auto.sampled(db, p)
        pipeline_spy.setattr(auto.secrets, "randbelow", lambda _: 0)
        assert await auto.sampled(db, p)


async def test_incomplete_history_never_opens_gate_or_breaks_selection_report(web_env):
    c = await admin(web_env)
    _, _, url, _ = await setup(web_env)
    await seed(web_env, url.split("/")[-1], n=1, snapshot={
        "review_binding": fr.digest(rules.binding("frame")), "simulated": False})
    assert (await c.get(FRAME)).json()["evidence"]["samples"] == 0
    r = (await c.get(ROOT+"default/selection-report")).json()
    assert r["samples"] == 0 and r["details"][0]["eligible"] == []
