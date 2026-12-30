"""A retake the provider accepted and never delivered is held at its price until somebody reads the bill.

An administrator then says, step by step, that it was charged or that the money came back.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api import web_api
from db import connection
from db.models import ConversationState, TakeBatch, UsageCharge, WebProject, Workspace
from layers.L3_visual.providers import registry
from layers.L3_visual.providers.base import ProviderTaskFailedError, VideoResult
from services.accounts.context import Principal, reset_current, set_current
from services.generation import take_budget as tb
from tests.test_product_subjects import pipeline_spy  # noqa: F401
from tests.test_take_budget import confirm, ready, receipt
from tests.test_web_api import web_env  # noqa: F401
from tests.test_workspaces import W, _customer, env  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def owed(env, pipeline_spy):  # noqa: F811
    """A customer bought a retake, and the provider took the job and then failed it."""
    member = env["client"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://testserver") as admin:
        ws, auth = await _customer(admin, "满杯奶茶", "alice")
        member.headers.update(auth)
        token = set_current(Principal(ws))
        try:
            _, url, clip = await ready(env, picked=True)
        finally:
            reset_current(token)

        async def spent():
            return (await member.get(url)).json()["cost"]["spent_cny"]

        before = await spent()
        quote, body = await confirm(member, clip)
        pipeline_spy.setattr(registry._entry(quote["provider"]), "fn",
                             AsyncMock(side_effect=ProviderTaskFailedError("job-1 failed", "job-1")))
        batch = await receipt(member, url, await member.post(clip + "/review", json=body))
        step, = batch["receipts"]
        o = SimpleNamespace(admin=admin, member=member, ws=ws, project=url.split("/")[-1], url=url, clip=clip,
                            batch=batch["batch_id"], step=step["id"], price=step["amount_cny"], quote=quote,
                            before=before, spent=spent, db=env["session_factory"], store=env["store"])

        async def seen(batch=o.batch):
            """The charge as the administrator sees it, and what the workspace has used this month."""
            data = (await admin.get(f"{W}/admin/workspaces/{ws}/charges")).json()
            return next(c for c in data["charges"] if c["ref_id"] == batch), data["usage"]["spent_cny"]

        async def decide(result, *, by=admin, workspace=ws, batch=o.batch, step=o.step):
            return await by.post(f"{W}/admin/workspaces/{workspace}/charges/{batch}/confirm",
                                 json={"receipt_id": step, "result": result})

        o.seen, o.decide = seen, decide
        yield o


@asynccontextmanager
async def running(owed, request):
    """Another batch in progress, as the process that runs it sees it."""
    token = set_current(Principal(owed.ws))
    try:
        project = await web_api._load_project_or_404(owed.project)
        batch = await tb.reserve(project, owed.quote, request, "key", owed.quote["total_cny"])
        await tb.checkpoint(batch, status="running")
        run = tb.Run(batch)
        run.slot = 1
        yield batch, run
    finally:
        reset_current(token)


@pytest.mark.parametrize("result, kept, status, other", [
    ("charged", 1, "settled", "refunded"), ("refunded", 0, "released", "charged")])
async def test_the_answer_settles_the_step_once(owed, result, kept, status, other):
    charge, month = await owed.seen()
    assert (charge["status"], charge["amount_cny"]) == ("unverified", owed.price)
    step, = charge["receipts"]
    assert step["task_id"] == "job-1" and "confirmed" not in step
    assert step["billed_by"] == f"{owed.quote['provider']}/{owed.quote['model']}"

    for _ in range(2):  # the same answer again changes nothing
        assert (await owed.decide(result)).status_code == 200
        charge, now = await owed.seen()
        assert (charge["status"], charge["amount_cny"]) == (status, owed.price * kept)
        assert now == pytest.approx(month - owed.price * (1 - kept))
        # The project has the money back too, on its page and for the next retake.
        assert await owed.spent() == pytest.approx(owed.before + owed.price * kept, abs=0.01)
        again, _ = await confirm(owed.member, owed.clip)
        assert again["spent_cny"] == pytest.approx(owed.quote["spent_cny"] + owed.price * kept)
        books = (await owed.store.get("web:" + owed.project)).payload["pending_visual_clip_review"]
        assert books["accounted_takes"] == {owed.batch: owed.price * kept}
    step, = charge["receipts"]
    assert (step["task_id"], step["state"], step["amount_cny"]) == ("job-1", "unknown", owed.price * kept)
    told = step["confirmed"]
    assert (told["result"], told["amount_cny"], told["by"]) == (result, owed.price, "admin") and told["at"]

    assert (await owed.decide(other)).status_code == 409
    assert await owed.seen() == (charge, now)


async def test_only_an_administrator_answers_and_only_what_is_open(owed):
    before = await owed.seen()
    for expected, change in (
        (403, {"by": owed.member}), (404, {"workspace": "default"}), (404, {"batch": "nope"}), (404, {"step": "nope"}),
    ):
        assert (await owed.decide("refunded", **change)).status_code == expected, change
    assert (await owed.decide("maybe")).status_code == 422
    # A run saves the project's books as it read them when it began, so nothing is answered meanwhile.
    async with web_api.get_generation_queue().slot(owed.project):
        assert (await owed.decide("refunded")).status_code == 409
    assert await owed.seen() == before

    assert (await owed.decide("refunded")).status_code == 200
    # The customer sees the answer, but not who gave it or whose bill it was.
    mine = (await owed.member.get(f"{W}/usage")).json()["charges"][0]["receipts"]
    shot = (await owed.member.get(owed.url)).json()["shots"][0]["take_batch"]["receipts"]
    assert mine == shot and mine[0]["confirmed"]["result"] == "refunded"
    assert "by" not in mine[0]["confirmed"] and "billed_by" not in mine[0]


async def test_a_cancelled_project_has_it_back_too(owed):
    """Cancelling drops the review and keeps only its total."""
    assert (await owed.member.post(owed.clip + "/review", json={"action": "cancel"})).is_success
    assert (await owed.member.get(owed.url)).json()["status"] == "cancelled"
    assert await owed.spent() == pytest.approx(owed.before + owed.price, abs=0.01)
    for _ in range(2):
        assert (await owed.decide("refunded")).status_code == 200
        assert await owed.spent() == pytest.approx(owed.before, abs=0.01)


async def counted(owed):
    """What the project's books hold for the batch."""
    payload = (await owed.store.get("web:" + owed.project)).payload
    review = payload.get("pending_visual_clip_review")
    return (review["accounted_takes"] if review else payload["cancelled_takes"])[owed.batch]


@pytest.mark.parametrize("press, body, status", [
    ("/clips/0/review", {"action": "cancel"}, "reviewing"), ("/resume", None, "interrupted")])
async def test_no_answer_while_the_customer_presses(owed, pipeline_spy, press, body, status):  # noqa: F811
    """The press has read the project's books and is going to save them."""
    await web_api.update_project_fields(owed.project, status=status)
    real, answers = web_api.update_project_fields, []

    async def answered(*args, **kw):
        if not answers:
            answers.append((await owed.decide("refunded")).status_code)
        await real(*args, **kw)

    pipeline_spy.setattr(web_api, "update_project_fields", answered)
    assert (await owed.member.post(owed.url + press, json=body)).status_code == 202
    assert answers == [409] and await counted(owed) == owed.price
    assert (await owed.decide("refunded")).status_code == 200
    assert await counted(owed) == 0


async def test_a_slow_database_does_not_bring_the_old_books_back(owed, monkeypatch):
    """The state store then answers from its own copy, and the next step saves what it was given."""
    assert (await owed.decide("refunded")).status_code == 200
    monkeypatch.setattr(owed.store, "_explicit_factory", lambda: (_ for _ in ()).throw(TimeoutError()))
    assert await counted(owed) == 0


async def test_a_bill_above_the_quote_names_its_job(owed):
    async with running(owed, "dear") as (batch, run):
        await run.begin("video")
        await run.returned(VideoResult(url="", task_id="job-9", cost_cny=owed.price + 2, cost_is_estimate=False))
        await tb.finish(batch, "failed")
    charge, _ = await owed.seen(batch.id)
    step, = charge["receipts"]
    assert (charge["status"], step["task_id"], step["amount_cny"], step["actual_cny"]) == (
        "unverified", "job-9", owed.price, owed.price + 2)


async def test_each_step_is_answered_on_its_own(owed):
    """Stopped half way: the picture and its check were lost, the video still ran, and the project's books had none."""
    image, check, video = (owed.quote["rates"][kind] for kind in ("image", "image_check", "video"))
    async with running(owed, "crash") as (batch, run):
        for kind in ("image", "image_check"):
            await run.begin(kind)
            await run.returned(state="unknown")
        await run.begin("video")
        steps = [r["id"] for r in batch.receipts]
        assert (await owed.seen(batch.id))[0]["receipts"] == []  # nothing to answer while it runs
        with pytest.raises(tb.Changed):
            await tb.confirm(batch, steps[0], "refunded", "admin")
        await tb.recover()
    spent = await owed.spent()

    charge, _ = await owed.seen(batch.id)
    assert (charge["status"], charge["amount_cny"]) == ("unverified", pytest.approx(image + check + video))
    assert [r["billed_by"] for r in charge["receipts"]] == [
        owed.quote["image_model"], "glm", f"{owed.quote['provider']}/{owed.quote['model']}"]
    for step, result, status, left in ((0, "refunded", "unverified", check + video),
                                       (2, "charged", "unverified", check + video),
                                       (1, "refunded", "settled", video)):
        assert (await owed.decide(result, batch=batch.id, step=steps[step])).status_code == 200
        charge, _ = await owed.seen(batch.id)
        assert (charge["status"], charge["amount_cny"]) == (status, pytest.approx(left))
    assert await owed.spent() == spent


async def test_a_step_that_was_never_in_doubt_is_not_asked_about(owed):
    async with owed.db() as db:
        row = await db.get(TakeBatch, owed.batch)
        row.receipts = [{**row.receipts[0], "id": "came", "state": "returned"}, *row.receipts]
        await db.commit()
    charge, _ = await owed.seen()
    assert [r["id"] for r in charge["receipts"]] == [owed.step]
    assert (await owed.decide("refunded", step="came")).status_code == 409


async def test_an_old_charge_stays_in_view(owed):
    """Before and after the answer, for the administrator and for the customer."""
    hour = datetime.now(timezone.utc) - timedelta(hours=1)
    async with owed.db() as db:
        old = (await db.execute(select(UsageCharge).filter_by(ref_id=owed.batch))).scalar_one()
        old.created_at = old.updated_at = hour - timedelta(days=1)
        for n in range(60):
            db.add(UsageCharge(workspace_id=owed.ws, kind="character", ref_id=f"c{n}", title="", status="settled",
                               amount_cny=Decimal(1), created_at=hour, updated_at=hour))
        await db.commit()
    data = (await owed.admin.get(f"{W}/admin/workspaces/{owed.ws}/charges")).json()["charges"]
    assert data[0]["ref_id"] == owed.batch and len(data) == 50
    answered = (await owed.decide("refunded")).json()["charges"]
    mine = (await owed.member.get(f"{W}/usage")).json()["charges"]
    for data in (answered, mine):
        assert "released" in [c["status"] for c in data if c["ref_id"] == owed.batch]


@pytest.mark.pg
@pytest.mark.parametrize("answers", [("refunded", "refunded"), ("refunded", "charged")])
async def test_two_administrators_at_once(monkeypatch, answers):
    """With real row locks: one answer stands, and the money comes back once."""
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://") or os.environ.get("REVIEW_ISOLATED") != "1":
        pytest.skip("requires disposable local PostgreSQL and REVIEW_ISOLATED=1")
    engine = create_async_engine(url)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(connection, "get_session_factory", lambda: sf)
    ws, pid, bid = "cc_" + uuid.uuid4().hex[:8], uuid.uuid4().hex[:12], uuid.uuid4().hex
    step = dict(id="s", slot=1, retry=0, kind="video", state="unknown", amount_cny=2.4, actual_cny=None, task_id="job-1")
    batch = TakeBatch(id=bid, workspace_id=ws, project_id=pid, clip_index=0, request_id="r", request_hash="h",
                      status="failed", quote={"total_cny": 2.4}, receipts=[step], outcome={"settled_cny": 2.4})
    try:
        async with sf() as db:
            db.add(Workspace(id=ws, name=ws))
            db.add(WebProject(id=pid, conversation_id="web:" + pid, workspace_id=ws, status="reviewing"))
            db.add(ConversationState(conversation_id="web:" + pid, payload={
                "pending_visual_clip_review": {"spent_cny": 10.0, "accounted_takes": {bid: 2.4}}}))
            await db.flush()
            db.add_all([batch, UsageCharge(workspace_id=ws, kind="clip_regen", ref_id=bid, title="",
                                           amount_cny=Decimal("2.4"), status="unverified")])
            await db.commit()

        results = await asyncio.gather(*(tb.confirm(batch, "s", answer, f"admin{n}")
                                         for n, answer in enumerate(answers)), return_exceptions=True)

        first, = [n for n, r in enumerate(results) if isinstance(r, dict) and r]
        assert results[1 - first] == {} if answers[0] == answers[1] else isinstance(results[1 - first], tb.Changed)
        stands = answers[first]
        left = 2.4 if stands == "charged" else 0
        async with sf() as db:
            charge = (await db.execute(select(UsageCharge).filter_by(ref_id=bid))).scalar_one()
            assert (charge.status, float(charge.amount_cny)) == ("settled" if left else "released", left)
            review = (await db.get(ConversationState, "web:" + pid)).payload["pending_visual_clip_review"]
            assert review == {"spent_cny": 7.6 + left, "accounted_takes": {bid: left}}
            told, = (await db.get(TakeBatch, bid)).receipts
            assert told["confirmed"]["result"] == stands
    finally:
        await engine.dispose()
