"""7d.1 — a separate browser, a real frozen MP4 and a single feedback receipt."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
import pytest_asyncio

from api import client_review
from db.models import ReviewRound
from services.merchant import canvas, reviews
from tests.test_merchant import _shop
from tests.test_merchant_canvas import (
    ROOT, TERMS, _counts, _manual, _proof, _upload, desk, env, film, get_settings, web_env,  # noqa: F401
)

KEY = {"X-Review-Invite": "a" * 64}
HEADERS = {"X-Review": "1"}
NOTES = [dict(category="字幕", text="稍晚出现", start_ms=0),
         dict(category="声音", text="轻一点", start_ms=600, end_ms=1000),
         dict(category="其他", text="整体节奏很好")]
BATCH = dict(request_id="submit-01", comments=NOTES)


@pytest_asyncio.fixture
async def draft(desk, env, monkeypatch, tmp_path):
    env["app"].include_router(client_review.router)
    monkeypatch.setitem(TERMS, "reviewers", ["店主"])
    path, target = await _manual(desk)
    movie = film(tmp_path / "movie.mp4")
    await _upload(desk, path, target, movie, _proof(await _upload(desk, path, target, movie)))
    cfg = get_settings()
    assert "reviews" not in await desk.get(path + "/versions")
    monkeypatch.setattr(cfg, "client_review_workspaces", desk.scope["workspace_id"])
    return path, movie, target["grant_id"]


async def _start(desk, path):
    body = dict(**desk.scope, request_id=uuid4().hex, expected_revision=2, version=1, reviewer="店主")
    client = desk.client
    r = await client.post(path + "/reviews", headers={**desk.headers, **KEY}, json=body)
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    assert (await client.post(path + "/reviews", headers={**desk.headers, **KEY}, json=body)).json() == r.json()
    root = "/api/v1/review/" + rid
    assert (await client.get(root, headers=desk.headers)).status_code == 404
    assert (await client.post(root + "/open", headers={**HEADERS, "X-Review-Invite": "b"*64})).status_code == 404
    response = await client.post(root + "/open", headers={**HEADERS, **KEY})
    assert response.status_code == 200, response.text
    assert "httponly" in response.headers["set-cookie"].lower()
    assert set(response.json()) == {"shop", "product", "message", "duration_ms", "has_cover", "version",
                                   "expires_at", "submitted"}
    assert response.json() == (await client.get(root)).json()
    return root, path + "/reviews/" + rid


@pytest.mark.asyncio
async def test_invite_media_batch_and_revoke(desk, draft, env):
    path, movie, gid = draft
    client = desk.client
    counts = await _counts(env)
    assert (await desk.get(path + "/versions"))["reviewers"] == {"1": ["店主"]}
    bad = dict(**desk.scope, request_id="wrong-001", expected_revision=2, version=1, reviewer="访客")
    assert (await client.post(path + "/reviews", headers={**desk.headers, **KEY}, json=bad)).status_code == 422
    root, staff = await _start(desk, path)
    url = root + "/media/final"
    assert (await client.get(url)).content == movie
    assert (await client.get(root + "/media/voice")).status_code == 404
    tail = await client.get(url, headers={"Range": "bytes=-5"})
    assert tail.status_code == 206 and tail.content == movie[-5:] and "no-store" in tail.headers["cache-control"]
    invalid = {"Range": "bytes=999999999-"}
    assert (await client.get(url, headers=invalid)).status_code == 416
    other = await _shop(client, "other")
    await other.get(path + "/reviews", 404)
    feedback = root + "/feedback"
    assert (await client.post(feedback, json=BATCH)).status_code == 403
    for a, b in ((None, 500), (-1, None), (1000, None), (600, 500), (1, 1001)):
        broken = dict(BATCH, comments=[dict(NOTES[0], start_ms=a, end_ms=b)])
        assert (await client.post(feedback, headers=HEADERS, json=broken)).status_code == 422
    first = await client.post(feedback, headers=HEADERS, json=BATCH)
    assert first.json()["count"] == 3
    assert (await client.post(feedback, headers=HEADERS, json=BATCH)).json() == first.json()
    for changed in (dict(BATCH, request_id="other-001"), dict(BATCH, comments=NOTES[:1])):
        assert (await client.post(feedback, headers=HEADERS, json=changed)).status_code == 409
    current = await client.get(root)
    assert current.json()["submitted"] and "comments" not in current.json()
    history = await desk.get(path + "/reviews")
    assert len(history) == 1 and history[0]["feedback"]["comments"][1]["text"] == "轻一点"
    assert (await client.post(staff + "/revoke", headers=desk.headers)).status_code == 200
    assert (await client.get(url, headers=invalid)).status_code == 404
    assert (await client.post(feedback, headers=HEADERS, json=BATCH)).status_code == 404
    assert (await client.post(root + "/open", headers={**HEADERS, **KEY})).status_code == 404
    assert not (await desk.get(path + "/versions"))["active_review_id"]
    assert await _counts(env) == counts


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["grant", "switch", "expiry"])
async def test_permission_changes_stop_new_reads_and_writes(desk, draft, env, cause, monkeypatch):
    path, _, gid = draft
    root, staff = await _start(desk, path)
    if cause == "switch":
        monkeypatch.setattr(get_settings(), "client_review_workspaces", "")
    elif cause == "grant":
        updated = await desk.send(path + "/grants/" + gid + "/revoke", 2, purposes=["review"], reason="撤回")
        assert updated["grants"][0]["withdrawals"][0]["affected_reviews"] == [root.split("/")[-1]]
    else:
        async with env["session_factory"]() as db:
            r = await db.get(ReviewRound, root.split("/")[-1])
            r.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
    for url in (root, root + "/media/final"):
        assert (await desk.client.get(url)).status_code == 404
    assert (await desk.client.post(root + "/feedback", headers=HEADERS, json=BATCH)).status_code == 404
    assert (await desk.client.post(staff + "/revoke", headers=desk.headers)).status_code == 200


@pytest.mark.asyncio
async def test_offline_feedback_is_attributed(desk, draft):
    root, staff = await _start(desk, draft[0])
    r = await desk.client.post(staff + "/record", headers=desk.headers, json=dict(BATCH, evidence="电话记录1"))
    assert r.json()["feedback"]["source"] == dict(kind="offline", evidence="电话记录1", actor_id=desk.scope["actor_id"])
    assert (await desk.client.post(root + "/feedback", headers=HEADERS, json=BATCH)).status_code == 409


def test_half_open_timecodes_mixed_and_last_frame():
    from services.merchant.canvas_source import _timeline
    timeline = _timeline([dict(shot_id="S"+str(i), start_ms=a, end_ms=b, freeze_ms=0, estimated=False)
                          for i, (a, b) in enumerate([(0, 3000), (3000, 7000), (7000, 10400)], 1)],
                         10400, 15000, 15000)
    times = [0, 3000, 6200, 7000, 10200, 12000, 14999]
    notes = [dict(NOTES[0], start_ms=t) for t in times] + [dict(NOTES[0], start_ms=6200, end_ms=12000)]
    r = ReviewRound(snapshot={"duration_ms": 15000})
    reviews._batch(r, reviews.Batch(**dict(BATCH, comments=notes)), {}, timeline, datetime.now(timezone.utc))
    hits = [n["spans"] for n in r.feedback["comments"]]
    assert [s[0].get("shot_id") for s in hits[:5]] == ["S1", "S2", "S2", "S3", "S3"]
    assert [s[0]["kind"] for s in hits[4:7]] == ["mixed", "card", "card"]
    assert [s["kind"] for s in hits[-1]] == ["shot", "shot", "mixed", "card"]


@pytest.mark.asyncio
async def test_canvas_feedback_is_private_versioned_and_independent_of_receipt(desk, draft, monkeypatch):
    path, movie, _ = draft
    root, staff = await _start(desk, path)
    client = desk.client
    version = (await desk.get(path + "/versions"))["versions"][0]
    project = ROOT + version["project_id"]
    url = staff + "/comments/0/status"
    done = {"status": "done"}
    assert (await desk.get(project))["reviews"] == []
    assert (await client.post(url, headers=desk.headers, json=done)).status_code == 404
    receipt = await client.post(root + "/feedback", headers=HEADERS, json=BATCH)
    assert receipt.status_code == 200
    assert (await client.post(url, headers=HEADERS, json=done)).status_code in (401, 403, 404)
    other = await _shop(client, "other")
    assert (await client.post(url, headers=other.headers, json=done)).status_code == 404
    assert (await client.post(url, headers=desk.headers, json={"status": "approved"})).status_code == 422
    for index in (-1, 3):
        assert (await client.post(staff + f"/comments/{index}/status", headers=desk.headers, json=done)).status_code == 404
    for status in ("working", "skipped", "pending", "done"):
        r = await client.post(url, headers=desk.headers, json={"status": status})
        assert r.status_code == 200 and r.json()["actor_id"] == desk.scope["actor_id"]
        feedback = (await desk.get(project))["reviews"][0]["feedback"]
        assert feedback["handling"] == {"0": r.json()} and r.json()["status"] == status
        assert feedback["comments"][0]["text"] == NOTES[0]["text"]
    assert (await client.post(root + "/feedback", headers=HEADERS, json=BATCH)).json() == receipt.json()
    assert "handling" not in (await client.get(root)).text
    assert (await client.get(root + "/media/final")).content == movie
    assert (await desk.get(path + "/versions"))["reviews"][0]["feedback"] == feedback
    monkeypatch.setattr(get_settings(), "client_review_workspaces", "")
    assert (await client.post(url, headers=desk.headers, json=done)).status_code == 404
    assert "reviews" not in await desk.get(project)

@pytest.mark.asyncio
async def test_only_matching_refinement_timeline_carries_feedback(desk, draft, env):
    path, _, _ = draft
    root, _ = await _start(desk, path)
    assert (await desk.client.post(root + "/feedback", headers=HEADERS, json=BATCH)).status_code == 200
    version = (await desk.get(path + "/versions"))["versions"][0]
    async with env["session_factory"]() as db:
        ctx = await canvas._context(db, desk.principal)
        replacement = dict(version, version=2, parent_version=1)
        assert not await reviews.for_canvas(ctx, replacement)
        edit = dict(replacement, cut_sheet={"master_version": 1})
        assert len(await reviews.for_canvas(ctx, edit)) == 1
        assert not await reviews.for_canvas(ctx, dict(edit, timeline_digest="different"))


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["confirm", "feedback", "withdraw"])
async def test_revision_review(desk, draft, tmp_path, decision):
    path, first, gid = draft
    client = desk.client
    old, staff = await _start(desk, path)
    confirm = dict(request_id="confirm-01", previous_version=1, version=2)
    assert (await client.post(old + "/confirm", headers=HEADERS, json=confirm)).status_code == 404
    assert (await client.get(old + "/media/previous")).status_code == 404
    target = dict(**desk.scope, expected_revision=2, brief_version=1, parent_version=1, grant_id=gid)
    second = film(tmp_path / "second.mp4", "blue")
    await _upload(desk, path, target, second, _proof(await _upload(desk, path, target, second)))
    invite = dict(**desk.scope, expected_revision=2, request_id="revision-01", version=2,
                  reviewer="店主", previous_id=staff.split("/")[-1])
    url = path + "/reviews"
    auth = {**desk.headers, **KEY}
    assert (await client.post(url, headers=auth, json=invite)).status_code == 404
    assert (await client.post(old + "/feedback", headers=HEADERS, json=BATCH)).status_code == 200
    await client.post(staff + "/comments/0/status", headers=desk.headers, json={"status": "done"})
    for change in (dict(version=1), dict(previous_id="0"*32)):
        assert (await client.post(url, headers=auth, json={**invite, **change})).status_code == 404
    assert (await client.get(old)).status_code == 200
    if decision == "feedback":
        await client.post(staff + "/revoke", headers=desk.headers)
    response = await client.post(url, headers=auth, json=invite)
    assert response.status_code == 201, response.text
    assert response.json()["previous_version"] == 1
    assert (await client.post(url, headers=auth, json=invite)).json() == response.json()
    assert (await client.get(old)).status_code == 404
    new = "/api/v1/review/" + response.json()["id"]
    assert (await client.get(new + "/media/previous")).status_code == 404
    screen = (await client.post(new + "/open", headers={**HEADERS, **KEY})).json()
    assert screen["previous"]["version"] == 1 and screen["version"] == 2
    assert screen["previous"]["comments"][0] == dict(NOTES[0], end_ms=None, status="done")
    assert "actor_id" not in str(screen) and "request_id" not in str(screen)
    assert (await client.get(new + "/media/previous")).content == first
    assert (await client.get(new + "/media/final")).content == second
    assert (await client.get(new + "/media/previous", headers={"Range": "bytes=0-9"})).content == first[:10]
    assert (await client.post(new + "/confirm", json=confirm)).status_code == 403
    assert (await client.post(new + "/confirm", headers=HEADERS, json=dict(confirm, version=3))).status_code == 404
    if decision == "withdraw":
        await desk.send(path + "/grants/" + gid + "/revoke", 2, purposes=["review"], reason="撤回")
        for asset in ("previous", "final"):
            assert (await client.get(new + "/media/" + asset)).status_code == 404
        assert (await client.post(new + "/confirm", headers=HEADERS, json=confirm)).status_code == 404
        return
    if decision == "feedback":
        assert (await client.post(new + "/feedback", headers=HEADERS, json=BATCH)).status_code == 200
        assert (await client.post(new + "/confirm", headers=HEADERS, json=confirm)).status_code == 409
        assert not (await desk.get(url))[0]["confirmed_at"]
        return
    ack = await client.post(new + "/confirm", headers=HEADERS, json=confirm)
    assert ack.status_code == 200 and ack.json()["version"] == 2
    assert (await client.post(new + "/confirm", headers=HEADERS, json=confirm)).json() == ack.json()
    assert (await client.post(new + "/feedback", headers=HEADERS, json=BATCH)).status_code == 409
    assert (await client.get(new)).json()["confirmed_at"] == ack.json()["confirmed_at"]
    state = await desk.get(path + "/versions")
    latest, original = state["reviews"]
    assert latest["confirmed_at"] == ack.json()["confirmed_at"] and not latest["feedback"]
    assert original["feedback"]["comments"][0]["text"] == NOTES[0]["text"] and original["revoked"]
    assert state["approved_package_id"] is None
    assert not (await desk.get(ROOT + state["versions"][0]["project_id"]))["reviews"]
