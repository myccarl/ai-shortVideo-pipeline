"""Exercise the real video adapters and accounting without a network or paid orders."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from config.settings import get_settings
from db.models import UsageCharge
from layers.L3_visual import image_to_video as i2v
from layers.L3_visual.image_to_video import generate_clip as real_loop
from layers.L3_visual.providers import registry
from layers.L3_visual.providers.base import ProviderPendingError, ProviderTaskFailedError, VideoAttempt, VideoResult
from layers.L3_visual.providers.task_receipt import find_task
from services.generation import cost_ledger, fakes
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


@pytest.mark.parametrize("actual", [None, 0, .7])
async def test_the_customer_pays_what_a_slow_job_cost_in_the_end(web_env, pipeline_spy, actual):
    c, _, url, _ = await setup(web_env)
    entry = registry._entry((await c.get(url)).json()["video"]["name"])
    made, fn = entry.fn, AsyncMock(side_effect=ProviderPendingError("job-1 is still running", "job-1"))
    pipeline_spy.setattr(entry, "fn", fn)

    async def charged():
        async with web_env["session_factory"]() as db:
            rows = (await db.execute(select(UsageCharge).filter_by(kind="project"))).scalars().all()
        return float(sum(row.amount_cny for row in rows))

    await c.post(url + "/generate")
    assert await charged() == pytest.approx((await c.get(url)).json()["cost"]["spent_cny"], abs=.01)  # the quote
    fn.side_effect = ProviderTaskFailedError("job-1 failed: content check", "job-1", actual_cny=actual)
    await c.post(url + "/generate")
    fn.side_effect = made  # a new job
    await c.post(url + "/generate")

    film = (await c.get(url)).json()
    assert film["status"] == "reviewing" and "existing_task" not in fn.await_args.kwargs
    assert (await c.post(url + "/clips/0/review", json={"action": "cancel"})).is_success
    assert await charged() == pytest.approx(film["cost"]["spent_cny"], abs=.02)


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
