"""Cheap drafts first, full-resolution finals from the drafts that were approved."""
import re
import time

import httpx
import pytest

from api import web_api
from config.settings import get_settings
from layers.L3_visual.image_to_video import _probe_clip_info, concat_with_transitions
from layers.L3_visual.providers import fliq, registry
from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError
from services.generation import fakes, finals, graph
from tests.test_fliq_provider import MP4_BYTES, _cfg, _img, call, fake, run  # noqa: F401
from tests.test_product_subjects import BASE
from tests.test_web_api import web_env  # noqa: F401


# ── requests sent to the video service ──


def reports_draft(f, draft=True):
    """The service says whether it really made a draft."""
    real = f.handler

    def handler(request):
        r = real(request)
        if request.method == "GET" and request.url.host == "api.letsfliq.com":
            return httpx.Response(200, json={**r.json(), "draft": draft, "created_at": 1_800_000_000})
        return r

    f.handler = handler
    return f


def test_draft_is_480p_and_can_be_finished(tmp_path, fake):  # noqa: F811
    f = reports_draft(fake())
    r = call(tmp_path, _img(tmp_path), quality="draft")
    assert f.submits[0]["draft"] is True and f.submits[0]["resolution"] == "480p"
    assert r.draft_expires_at == 1_800_000_000 + fliq.DRAFT_TTL_SEC
    assert r.estimated_cost_cny == fliq.estimate_cost_cny(5, "480p")

    final = run(fliq.seedance25_finish_draft(
        task_id=r.task_id, output_path=str(tmp_path / "final.mp4"), duration_sec=5, poll_interval_sec=0.01))
    # everything else is taken from the draft; sending it again is an error
    assert f.submits[1] == {"model": fliq.SEEDANCE25_MODEL, "resolution": "1080p",
                            "content": [{"type": "draft_task", "draft_task": {"id": r.task_id}}]}
    assert final.estimated_cost_cny == fliq.estimate_cost_cny(5, "1080p") and final.draft_expires_at == 0


def test_a_video_the_service_did_not_treat_as_a_draft_is_not_offered(tmp_path, fake):  # noqa: F811
    reports_draft(fake(), draft=False)
    r = call(tmp_path, _img(tmp_path), quality="draft")
    assert r.draft_expires_at == 0
    assert "DRAFT_IGNORED" in [w[0] for w in r.provider_warnings]


def test_normal_request_is_unchanged_and_finish_resumes_the_paid_task(tmp_path, fake):  # noqa: F811
    f = fake(download_failures=1)
    out = dict(task_id="cgt-draft", output_path=str(tmp_path / "final.mp4"), duration_sec=5, poll_interval_sec=0.01)
    with pytest.raises(ProviderPendingError):
        run(fliq.seedance25_finish_draft(**out))
    run(fliq.seedance25_finish_draft(**out))
    assert len(f.submits) == 1
    call(tmp_path, _img(tmp_path))
    assert "draft" not in f.submits[1] and f.submits[1]["resolution"] == "720p"


def test_only_models_with_drafts_offer_and_price_them():
    assert "drafts" in registry.get_capabilities("fliq").to_dict()
    assert "drafts" not in registry.get_capabilities("kling3").to_dict()
    draft, normal, final = (registry.estimate_cost("fliq", 5, q) for q in ("draft", "standard", "final"))
    assert draft < normal < final
    assert registry.estimate_cost("kling3", 5, "draft") == registry.estimate_cost("kling3", 5)
    with pytest.raises(ProviderSpecError):
        run(registry.finish_draft("kling3", task_id="x", output_path="x.mp4", duration_sec=5))


# ── film ──


def test_film_takes_the_size_of_its_sharpest_shot(tmp_path):
    if not fakes._ffmpeg_bin():
        pytest.skip("needs ffmpeg")
    paths = []
    for i, size in enumerate([(480, 854), (1080, 1920), (480, 854)]):
        paths.append(str(tmp_path / f"clip_{i + 1:02d}.mp4"))
        fakes._synthesize_color_video(paths[-1], duration_sec=1, label="x", color_hex="#334455", size=size)
    out, _ = concat_with_transitions(paths, [{"type": "cut", "duration_sec": 0}] * 2, str(tmp_path / "out.mp4"))
    info = _probe_clip_info(out)
    assert (info["width"], info["height"]) == (1080, 1920)


def test_next_shot_still_lines_up_after_the_previous_one_gets_its_final():
    def review(current):
        return {"enriched_clips": [
            {"clip_no": 1, "current_version": current, "versions": [{"n": 1}, {"n": 2, "draft_of": 1}, {"n": 3}]},
            {"clip_no": 2, "current_version": 1, "versions": [{"n": 1, "first_frame_source": "chain", "chained_from": 1}]},
        ]}

    assert "shot:1" not in graph.stale(graph.build(review(2), {}))
    assert "shot:1" in graph.stale(graph.build(review(3), {}))


# ── web flow ──


async def prepared(c, provider="fliq"):
    r = await c.post(BASE, json={"theme": "杯子展示", "video_provider": provider})
    url = f"{BASE}/{r.json()['id']}"
    d = (await c.post(url + "/plans/1/select")).json()
    return url, d


async def draft_film(c):
    url, d = await prepared(c)
    assert (await c.put(url + "/draft-mode", json={"enabled": True})).status_code == 200
    assert (await c.post(url + "/generate")).status_code == 202
    for i in range(len(d["shots"])):
        await c.post(f"{url}/clips/{i}/review", json={"action": "continue"})
    d = (await c.get(url)).json()
    assert d["status"] == "completed", d["error"]
    return url, d


@pytest.fixture(autouse=True)
def room(monkeypatch):
    monkeypatch.setattr(get_settings(), "project_budget_cny", 0)


@pytest.mark.asyncio
async def test_choosing_drafts_before_filming(web_env):  # noqa: F811
    c = web_env["client"]
    url, d = await prepared(c)
    choice = d["video"]["draft_choice"]
    assert not choice["enabled"] and choice["draft_cny"] < choice["normal_cny"] == d["cost"]["estimated_total_cny"]
    d = (await c.put(url + "/draft-mode", json={"enabled": True})).json()
    assert d["video"]["draft_choice"]["enabled"]
    assert d["cost"]["estimated_total_cny"] == choice["draft_cny"]
    d = (await c.put(url + "/draft-mode", json={"enabled": False})).json()
    assert d["cost"]["estimated_total_cny"] == choice["normal_cny"]
    await c.post(url + "/generate")
    assert (await c.put(url + "/draft-mode", json={"enabled": True})).status_code == 400

    url, d = await prepared(c, "kling3")
    assert "draft_choice" not in d["video"]
    assert (await c.put(url + "/draft-mode", json={"enabled": True})).status_code == 400


@pytest.mark.asyncio
async def test_drafts_become_finals_and_the_film_is_made_again(web_env):  # noqa: F811
    c = web_env["client"]
    url, d = await draft_film(c)
    n = len(d["shots"])
    assert all(s["versions"][0]["tier"] == "draft" for s in d["shots"])
    assert "fake-draft-" not in (await c.get(url)).text  # the provider's task id stays on the server
    plan = (await c.get(url + "/final-plan")).json()
    assert len(plan["shots"]) == n and [i["kind"] for i in plan["items"]] == ["finish"] * n + ["recompose"]
    one = (await c.get(url + "/final-plan?shots=0")).json()
    assert one["total_cny"] < plan["total_cny"] and len(one["shots"]) == n

    # a confirmation for one shot cannot be used to buy them all
    assert (await c.post(url + "/finals", json={"plan_id": one["plan_id"], "shots": list(range(n))})).status_code == 409
    r = await c.post(url + "/finals", json={"plan_id": one["plan_id"], "shots": [0]})
    assert r.status_code == 202, r.text
    before, d = d, (await c.get(url)).json()
    assert d["status"] == "completed" and not d["error"] and not d["final_stale"], d["error"]
    s = d["shots"][0]
    assert s["current_version"] == 2 and s["versions"][1]["tier"] == "final" and s["versions"][1]["draft_of"] == 1
    assert s["first_frame_url"] == before["shots"][0]["first_frame_url"]
    assert not any(x["chain_stale"] for x in d["shots"])
    assert d["cost"]["spent_cny"] >= before["cost"]["spent_cny"] + one["items"][0]["cost_cny"]
    left = (await c.get(url + "/final-plan")).json()
    assert [i["index"] for i in left["shots"]] == list(range(1, n))

    # back on the draft: its final exists already and is never bought twice
    await c.post(url + "/clips/0/versions/1/select")
    assert {"index": 0, "reason": "made"} in (await c.get(url + "/final-plan")).json()["skipped"]


@pytest.mark.asyncio
async def test_expired_or_outdated_drafts_are_not_offered(web_env, monkeypatch):  # noqa: F811
    c = web_env["client"]
    url, d = await draft_film(c)
    await c.patch(url + "/shots/0/script", json={"visual_prompt": "换成雨天的街道"})
    review = (await web_api._get_state_store().get(d["conversation_id"])).payload["completed_review"]
    review["enriched_clips"][0]["scene_summary"] = "换成雨天的街道"
    plan = finals.plan(review, {}, None, 0)
    assert {"index": 0, "reason": "changed"} in plan["skipped"]
    monkeypatch.setattr(finals.time, "time", lambda real=time.time(): real + 15 * 24 * 3600)
    plan = (await c.get(url + "/final-plan")).json()
    assert not plan["shots"] and not plan["items"] and "expired" in {s["reason"] for s in plan["skipped"]}
    r = await c.post(url + "/finals", json={"plan_id": plan["plan_id"], "shots": [1]})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_failed_final_keeps_the_draft_and_is_not_charged(web_env, monkeypatch):  # noqa: F811
    c = web_env["client"]
    url, before = await draft_film(c)

    async def fail(**kw):
        raise RuntimeError("busy")

    monkeypatch.setattr(registry._REGISTRY["fliq"], "finish_fn", fail)
    plan = (await c.get(url + "/final-plan")).json()
    await c.post(url + "/finals", json={"plan_id": plan["plan_id"], "shots": [s["index"] for s in plan["shots"]]})
    d = (await c.get(url)).json()
    assert d["status"] == "completed" and re.search("镜头 1 出正片", d["error"])
    assert d["shots"][0]["current_version"] == 1 and d["cost"]["spent_cny"] == before["cost"]["spent_cny"]


@pytest.mark.asyncio
async def test_retake_can_be_a_draft_or_a_normal_take(web_env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "take_budget_enabled", True)
    c = web_env["client"]
    url, _ = await draft_film(c)

    async def ask(**extra):
        return await c.post(url + "/clips/0/take-quote", json={"action": "reshoot", "note": "亮一点", **extra})

    default, draft, normal = [(await ask(**e)).json() for e in ({}, {"draft": True}, {"draft": False})]
    assert default["video_cny"] == draft["video_cny"] < normal["video_cny"]
    r = await c.post(url + "/clips/0/reshoot", json={
        "note": "亮一点", "draft": False, "quote_id": normal["quote_id"], "max_cost_cny": normal["total_cny"],
        "request_id": "normal-1"})
    assert r.status_code == 202, r.text
    d = (await c.get(url)).json()
    assert d["shots"][0]["versions"][-1]["tier"] == "", d["error"]
    assert (await ask()).json()["quality"] == "draft"  # the choice was for that batch only

    url, d = await prepared(c, "kling3")
    await c.post(url + "/generate")
    r = await c.post(url + "/clips/0/take-quote", json={"action": "regenerate", "note": "亮一点", "draft": True})
    assert r.status_code == 400
