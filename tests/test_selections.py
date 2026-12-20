"""Selection event contract, without model/network calls or persistent analytics data."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

import api.account_api as account_api
from config.settings import get_settings
from db.models import SelectionEvent, WebProject
from services.accounts import store
from services.generation import frame_review as fr, selection_report as stats, selections as log
from tests.test_frame_review import setup, shot
from tests.test_web_api import web_env  # noqa: F401
from tests.test_workspaces import _customer

pytestmark = pytest.mark.asyncio
ADMIN = "/api/v1/web/admin/workspaces/"
REPORT = ADMIN + "default/selection-report"


async def project(env):
    env["app"].include_router(account_api.router)
    await store.list_workspaces()
    async with env["session_factory"]() as db:
        db.add(WebProject(id="p", workspace_id="default", conversation_id="web:p"))
        await db.commit()
    return env["client"]


def fixture_review(path, batch, *, blind=False, tie=False):
    """Construct independent deterministic observations in the disposable test database."""
    clip = {"clip_no": 1, "frame_blind": blind, "frame_options": []}
    review = {"enriched_clips": [clip]}
    base = fr.fingerprint("p", 0, review, clip)
    for n in range(1, 5):
        clip["frame_options"].append(dict(
            n=n, candidate_id=f"{batch}-{n}", path=str(path), content_hash=fr.content(path),
            batch_id=batch, review_hash="hash-" + batch, input_hash=base, image_model="camera",
            cost_cny=.2, evaluation=dict(rule_version=fr.RULE, status="eligible", valid=True,
                                         estimated_cny=.3, total=80 if tie else 100-n),
        ))
    return review, clip


async def test_report_ten_rounds_filters_paging_and_access(web_env, monkeypatch, tmp_path):
    c = await project(web_env)
    image = tmp_path / "image"
    image.write_bytes(b"fixture")
    clock = datetime(2026, 12, 19, 16, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(log, "now", lambda: clock)
    for i in range(10):
        review, clip = fixture_review(image, str(i), blind=i < 4, tie=i >= 8)
        view = "view" + str(i)
        await log.present("p", 0, review, "frame", view, [1, 2, 3, 4])
        clock += timedelta(seconds=i + 1)
        for n in (2, 0, 3, 1 if i < 6 else 2):
            clip["frame_decision"] = await log.choose("p", 0, review, "frame", n, presentation=view)
            clip["frame_pick"] = n
        for _ in range(2):
            await log.frame_used("p", 0, review, n, f"{i}-{n}", clock)
        await log.present("p", 0, review, "frame", "again"+str(i), [1, 2, 3, 4])
    params = dict(start="2026-12-20", end="2026-12-20", rule_version=fr.RULE, category="无商品",
                  model="camera", stage="frame", size=4)
    r = (await c.get(REPORT, params=params)).json()
    assert r["samples"] == r["total"] == 10 and r["covered"] == 8 and r["hits"] == 6
    assert (r["coverage"], r["agreement"], r["override"]) == (.8, .75, .25)
    assert r["blind"] == {"hits": 4, "samples": 4, "rate": 1}
    assert r["visible"]["samples"] == 4 and r["visible"]["rate"] == .5
    assert r["cost_per_adoption_cny"] == 2 and r["measured_share"] == 0
    assert (r["median_ms"], r["p90_ms"]) == (5500, 9100)
    pages = [await c.get(REPORT, params={**params, "page": x}) for x in [1, 2, 3]]
    rows = [d for page in pages for d in page.json()["details"]]
    assert len({d["round_id"] for d in rows}) == 10 and sum(len(d["pairs"]) for d in rows) == 30
    assert sum(d["chosen"] == d["recommended"] for d in rows) == 6
    history = ADMIN + "default/selection-events/p/" + rows[-1]["round_id"]
    events = (await c.get(history)).json()["events"]
    assert [e["kind"] for e in events] == ["show", "adopt", "switch", "pick", "cancel", "pick", "show"]
    assert all(str(tmp_path) not in page.text for page in pages)
    assert (await c.get(REPORT, params={"mode": "blind"})).json()["samples"] == 4
    for extra in ({"rule_version": "v0"}, {"stage": "video"}, {"end": "2026-12-19"}, {"model": "other"}):
        empty = (await c.get(REPORT, params=extra)).json()
        assert empty["details"] == [] and empty["coverage"] is None and empty["agreement"] is None
    other, headers = await _customer(c, "隔离", "viewer4b")
    for route in (REPORT, history):
        assert (await c.get(route, headers=headers)).status_code == 403
    assert (await c.get(REPORT.replace("default", other))).json()["samples"] == 0
    assert (await c.get(history.replace("default", other))).json()["events"] == []
    assert (await c.get(REPORT.replace("default", "missing"))).status_code == 404


async def test_blind_api_replays_and_excludes_fakes(web_env):
    c, _, url, frames = await setup(web_env)
    batch = (await c.post(frames, json={"n": 4, "blind": True})).json()["batch_id"]
    data = await shot(c, url)
    assert data["frame_blind"] and data["frame_ranking"] is None
    assert all(o["score"] is None and o["evaluation"] is None for o in data["frame_options"])
    assert "evaluation" not in (await c.get(url + "/frame-batches/" + batch)).text
    assert (await c.post(frames, json={"n": 1, "blind": False})).status_code == 409
    view = url + "/clips/0/presentations"
    body = {"presentation_id": "view", "stage": "frame", "order": [1, 2, 3, 4]}
    for _ in range(2):
        assert (await c.post(view, json=body)).is_success
    assert (await c.post(view, json={**body, "order": [3, 1, 2, 4]})).status_code == 409
    pick = frames + "/pick"
    payload = {"n": 3, "presentation_id": "view", "request_id": "once"}
    assert (await c.post(pick, json={**payload, "presentation_id": "other"})).status_code == 409
    assert (await c.post(pick, json=payload)).is_success
    assert (await c.post(pick, json={"n": 1, "presentation_id": "view"})).is_success
    assert (await c.post(pick, json=payload)).json()["replayed"]
    assert (await shot(c, url))["frame_pick"] == 1
    assert (await c.post(pick, json={**payload, "n": 1})).status_code == 409
    assert (await c.post(url + "/generate")).is_success
    r = await stats.report("default", stage="frame")
    assert r["samples"] == 0 and r["exclusions"] == {"simulated": 1}
    d = r["details"][0]
    assert d["blind"] and not d["visible"] and d["recommended"] == 3 and d["chosen"] == 1
    assert d["kind"] == "adopt" and not d["pairs"]


async def test_cancel_preview_retry_and_disabled(web_env, tmp_path, monkeypatch):
    await project(web_env)
    f = tmp_path / "file"
    f.write_bytes(b"fixture")
    for key in ["cancelled", "preview", "retry_source", "no_comparison"]:
        review, clip = fixture_review(f, key)
        if key == "no_comparison":
            clip["frame_options"] = clip["frame_options"][:1]
        await log.present("p", 0, review, "frame", key, [o["n"] for o in clip["frame_options"]])
        if key == "preview":
            continue
        clip["frame_decision"] = await log.choose("p", 0, review, "frame", 1, presentation=key)
        if key == "cancelled":
            clip["frame_pick"] = 1
            await log.choose("p", 0, review, "frame", 0, presentation=key)
        else:
            await log.frame_used("p", 0, review, 1, None if key == "retry_source" else key+"-1", log.now())
    monkeypatch.setattr(get_settings(), "selection_tracking_enabled", False)
    await log.present("p", 0, review, "frame", "off", [1])
    async with web_env["session_factory"]() as db:
        assert not (await db.execute(select(SelectionEvent).filter_by(presentation_id="off"))).scalars().all()
    r = await stats.report("default")
    assert r["samples"] == 0 and r["agreement"] is None
    assert r["exclusions"] == {"cancelled": 1, "preview": 1, "retry_source": 1, "no_comparison": 1}


async def test_video_explicit_choice_final_cut_and_first_review(web_env, tmp_path):
    await project(web_env)
    f = tmp_path / "v.mp4"
    f.write_bytes(b"fixture")
    versions = [dict(n=n, batch="x" if n > 1 else "", path=str(f), inputs={"model": "m"},
                     total_cny=3, measured_cny=2) for n in range(1, 4)]
    clip = dict(versions=versions, current_version=3)
    review = {"enriched_clips": [clip, dict(versions=versions[:1], current_version=1)]}
    await log.present("p", 0, review, "video", "vs", [1, 2, 3])
    clip["video_decision"] = await log.choose("p", 0, review, "video", 2, presentation="vs")
    clip["current_version"] = 2
    await log.confirm_video("p", 0, review)
    await log.confirm_video("p", 1, review)
    assert (await stats.report("default"))["samples"] == 0
    await log.composed("p", review)
    await log.composed("p", review)
    r = await stats.report("default", stage="video")
    assert r["samples"] == 1 and r["covered"] == 0 and r["agreement"] is None
    assert r["first_pass"] == {"samples": 2, "hits": 1, "rate": .5}
    assert r["cost_per_adoption_cny"] == 6 and r["measured_share"] == .6667
    assert next(d for d in r["details"] if not d["exclusion"])["pairs"] == [[2, 3]]
    clip["video_decision"] = await log.choose("p", 0, review, "video", 3, presentation="vs")
    clip["current_version"] = 3
    await log.composed("p", review)
    r = await stats.report("default")
    assert r["samples"] == 1 and next(d for d in r["details"] if not d["exclusion"])["pairs"] == [[3, 2]]
