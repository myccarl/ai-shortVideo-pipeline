"""Exercise the real video adapters and accounting without a network or paid orders."""
from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest
import pytest_asyncio
from sqlalchemy import select

from api import web_api
from config.settings import get_settings
from db.models import UsageCharge, Workspace
from layers.L3_visual import image_to_video as i2v
from layers.L3_visual.image_to_video import generate_clip as real_loop
from layers.L3_visual.providers import registry
from layers.L3_visual.providers.base import ProviderPendingError, ProviderTaskFailedError, VideoAttempt, VideoResult
from layers.L3_visual.providers.task_receipt import find_task
from services.accounts import usage
from services.generation import cost_ledger, fakes, take_budget
from services.generation.web_notifier import mark_interrupted_projects
from tests.test_confirm_charges import owed  # noqa: F401
from tests.test_failed_job_resubmit import backup  # noqa: F401
from tests.test_frame_review import setup
from tests.test_paid_task import Shop
from tests.test_product_subjects import pipeline_spy  # noqa: F401
from tests.test_take_budget import confirm, receipt
from tests.test_web_api import web_env  # noqa: F401
from tests.test_workspaces import env  # noqa: F401

pytestmark = pytest.mark.asyncio


def cash(amount, currency="CNY"):
    return {"charge_type": "cash", "currency": currency, "amount": amount, "list_price": "99"}


def units(amount):
    return {"charge_type": "unit", "amount": amount, "package_type": "video"}


class BilledShop(Shop):
    def __init__(self, provider, folder, patch, bill):
        super().__init__(provider, folder, patch)
        self.settings.usd_cny_rate = 7
        self.settings.kling_video_unit_cny = 0
        self.settings.kling_base_url = "https://api-beijing.klingai.com"
        self.bill = bill

    def job(self, number):
        response = super().job(number)
        data = response["data"]
        if self.provider == "kling":
            data.update({"task_id": f"job-{number}", **self.bill})
        else:
            data[0].update({"id": f"job-{number}", **self.bill})
        return response


@pytest.mark.parametrize("failed", [True, False])
@pytest.mark.parametrize("provider,bill,rate,actual", [
    ("kling", {"final_unit_deduction": "0"}, 0, 0),
    ("kling", {"final_balance_deduction": {"quota": "0.91", "list_price": "2"}}, 0, .91),
    ("kling", {"final_balance_deduction": {"quota": "0"}, "final_unit_deduction": "4"}, .25, 1),
    ("kling", {"final_balance_deduction": {"list_price": "2"}}, 0, None),
    ("kling", {"final_unit_deduction": "4"}, 0, None),
    ("kling3", {"billing": [cash("0")]}, 0, 0),
    ("kling4_flash", {"billing": [cash("0.12", "USD"), cash("0.02"), units("1.5")]}, .1, 1.01),
    ("kling3", {"billing": [cash("0"), units("2")]}, 0, None),
    ("kling4_flash", {"billing": [units(0)]}, 0, 0),
    ("kling4_flash", {"billing": [cash(1), cash("bad")]}, 0, None),
    ("kling4_flash", {"billing": [cash("1", "EUR")]}, 0, None),
    ("kling3", {"billing": []}, 0, None),
    ("kling3", {}, 0, None),
])
async def test_kling_settlement(tmp_path, monkeypatch, failed, provider, bill, rate, actual):
    shop = BilledShop(provider, tmp_path, monkeypatch, bill)
    shop.settings.kling_video_unit_cny = rate
    expected = registry.estimate_cost(provider, 5) if actual is None else actual
    if failed:
        shop.refusal = "content check"
        with pytest.raises(ProviderTaskFailedError) as error:
            await shop.order()
        attempt, = error.value.video_attempts
        assert attempt.actual_cny == error.value.actual_cny == actual
        assert registry.attempts_cost([attempt]) == expected
        archived, = tmp_path.glob("*.failed")
        saved = json.loads(archived.read_text(encoding="utf-8"))
    else:
        result = await shop.order()
        assert result.cost_is_estimate == (actual is None)
        assert result.cost_cny == expected
        saved = find_task(shop.out)
    assert saved["actual_cost_cny"] == actual
    assert saved["task_id"] == "job-1"
    assert "outputs" not in saved and "task_result" not in saved


@pytest.mark.parametrize("invalid", [False, -1, "NaN", "Infinity", "", None, "0.000001", "1e50", {"invalid": 0}])
async def test_invalid_amount_is_never_a_refund(tmp_path, monkeypatch, invalid):
    shop = BilledShop("kling3", tmp_path, monkeypatch, {"billing": [cash(invalid)]})
    assert (await shop.order()).cost_is_estimate


async def test_mismatched_response_does_not_close_the_original_job(tmp_path, monkeypatch):
    shop = BilledShop("kling4_flash", tmp_path, monkeypatch, {"id": "other", "billing": [cash(0)]})
    shop.refusal = "failed"
    with pytest.raises(ProviderPendingError) as error:
        await shop.order()
    assert error.value.actual_cny is None
    assert find_task(shop.out)["task_id"] == "job-1"


async def test_billed_download_failure_and_resume(tmp_path, monkeypatch):
    shop = BilledShop("kling3", tmp_path, monkeypatch, {"billing": [cash(".63")]})
    shop.lost = "502"
    with pytest.raises(ProviderPendingError) as error:
        await shop.order()
    assert error.value.job.actual_cny == find_task(shop.out)["actual_cost_cny"] == .63
    shop.lost = ""
    shop.bill = {}
    assert (await shop.order()).cost_cny == .63
    assert len(shop.bought) == 1


@pytest.mark.parametrize("paid", [0, .28])
async def test_fallback_total_includes_only_the_actual_failed_charge(tmp_path, monkeypatch, backup, paid):
    shop = BilledShop("kling3", tmp_path, monkeypatch, {"billing": [cash(paid)]})
    shop.settings.video_provider_fallback = "backup"
    shop.refusal = "temporary timeout"
    result = await shop.order(fallback_budget_cny=.5)
    assert backup.await_count == 1
    assert [a.actual_cny for a in result.video_attempts] == [paid, .5]
    assert not result.cost_is_estimate and result.cost_cny == paid + .5


async def test_missing_fallback_bill_does_not_hide_measured_kling_charge(monkeypatch):
    record = AsyncMock()
    monkeypatch.setattr(cost_ledger, "record", record)
    result = VideoResult(url="", video_attempts=[
        VideoAttempt("kling3", "kling-3.0", 5, 0), VideoAttempt("kling4_flash", "flash", 5, None)])
    await cost_ledger.record_video("web:example", result, "kling3", 5)
    assert [call.kwargs["actual_cny"] for call in record.await_args_list] == [0, None]


async def test_failure_overrun_consumes_the_fallback_budget(tmp_path, monkeypatch, backup):
    shop = BilledShop("kling3", tmp_path, monkeypatch, {"billing": [cash("98")]})
    shop.settings.video_provider_fallback = "backup"
    shop.refusal = "temporary timeout"
    with pytest.raises(ProviderTaskFailedError):
        await shop.order(fallback_budget_cny=.5)
    assert not backup.await_count


CHARGES = select(UsageCharge).filter_by(kind="project").order_by(UsageCharge.id)


@pytest_asyncio.fixture
async def slow(web_env, pipeline_spy):
    """A film whose first run was charged ¥3.00 for a video that is still on its way, in the second run too."""
    c, _, url, _ = await setup(web_env)
    entry = registry._entry((await c.get(url)).json()["video"]["name"])
    original, fn, whole = entry.fn, AsyncMock(), (await c.get(url)).json()["cost"]["estimated_total_cny"]
    pipeline_spy.setattr(entry, "fn", fn)

    async def start(how="/generate"):
        return (await c.post(url + how)).status_code

    async def failed(bill, how="/generate"):
        fn.side_effect = ProviderTaskFailedError("job-1 failed: content check", "job-1", actual_cny=bill)
        return await start(how)

    async def made(bill, listed=0):
        async def video(**order):
            result = await original(**order)
            if bill is not None:
                result.cost_cny, result.cost_is_estimate = bill, False
            if listed:  # the production loop lists what it bought, here up to one retry
                result.generated_frame_count = 1
                result.video_attempts = [
                    VideoAttempt(entry.caps.name, entry.caps.model, 5, cost, "") for cost in (bill, 3)[:listed]]
            return result

        fn.side_effect = video
        assert await start() == 202 and (await c.get(url)).json()["status"] == "reviewing"
        first = float((await charges())[0].amount_cny)
        assert (await c.post(url + "/clips/0/review", json={"action": "cancel"})).is_success
        return first

    async def charges():
        async with web_env["session_factory"]() as db:
            return (await db.execute(CHARGES)).scalars().all()

    async def books():
        """What the film says it cost, and what the customer was charged for it."""
        spent = (await c.get(url)).json()["cost"]["spent_cny"]
        return spent, pytest.approx(float(sum(charge.amount_cny for charge in await charges())), abs=.001)

    fn.side_effect = ProviderPendingError("job-1 is still running", "job-1")
    for _ in range(2):
        assert await start() == 202
        assert await books() == (3, 3)
    return SimpleNamespace(start=start, failed=failed, made=made, charges=charges, books=books, whole=whole, fn=fn,
                           conversation="web:" + url.rsplit("/", 1)[1])


@pytest.mark.parametrize("replacement,price", [(None, 3.21), (.7, .91)])
@pytest.mark.parametrize("bill,owed", [(None, 3), (0, 0), (.7, .7)])
async def test_a_slow_job_that_failed_costs_its_bill(slow, bill, owed, replacement, price):
    await slow.failed(bill)
    assert await slow.books() == (owed, owed)  # without another purchase
    await slow.made(replacement)
    assert "existing_task" not in slow.fn.await_args.kwargs
    total = pytest.approx(owed + price)
    assert await slow.books() == (total, total)


@pytest.mark.parametrize("bill,listed,total,first", [
    (None, 0, 3.21, 3), (.7, 0, .91, .7), (.7, 1, .91, .7), (.7, 2, 3.91, 3), (4, 0, 4.21, 3)])
async def test_a_slow_job_that_came_costs_its_bill(slow, bill, listed, total, first):
    assert await slow.made(bill, listed) == first  # the first charge, while the film waits for its review
    assert slow.fn.await_args.kwargs["existing_task"] == "job-1"
    assert await slow.books() == (total, total)


@pytest.mark.parametrize("bill,answer", [(0, 202), (.7, 402)])
async def test_a_bill_counts_although_another_run_does_not_fit_the_month(slow, web_env, bill, answer):
    async with web_env["session_factory"]() as db:
        db.add(Workspace(id=(await slow.charges())[0].workspace_id, name="customer", monthly_budget_cny=slow.whole))
        await db.commit()
    await slow.failed(bill)
    assert await slow.books() == (bill, bill)
    slow.fn.side_effect = ProviderPendingError("job-2 is still running", "job-2")
    assert await slow.start() == answer
    owed = bill + 3 * (answer == 202)
    assert await slow.books() == (owed, owed)


async def test_the_same_bill_twice_gives_back_once(slow, web_env):
    store = web_env["store"]
    saved = (await store.get(slow.conversation)).payload["prepared_storyboard"]
    for _ in range(2):  # the process stopped before the books of the film were saved
        await store.save(slow.conversation, prepared_storyboard=saved)
        await slow.failed(.7)
        assert await slow.books() == (.7, .7)


async def test_a_bill_changes_the_charge_it_belongs_to(slow, web_env):
    async with web_env["session_factory"]() as db:
        charge = (await db.execute(CHARGES)).scalars().first()
        charge.created_at = before = charge.created_at - timedelta(days=40)
        workspace = charge.workspace_id
        await db.commit()
    await slow.failed(.7)
    first, *others = await slow.charges()
    assert (first.workspace_id, first.created_at, float(first.amount_cny)) == (workspace, before, .7)
    assert not any(other.amount_cny for other in others) and (await usage.summary(workspace))["spent_cny"] == 0


@pytest.mark.parametrize("written,charged", [(False, 3), (True, 0)])
async def test_a_bill_the_ledger_did_not_confirm_is_written_again(slow, pipeline_spy, written, charged):
    """``written``: the charge was corrected and only the answer of the database got lost."""
    with_db = usage._with_db

    async def unsure(fn):
        settles = "settle" in fn.__qualname__
        if written or not settles:
            await with_db(fn)
        if settles:
            raise TimeoutError

    with pipeline_spy.context() as ledger:
        ledger.setattr(usage, "_with_db", unsure)
        await slow.failed(0)
    assert await slow.books() == (0, charged)
    await slow.made(.7)
    total = pytest.approx(.91)
    assert await slow.books() == (total, total)


@pytest.mark.parametrize("bill", [0, .7])
async def test_a_bill_counts_in_a_start_that_was_resumed(slow, web_env, pipeline_spy, bill):
    with pipeline_spy.context() as queued:  # the service restarts while the film waits for its turn
        queued.setattr(web_api.BackgroundTasks, "add_task", lambda *_: None)
        assert await slow.start() == 202
    web_api.get_generation_queue().__init__()
    await mark_interrupted_projects(session_factory=web_env["session_factory"])
    assert await slow.failed(bill, "/resume") == 202
    assert await slow.books() == (bill, bill)
    assert "reserved" not in [charge.status for charge in await slow.charges()]


async def test_the_bills_of_one_charge_add_up(monkeypatch):
    monkeypatch.setattr(usage, "settle", settle := AsyncMock(return_value=True))
    jobs = [*({"cost_cny": cost, "hold": "first"} for cost in (3, 3, 3, 6)), {"cost_cny": 3}]  # the last: no such hold
    review = {"enriched_clips": [{"open_videos": jobs}], "project_hold": {"id": "first", "limit": 8, "failed_cny": 9}}
    take_budget.open_project(review, SimpleNamespace(total=8, postprod=0))
    for job, bill, back, charge in zip(jobs, [2.5, 4, 0, 0, 0], [.5, 0, 3, 6, 0], [8, None, 5.5, 0, None]):
        settle.reset_mock()
        assert await take_budget.give_back(review, job, bill) == back
        await take_budget.settle_earlier(review["project_hold"])  # nothing is left to write
        assert settle.await_args_list == ([] if charge is None else [call("project", "first", charge)])


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setattr(get_settings(), "visual_video_provider", "kling4_flash")
    return "kling4_flash"


@pytest.mark.parametrize("amount,status", [(0, "released"), (.37, "settled"), (99, "unverified")])
async def test_failed_retake_uses_bill_up_to_quote(model, owed, pipeline_spy, tmp_path, amount, status):
    entry, settings = registry._entry(model), registry.get_settings
    shop = BilledShop(model, tmp_path, pipeline_spy, {"billing": [cash(amount)]})
    shop.refusal = "content check"
    # The fake pipeline deliberately ignores measured charges. Use the actual retake
    # loop with a picked frame, keeping the provider on the in-memory HTTP transport.
    pipeline_spy.setattr(i2v, "generate_clip", real_loop)
    pipeline_spy.setattr(registry, "get_settings", settings)
    pipeline_spy.setattr(entry, "fn", next(fn for at, name, fn in fakes._ORIGINALS if at is entry and name == "fn"))
    quote, body = await confirm(owed.member, owed.clip, request="another")
    batch = await receipt(owed.member, owed.url, await owed.member.post(owed.clip + "/review", json=body))
    step, = batch["receipts"]
    assert len(shop.bought) == 1
    assert step["task_id"] == "job-1" and step["actual_cny"] == amount
    assert batch["billing_status"] == status
    assert batch["settled_cny"] == min(amount, quote["rates"]["video"])
    charge, _ = await owed.seen(batch["batch_id"])
    assert charge["status"] == status
    assert bool(charge["receipts"]) == (status == "unverified")
