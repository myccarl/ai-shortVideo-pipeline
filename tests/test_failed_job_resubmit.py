"""A job the provider took and then failed is over, but it may still be on the bill.

So it keeps its id and its price, a rerun submits a new job beside the old receipt, and nothing
more is bought without asking unless the fault was a passing one and the budget has room for it.
A job that is still running is collected by the next attempt, whichever model took it.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

import layers.L3_visual.image_to_video as i2v
from config.settings import Settings, get_settings
from db.models import UsageCharge
from layers.L2_creative.style_engine import get_template
from layers.L3_visual.image_to_video import generate_clip as real_loop
from layers.L3_visual.providers import registry
from layers.L3_visual.providers.base import (
    ImageResult,
    ProviderPendingError,
    ProviderTaskFailedError,
    VideoResult,
)
from layers.L3_visual.providers.task_receipt import find_task
from services.ecom import library
from services.generation import cost
from services.generation.fakes import install_fake_pipeline, uninstall_fake_pipeline
from services.generation.notifier import RecordingNotifier
from services.generation.orchestrator import GenerationOrchestrator
from services.generation.state import ConversationStateStore
from tests.http_fakes import mp4_bytes, png_bytes
from tests.test_fake_pipeline_round1 import _NoopFactory, _NoopPersistence
from tests.test_ecom_web import _png
from tests.test_frame_review import setup
from tests.test_product_subjects import pipeline_spy  # noqa: F401
from tests.test_stale_engine import completed
from tests.test_take_budget import confirm, ready, receipt
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio
VIDEO_URL = "https://cdn.example.com/clip.mp4"
REFUSED, TIMED_OUT = "blocked by the content check", "the model timed out"
REFUSED_POLITELY = "内容审核未通过，请修改提示词，稍后重试"


class FakeApi:
    """Answers the routes of all three backends. The jobs numbered in ``failing`` end as failed.
    ``outages``: how many polls of a job get no answer. ``stops_at``: the job whose poll the process does not survive."""

    def __init__(self):
        self.submitted: list[str] = []
        self.failing, self.reason, self.code, self.outages, self.stops_at = {1}, REFUSED, "", {}, 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if str(request.url) == VIDEO_URL:
            return httpx.Response(200, content=mp4_bytes(), headers={"content-type": "video/mp4"})
        if path.endswith("/models"):
            inputs = [{"name": "prompt"}, {"name": "image_url"}, {"name": "duration"}]
            data = [{"id": "seedance-2.0-frames", "inputs": inputs}] if "imagine" in request.url.host else []
        elif path.endswith("/assets/files/uploads"):
            data = {"id": "asset", "upload_url": "https://storage.example.com/upload"}
        elif request.method == "PUT":
            data = {}
        elif path.endswith("/assets/files/asset/status"):
            data = {"status": "finished"}
        elif request.method == "POST":
            self.submitted.append(f"job-{len(self.submitted) + 1}")
            data = {"id": self.submitted[-1], "status": "queued"}
        else:
            job = re.search(r"job-\d+", path)[0]
            n = int(job[4:])
            if n == self.stops_at:
                self.stops_at = 0
                raise asyncio.CancelledError
            if self.outages.get(n):
                self.outages[n] -= 1
                raise httpx.ReadTimeout("no answer", request=request)
            data = {"id": job, "status": "completed", "url": VIDEO_URL}
            if n in self.failing:
                data = {"id": job, "status": "failed", "error": {"code": self.code, "message": self.reason}}
        return httpx.Response(200, json={"status": "success", "data": data})

    def serve(self, monkeypatch, module):
        real_client = httpx.AsyncClient

        async def no_sleep(_delay):
            return None

        monkeypatch.setattr(module, "asyncio", SimpleNamespace(**{**vars(module.asyncio), "sleep": no_sleep}))
        monkeypatch.setattr(module, "httpx", SimpleNamespace(**{**vars(httpx), "AsyncClient": lambda **kw: real_client(
            **{**kw, "transport": httpx.MockTransport(self.handler)})}))


@pytest.fixture(params=("openrouter", "wanyou", "imagineart"))
def job(request, monkeypatch, tmp_path):
    module = importlib.import_module(f"layers.L3_visual.providers.{request.param}")
    settings = Settings(_env_file=None, openrouter_api_key="test-key", wanyou_api_key="test-key",
                        imagine_api_key="test-key", video_provider_fallback="")
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(registry, "get_settings", lambda: settings)
    api = FakeApi()
    api.serve(monkeypatch, module)
    frame, out = tmp_path / "frame.png", tmp_path / "clip.mp4"
    frame.write_bytes(png_bytes())

    async def run(**kw):
        return await registry.generate_video(
            image_path=str(frame), prompt="pan", output_path=str(out), duration_sec=5, provider=request.param, **kw)

    run.api, run.out, run.settings, run.provider = api, out, settings, request.param
    return run


@pytest.fixture
def backup(monkeypatch):
    """A second model for VIDEO_PROVIDER_FALLBACK, ¥0.50 for five seconds, reported by its API."""

    async def shoot(**kw):
        Path(kw["output_path"]).write_bytes(mp4_bytes())
        return VideoResult(url="backup", local_path=kw["output_path"], duration_sec=5,
                           cost_cny=0.5, cost_is_estimate=False)

    registry.list_providers()  # registers the built-in providers first
    shoot = AsyncMock(side_effect=shoot)
    monkeypatch.setitem(registry._REGISTRY, "backup", registry._Entry(
        caps=registry.ProviderCapabilities(name="backup", label="backup", model="backup", durations=(5,)),
        fn=shoot, cost_fn=lambda d: 0.1 * d))
    return shoot


# ── the three backends and the registry ──


async def test_a_rerun_submits_a_new_job_beside_the_failed_receipt(job):
    with pytest.raises(ProviderTaskFailedError, match="job-1.*" + REFUSED) as failed:
        await job()
    assert failed.value.task_id == "job-1"

    result = await job()

    assert job.api.submitted == ["job-1", "job-2"] and result.task_id == "job-2"
    old, = job.out.parent.glob("*.failed")
    old = json.loads(old.read_text())
    assert (old["task_id"], old["status"]) == ("job-1", "failed") and REFUSED in old["last_error"]
    assert find_task(job.out)["task_id"] == "job-2"


async def test_a_broken_poll_still_resumes_the_same_job(job):
    job.api.failing, job.api.outages = set(), {1: 1}
    with pytest.raises(ProviderPendingError) as pending:
        await job()
    assert pending.value.task_id == "job-1"
    assert (await job()).task_id == "job-1"
    assert job.api.submitted == ["job-1"] and not list(job.out.parent.glob("*.failed"))


async def test_the_next_model_is_bought_after_a_passing_fault_and_both_are_counted(job, backup):
    job.settings.video_provider_fallback = "backup"
    job.api.reason = TIMED_OUT

    result = await job(fallback_budget_cny=0.5)

    assert result.provider == "backup" and job.api.submitted == ["job-1"]
    assert [code for code, _ in result.provider_warnings] == ["PROVIDER_FALLBACK"]
    assert [(a.provider, a.actual_cny) for a in result.video_attempts] == [(job.provider, None), ("backup", 0.5)]
    assert result.cost_cny == round(registry.estimate_cost(job.provider, 5) + 0.5, 4) and result.cost_is_estimate


@pytest.mark.parametrize("reason,left,code", [
    (TIMED_OUT, 0.49, ""), (TIMED_OUT, 0.0, ""), (REFUSED, 99.0, ""), ("failed", 99.0, ""),
    (REFUSED_POLITELY, 99.0, ""), ("please try again later, temporarily", 99.0, "content_policy_violation")])
async def test_otherwise_the_failed_job_is_the_last_one(job, backup, reason, left, code):
    job.settings.video_provider_fallback = "backup"
    job.api.reason, job.api.code = reason, code
    with pytest.raises(ProviderTaskFailedError) as failed:
        await job(fallback_budget_cny=left)
    assert job.api.submitted == ["job-1"] and not backup.await_count
    assert [a.provider for a in failed.value.video_attempts] == [job.provider]


@pytest.mark.parametrize("reason,passing", [
    (REFUSED_POLITELY, False),
    ("输出视频可能包含敏感信息，请稍后重试", False),
    ("提交内容违反平台规范，稍后再试", False),
    ("Your request was rejected by our safety system. Please try again later.", False),
    ("Temporarily declined: please revise your prompt and try again later", False),
    ("审核超时，请稍后重试", True),
    ("服务繁忙，请稍后重试", True),
    ("Service temporarily unavailable, please try again later", True),
    ("the job expired before a worker was free", True),
])
async def test_a_refusal_is_no_passing_fault_however_politely_it_is_worded(reason, passing):
    assert ProviderTaskFailedError(f"job-1 failed: {reason}", "job-1").transient is passing


# ── a confirmed take ──


async def test_a_confirmed_take_keeps_its_reservation_and_the_job_id(web_env, pipeline_spy):  # noqa: F811
    c, url, clip = await ready(web_env, picked=True)
    before = (await c.get(url)).json()["cost"]["spent_cny"]
    q, body = await confirm(c, clip)  # two takes
    price = q["rates"]["video"]
    fn = AsyncMock(side_effect=ProviderTaskFailedError(f"job-1 failed: {REFUSED}", "job-1"))
    pipeline_spy.setattr(registry._entry(q["provider"]), "fn", fn)

    batch = await receipt(c, url, await c.post(clip + "/review", json=body))

    bought, = batch["receipts"]
    assert (bought["state"], bought["task_id"], bought["amount_cny"]) == ("unknown", "job-1", price)
    assert batch["billing_status"] == "unverified" and batch["settled_cny"] == price
    assert fn.await_count == 1  # the second take was not bought
    assert (await c.post(clip + "/review", json=body)).json()["replayed"] and fn.await_count == 1
    async with web_env["session_factory"]() as db:
        charge = (await db.execute(select(UsageCharge).filter_by(kind="clip_regen"))).scalar_one()
        assert (charge.status, float(charge.amount_cny)) == ("unverified", price)
    # Another try needs a new confirmation, which is checked against what is left.
    spent = round(before + price, 2)
    assert (await c.get(url)).json()["cost"]["spent_cny"] == pytest.approx(spent, abs=0.01)
    again, _ = await confirm(c, clip)
    assert again["spent_cny"] == pytest.approx(q["spent_cny"] + price)
    pipeline_spy.setattr(get_settings(), "project_budget_cny", q["spent_cny"] + q["reserved_cny"] + q["total_cny"])
    assert not (await confirm(c, clip))[0]["affordable"]


# ── a film on the web ──


async def test_a_failed_first_shot_is_counted_when_the_film_starts_again(web_env, pipeline_spy):  # noqa: F811
    c, _, url, _ = await setup(web_env)
    plan = (await c.get(url)).json()
    entry = registry._entry(plan["video"]["name"])
    working, price = entry.fn, registry.estimate_cost(entry.caps.name, plan["shots"][0]["duration_sec"])
    fn = AsyncMock(side_effect=ProviderTaskFailedError(f"job-1 failed: {REFUSED}", "job-1"))
    pipeline_spy.setattr(entry, "fn", fn)

    assert (await c.post(url + "/generate")).is_success

    film = (await c.get(url)).json()
    assert film["status"] == "failed" and "job-1" in film["error"] and film["shots"][0]["status"] == "pending"
    assert film["cost"]["spent_cny"] == pytest.approx(price, abs=0.01)
    async with web_env["session_factory"]() as db:
        charge = (await db.execute(select(UsageCharge).filter_by(kind="project"))).scalar_one()
        assert (charge.status, float(charge.amount_cny)) == ("settled", pytest.approx(price, abs=0.01))
    whole = film["cost"]["estimated_total_cny"]
    pipeline_spy.setattr(entry, "fn", working)
    pipeline_spy.setattr(get_settings(), "project_budget_cny", whole + price - 0.02)
    assert (await c.post(url + "/generate")).status_code == 400
    pipeline_spy.setattr(get_settings(), "project_budget_cny", whole + price + 0.02)
    assert (await c.post(url + "/generate")).is_success
    film = (await c.get(url)).json()
    assert film["status"] == "reviewing" and film["cost"]["spent_cny"] >= 2 * price


async def test_a_first_shot_that_is_still_running_is_paid_once_when_the_film_starts_again(  # noqa: F811
        web_env, pipeline_spy):
    c, _, url, _ = await setup(web_env)
    entry = registry._entry((await c.get(url)).json()["video"]["name"])
    working, fn = entry.fn, AsyncMock(side_effect=ProviderPendingError("job-1 is still running", "job-1"))
    pipeline_spy.setattr(entry, "fn", fn)
    assert (await c.post(url + "/generate")).is_success
    assert (await c.get(url)).json()["status"] == "failed"
    fn.side_effect = working
    assert (await c.post(url + "/generate")).is_success
    assert fn.await_args.kwargs["existing_task"] == "job-1"
    film = (await c.get(url)).json()
    assert film["status"] == "reviewing" and film["cost"]["spent_cny"] == 3.21  # like a film without a hitch
    assert (await c.post(url + "/clips/0/review", json={"action": "cancel"})).is_success
    async with web_env["session_factory"]() as db:
        charges = (await db.execute(select(UsageCharge).filter_by(kind="project"))).scalars().all()
    assert [charge.status for charge in charges] == ["settled", "settled"]
    assert float(sum(charge.amount_cny for charge in charges)) == film["cost"]["spent_cny"]


@pytest_asyncio.fixture
async def second_shot(web_env, pipeline_spy):  # noqa: F811
    """A film with a shot to its name and nothing but its reservation to limit it. ``film.fn`` makes the next one."""
    c, _, url, _ = await setup(web_env)
    pipeline_spy.setattr(get_settings(), "project_budget_cny", 0.0)
    assert (await c.post(url + "/generate")).is_success
    entry = registry._entry((await c.get(url)).json()["video"]["name"])
    film = SimpleNamespace(working=entry.fn, fn=AsyncMock(), price=registry.estimate_cost(entry.caps.name, 4))
    pipeline_spy.setattr(entry, "fn", film.fn)

    async def press(action="continue", **confirmed):
        """What the press answers, the project after it, and the charge that holds its money."""
        answer = await c.post(url + "/clips/0/review", json={"action": action, **confirmed})
        project = (await c.get(url)).json()
        async with web_env["session_factory"]() as db:
            charge = (await db.execute(select(UsageCharge).filter_by(kind="project"))).scalar_one()
        return answer, project, (charge.status, float(charge.amount_cny))

    film.press = press
    return film


async def test_continue_needs_a_new_yes_once_the_reservation_is_used_up(second_shot):
    film = second_shot
    film.fn.side_effect = ProviderTaskFailedError(f"job-2 failed: {REFUSED}", "job-2")
    answer, project, charge = await film.press()
    # The numbers of the plan: ¥6.07 reserved, ¥3.21 for the first shot and ¥2.40 for a video of the second.
    assert answer.status_code == 202 and project["status"] == "failed"
    assert (project["cost"]["spent_cny"], charge) == (5.61, ("reserved", 6.07))
    short = project["cost"]["continue_extra_cny"]
    assert short == film.price == 2.4

    for confirmed in ({}, {"max_cost_cny": short - 0.01}):
        answer, project, charge = await film.press(**confirmed)
        assert answer.status_code == 409 and "¥2.40" in answer.json()["detail"]
    assert film.fn.await_count == 1 and project["cost"]["spent_cny"] == 5.61 and charge == ("reserved", 6.07)

    answer, project, charge = await film.press(max_cost_cny=short)
    assert answer.status_code == 202 and film.fn.await_count == 2
    assert project["cost"]["spent_cny"] == 8.01 and charge == ("reserved", 8.47)
    _, _, charge = await film.press("cancel")
    assert charge == ("settled", 8.01)


async def test_continue_collects_the_video_that_is_still_running(second_shot):
    film = second_shot
    film.fn.side_effect = ProviderPendingError("job-2 is still running", "job-2")
    for _ in range(2):  # the second press only asks for it again
        answer, project, charge = await film.press()
        assert answer.status_code == 202 and project["status"] == "failed"
        assert project["cost"]["spent_cny"] == 5.61 and not project["cost"]["continue_extra_cny"]
    film.fn.side_effect = film.working
    answer, project, charge = await film.press()
    assert answer.status_code == 202 and project["status"] == "reviewing" and project["current_review_index"] == 1
    assert len({(kw["image_path"], kw["prompt"]) for _, kw in film.fn.await_args_list}) == 1
    assert [kw.get("existing_task") for _, kw in film.fn.await_args_list] == [None, "job-2", "job-2"]
    assert charge == ("reserved", 6.07) and project["cost"]["spent_cny"] == project["cost"]["estimated_total_cny"]


async def test_a_running_video_that_failed_for_free_comes_off_the_books(second_shot, monkeypatch):
    """Fliq keeps the job in a state file of its own, and charges nothing for a failed one."""
    film = second_shot
    monkeypatch.setattr("services.generation.orchestrator.RESUMABLE_PROVIDERS", ())  # it finds its job by itself
    film.fn.side_effect = [ProviderPendingError("job-2 is still running"), RuntimeError("job-2 failed")]
    await film.press()
    _, project, _ = await film.press()
    assert project["cost"]["spent_cny"] == pytest.approx(3.21, abs=0.01)


@pytest.mark.parametrize("actual", [None, 0, .35])
async def test_failed_refresh_uses_invoice_or_holds_quote(web_env, actual):  # noqa: F811
    c = web_env["client"]
    with pytest.MonkeyPatch.context() as patch:
        url, product = await completed(web_env, patch)
        library.update_product(product, {}, [("cup.png", _png((20, 200, 80)))])
        plan = (await c.get(url + "/refresh-plan")).json()
        before = (await c.get(url)).json()
        entry = registry._entry(before["video"]["name"])
        fn = AsyncMock(side_effect=ProviderTaskFailedError(f"job-1 failed: {REFUSED}", "job-1", actual_cny=actual))
        patch.setattr(entry, "fn", fn)
        quoted = plan["items"][0]
        assert quoted["kind"] == "reshoot"
        assert (await c.post(url + "/refresh", json={"plan_id": plan["plan_id"]})).status_code == 202
        film = (await c.get(url)).json()
        assert fn.await_count == 1 and film["status"] == "completed"
        assert [s["status"] for s in film["shots"]] == [s["status"] for s in before["shots"]]
        price = registry.estimate_cost(entry.caps.name, film["shots"][quoted["index"]]["duration_sec"])
        expected = price if actual is None else actual
        assert film["cost"]["spent_cny"] == pytest.approx(before["cost"]["spent_cny"] + expected, abs=0.01)
        async with web_env["session_factory"]() as db:
            charge = (await db.execute(select(UsageCharge).filter_by(kind="refresh"))).scalar_one()
            if actual == 0:
                assert charge.status == "released"
            else:
                assert float(charge.amount_cny) == pytest.approx(quoted["cost_cny"] if actual is None else actual, abs=0.01)


# ── the automatic job ──


@pytest.fixture
def film(monkeypatch, tmp_path):
    """The automatic job on the production clip loop, registry, OpenRouter and WanYou. Only the network is fake."""
    cfg, api = get_settings(), FakeApi()
    for key, value in dict(output_dir=tmp_path, visual_video_provider="openrouter", openrouter_api_key="test-key",
                           wanyou_api_key="test-key", wanyou_cny_per_sec=0.72,  # ¥3.60 for five seconds, like OpenRouter
                           video_provider_fallback="", project_budget_cny=0.0).items():
        monkeypatch.setattr(cfg, key, value)
    backends = {name: registry._entry(name).fn for name in ("openrouter", "wanyou")}

    frames = []

    async def picture(**kw):
        frames.append(kw["output_path"])
        Path(kw["output_path"]).write_bytes(png_bytes())
        return ImageResult(url="", local_path=kw["output_path"])

    orch = GenerationOrchestrator(
        state_store=ConversationStateStore(session_factory=_NoopFactory(), db_timeout_sec=0.05),
        notifier=RecordingNotifier(), persistence=_NoopPersistence(session_factory=_NoopFactory()))
    install_fake_pipeline(force=True)
    with pytest.MonkeyPatch.context() as patch:
        for name, backend in backends.items():
            api.serve(patch, importlib.import_module(f"layers.L3_visual.providers.{name}"))
            patch.setattr(registry._entry(name), "fn", backend)
        patch.setattr(i2v, "generate_clip", real_loop)
        patch.setattr(i2v, "generate_image", picture)
        patch.setattr(i2v, "inspect_text_artifacts", lambda *_: SimpleNamespace(has_artifacts=False))
        patch.setattr(i2v, "_inspect_video_text_artifacts", lambda *_: None)
        finalize = AsyncMock(return_value={})
        patch.setattr(GenerationOrchestrator, "finalize", finalize)

        async def run(shots_paid: float, *, fallback: str = ""):
            """``shots_paid``: how many shots like the first one the project budget pays for."""
            patch.setattr(cfg, "project_budget_cny", round(shots_paid * SHOT, 4))
            patch.setattr(cfg, "video_provider_fallback", fallback)
            await orch.run_auto_job("chat", "手冲咖啡", choice_idx=1, source="test", job_id="film")
            return finalize.await_args.args[1]

        run.api, run.dir, run.orch, run.frames = api, tmp_path, orch, frames
        yield run
    uninstall_fake_pipeline()


SHOT = 4.0  # a little more than one five-second OpenRouter shot costs (¥3.60 + a first frame + the voice)


def failed_receipts(folder: Path) -> list[str]:
    return [json.loads(p.read_text())["task_id"] for p in folder.rglob("*.failed")]


async def test_the_automatic_job_retries_a_passing_fault_and_keeps_the_old_receipt(film):
    film.api.reason = TIMED_OUT

    review = await film(4)

    shots = len(review["enriched_clips"])
    assert film.api.submitted == [f"job-{n}" for n in range(1, shots + 2)]  # one shot was bought twice
    assert failed_receipts(film.dir) == ["job-1"]
    first = Path(review["output_dir"]) / f"clip_{review['enriched_clips'][0]['clip_no']:02d}.mp4"
    assert find_task(first)["task_id"] == "job-2"
    video, picture = registry.estimate_cost("openrouter", 5), get_settings().image_cost_cny
    planned = sum(cost.estimate_clip_cost("openrouter", s["duration_sec"], narration_chars=len(s["narration_segment"]),
                                          fresh_first_frame=s["first_frame_source"] == "fresh").total
                  for s in review["enriched_clips"])
    assert review["spent_cny"] == pytest.approx(planned + video + picture, abs=0.02)


@pytest.mark.parametrize("reason,shots_paid", [(TIMED_OUT, 1.5), (REFUSED, 9), (REFUSED_POLITELY, 9)])
async def test_the_automatic_job_buys_no_second_video(film, reason, shots_paid):
    film.api.reason = reason
    with pytest.raises(ProviderTaskFailedError, match="job-1.*" + reason):
        await film(shots_paid)
    assert film.api.submitted == failed_receipts(film.dir) == ["job-1"]


@pytest.mark.parametrize("shots_paid,bought", [(1.2, 1), (1.0, 0)])
async def test_a_fallback_is_paid_from_the_same_budget(film, backup, shots_paid, bought):
    film.api.reason = TIMED_OUT
    # Either way the budget has no room for the second shot, so the job stops there.
    with pytest.raises(RuntimeError, match="剩余项目预算不够" if bought else "job-1"):
        await film(shots_paid, fallback="backup")
    assert film.api.submitted == ["job-1"] and backup.await_count == bought


def shot_of(film, n: int = 1) -> dict:
    """The receipt of a shot's video that is still open or has come."""
    return find_task(next(film.dir.rglob(f"clip_{n:02d}_first_frame.png")).with_name(f"clip_{n:02d}.mp4"))


@pytest.mark.parametrize("shots_paid,broken,failing,ends_with", [
    (2, 1, {1}, "剩余项目预算不够"),  # the second attempt collects WanYou's video, and nothing is left for shot 2
    (1.875, 1, {1}, "剩余项目预算不够"),  # the same, though both videos have used the budget up
    (2, 9, {1}, "job-2"),  # WanYou never answers: the job stops with the id of its task
    (2, 1, {1, 2}, "job-2.*" + TIMED_OUT),  # WanYou's job fails after all, and nothing is left for a third
])
async def test_a_fallback_that_is_still_running_is_collected_not_bought_again(
        film, shots_paid, broken, failing, ends_with):
    film.api.reason, film.api.failing, film.api.outages = TIMED_OUT, failing, {2: broken}
    with pytest.raises(RuntimeError, match=ends_with):
        await film(shots_paid, fallback="wanyou")  # ¥8 or ¥7.50 for videos of ¥3.60
    assert film.api.submitted == ["job-1", "job-2"] and len(film.frames) == 1
    assert sorted(failed_receipts(film.dir)) == [f"job-{n}" for n in sorted(failing)]
    if failing == {1}:
        assert (shot_of(film)["provider"], shot_of(film)["task_id"]) == ("wanyou", "job-2")


@pytest_asyncio.fixture
async def second_scene(film, monkeypatch):
    """The first shot is done. ``film.shoot()`` starts from what is stored, like a run after a restart."""
    monkeypatch.setattr(get_settings(), "video_provider_fallback", "wanyou")
    film.api.failing, film.api.reason = {2}, TIMED_OUT
    orch = film.orch
    await orch.start_script("chat", "vertical", "手冲咖啡")
    await orch.confirm_plan("chat")

    async def stored():
        return (await orch.state_store.get("chat")).payload["pending_visual_clip_review"]

    async def store(review):
        await orch.state_store.save("chat", pending_visual_clip_review=review)

    async def shoot():
        await orch.generate_next_clip("chat", await stored(), start_index=1)

    before = await stored()

    def costs(*jobs, frames=1):
        """What the film has cost once ``jobs`` were bought for the second shot. The voice adds a cent."""
        videos = sum(registry.estimate_cost(name, before["enriched_clips"][1]["duration_sec"]) for name in jobs)
        return pytest.approx(before["spent_cny"] + videos + frames * get_settings().image_cost_cny, abs=0.02)

    film.stored, film.store, film.shoot, film.costs = stored, store, shoot, costs
    return film


@pytest.mark.parametrize("cut_off", [(), (asyncio.CancelledError, ProviderPendingError)])
async def test_a_process_that_stops_during_the_fallback_buys_no_third_video(second_scene, cut_off):
    film = second_scene
    if cut_off:
        film.api.stops_at, film.api.outages = 3, {3: 1}
    for error in cut_off:  # the process stops, and the next run finds the video still in the making
        with pytest.raises(error):
            await film.shoot()
        assert (await film.stored())["spent_cny"] == film.costs("openrouter", "wanyou")
    await film.shoot()

    review = await film.stored()
    assert film.api.submitted == ["job-1", "job-2", "job-3"] and len(film.frames) == 2
    assert review["spent_cny"] == film.costs("openrouter", "wanyou")
    assert review["enriched_clips"][1]["versions"][-1]["inputs"]["provider"] == "wanyou"
    assert not review["enriched_clips"][1].get("open_videos")


async def test_a_job_that_cannot_be_asked_for_again_stays_on_the_books(second_scene, backup, monkeypatch):
    film, made = second_scene, backup.side_effect
    monkeypatch.setattr(get_settings(), "video_provider_fallback", "backup")
    backup.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await film.shoot()
    assert (await film.stored())["spent_cny"] == film.costs("openrouter", "backup")
    backup.side_effect = made
    await film.shoot()
    assert film.api.submitted == ["job-1", "job-2", "job-3"] and backup.await_count == 1
    assert (await film.stored())["spent_cny"] == film.costs("openrouter", "backup", "openrouter", frames=2)


@pytest.mark.parametrize("missing,error", [
    ("clip_02.mp4.openrouter.json", ProviderPendingError), ("clip_02_first_frame.png", FileNotFoundError)])
async def test_a_running_video_nobody_can_ask_for_is_not_replaced(second_scene, missing, error):
    film = second_scene
    film.api.failing, film.api.outages = set(), {2: 1}
    with pytest.raises(ProviderPendingError, match="job-2"):
        await film.shoot()
    file, = film.dir.rglob(missing)
    content = file.read_bytes()
    file.unlink()
    with pytest.raises(error):
        await film.shoot()
    assert film.api.submitted == ["job-1", "job-2"] and (await film.stored())["spent_cny"] == film.costs("openrouter")
    file.write_bytes(content)
    await film.shoot()
    assert film.api.submitted == ["job-1", "job-2"] and (await film.stored())["spent_cny"] == film.costs("openrouter")


async def test_a_changed_shot_buys_its_own_video_and_the_old_one_stays_on_the_books(second_scene):
    film = second_scene
    film.api.failing, film.api.outages = set(), {2: 1}
    with pytest.raises(ProviderPendingError):
        await film.shoot()
    review = await film.stored()
    review["enriched_clips"][1]["kling_prompt"] += ", in slow motion"
    await film.store(review)
    await film.shoot()
    assert film.api.submitted == ["job-1", "job-2", "job-3"]
    assert (await film.stored())["spent_cny"] == film.costs("openrouter", "openrouter", frames=2)


@pytest.mark.parametrize("spare,ends_with", [
    (-0.5, "还差 ¥0.50"), (-0.01, "job-2"), (0.49, "job-2"), (0.51, "")])  # a cent is only rounding
async def test_the_reservation_covers_the_shot_and_its_fallback(second_scene, backup, monkeypatch, spare, ends_with):
    film = second_scene
    monkeypatch.setattr(get_settings(), "video_provider_fallback", "backup")  # ¥0.50, it only makes five seconds
    review = await film.stored()
    first, second = review["enriched_clips"][:2]
    planned = cost.estimate_clip_cost("openrouter", second["duration_sec"], narration_chars=len(
        second["narration_segment"]), fresh_first_frame=True).total
    review["project_hold"] = {"id": "film", "postprod": 0.2, "limit": first["versions"][0]["total_cny"]
                              + planned + 0.2 + spare}
    await film.store(review)
    if ends_with:
        with pytest.raises((cost.BudgetExceeded, ProviderTaskFailedError), match=ends_with):
            await film.shoot()
    else:
        await film.shoot()
    assert len(film.api.submitted) == (1 if "还差" in ends_with else 2) and backup.await_count == (not ends_with)


async def test_a_collected_video_is_on_the_books_once(film):
    film.api.reason, film.api.outages = TIMED_OUT, {2: 1}
    review = await film(9, fallback="wanyou")
    clips = review["enriched_clips"]
    assert len(film.api.submitted) == len(clips) + 1 and not clips[0]["open_videos"]
    assert clips[0]["versions"][0]["inputs"]["provider"] == "wanyou"
    planned = sum(cost.estimate_clip_cost("openrouter", s["duration_sec"], narration_chars=len(s["narration_segment"]),
                                          fresh_first_frame=s["first_frame_source"] == "fresh").total for s in clips)
    assert review["spent_cny"] == pytest.approx(planned + registry.estimate_cost("openrouter", 5), abs=0.02)


async def shoot(folder: Path, **kw):
    return await i2v.generate_clip(
        image_prompt="a cup", kling_prompt="pan", output_path=str(folder / "clip.mp4"), duration_sec=5,
        style=get_template("hot_news_commentary"), clip_no=1, provider="openrouter", **kw)


async def test_the_pending_error_says_what_it_takes_to_collect_the_video(film):
    film.api.failing, film.api.outages = set(), {1: 1}
    with pytest.raises(ProviderPendingError) as pending:
        await shoot(film.dir)
    clip = await shoot(film.dir, first_frame_path=pending.value.first_frame, existing_task=pending.value.task_id)
    assert film.api.submitted == ["job-1"] and len(film.frames) == 1
    assert clip.first_frame_source == "fresh"  # made for this shot, not the end of the one before


@pytest.mark.parametrize("failing,outages", [({2}, {}), (set(), {2: 1})])
async def test_an_extra_candidate_that_never_came_is_counted_too(film, monkeypatch, failing, outages):
    monkeypatch.setattr(get_settings(), "video_candidates", 2)
    film.api.failing, film.api.outages = failing, outages
    clip = await shoot(film.dir)
    assert film.api.submitted == ["job-1", "job-2"] and len(failed_receipts(film.dir)) == len(failing)
    assert len(clip.video_attempts) == 2 and clip.cost_is_estimate
    assert clip.cost_cny == 2 * registry.estimate_cost("openrouter", 5)


async def test_a_model_that_took_over_leaves_less_for_another_take(film, backup, monkeypatch):
    film.api.reason = TIMED_OUT
    cfg = get_settings()
    monkeypatch.setattr(cfg, "video_provider_fallback", "backup")
    monkeypatch.setattr(cfg, "text_artifact_guard_blocking", True)
    monkeypatch.setattr(i2v, "_inspect_video_text_artifacts", lambda *_: SimpleNamespace(reason="a watermark"))
    another = registry.estimate_cost("openrouter", 5) + cfg.image_cost_cny
    clip = await shoot(film.dir, retry_budget_cny=another + 0.4)  # the backup takes ¥0.50 of it
    assert "watermark" in clip.artifact_warning
    assert film.api.submitted == ["job-1"] and backup.await_count == 1


async def test_a_failed_retry_carries_what_was_bought_before_it(film, monkeypatch):
    monkeypatch.setattr(get_settings(), "text_artifact_guard_blocking", True)
    monkeypatch.setattr(i2v, "_inspect_video_text_artifacts", lambda *_: SimpleNamespace(reason="a watermark"))
    film.api.failing = {2}
    with pytest.raises(ProviderTaskFailedError, match="job-2") as failed:
        await shoot(film.dir)
    assert len(failed.value.video_attempts) == failed.value.generated_frame_count == 2


@pytest.mark.parametrize("cap,bought", [(0, 1), (100, 0)])
async def test_a_cap_the_caller_did_not_pass_on_buys_no_fallback(film, backup, monkeypatch, cap, bought):
    film.api.reason = TIMED_OUT
    monkeypatch.setattr(get_settings(), "video_provider_fallback", "backup")
    monkeypatch.setattr(get_settings(), "project_budget_cny", cap)
    if bought:
        assert (await shoot(film.dir)).provider == "backup"
    else:
        with pytest.raises(ProviderTaskFailedError):
            await shoot(film.dir)
    assert backup.await_count == bought


@pytest.mark.parametrize("state", ["missing", "completed"])
async def test_restart_without_checkpointed_id_never_resubmits_fallback(second_scene, state, monkeypatch):
    film = second_scene
    if state == "missing":
        film.api.stops_at = 3
    else:
        entry = registry._entry("wanyou")
        original = entry.fn

        async def interrupted(**kwargs):
            await original(**kwargs)  # Receipt and video saved, project not saved yet.
            raise asyncio.CancelledError

        monkeypatch.setattr(entry, "fn", interrupted)
    with pytest.raises(asyncio.CancelledError):
        await film.shoot()
    before = (await film.stored())["spent_cny"]
    receipt, = film.dir.rglob("clip_02.mp4.wanyou.json")
    if state == "missing":
        receipt.unlink()
        for _ in range(2):
            with pytest.raises(ProviderPendingError):
                await film.shoot()
            assert (await film.stored())["spent_cny"] == before
    else:
        monkeypatch.setattr(entry, "fn", original)
        await film.shoot()
        assert not (await film.stored())["enriched_clips"][1].get("open_videos")
        assert shot_of(film, 2)["task_id"] == "job-3"
    assert film.api.submitted == ["job-1", "job-2", "job-3"]


@pytest.mark.parametrize("real_frames", [False, True])
async def test_first_shot_resume_uses_only_remaining_budget(web_env, pipeline_spy, real_frames):
    from layers.L3_visual.providers import openrouter

    cfg = get_settings()
    pipeline_spy.setattr(cfg, "visual_video_provider", "openrouter")
    pipeline_spy.setattr(cfg, "openrouter_api_key", "test-key")
    api = FakeApi()
    api.failing, api.outages = set(), {1: 2}
    if real_frames:
        # Exercise the real frame counter with local, simulated images.
        pipeline_spy.setattr(i2v, "generate_clip", real_loop)
        pipeline_spy.setattr(i2v, "inspect_text_artifacts", lambda *_: SimpleNamespace(has_artifacts=False))
        pipeline_spy.setattr(i2v, "_inspect_video_text_artifacts", lambda *_: None)
    api.serve(pipeline_spy, openrouter)
    pipeline_spy.setattr(registry._entry("openrouter"), "fn", registry._legacy_adapter(lambda: openrouter.image_to_video))
    c, _, url, _ = await setup(web_env)
    total = (await c.get(url)).json()["cost"]["estimated_total_cny"]
    pipeline_spy.setattr(cfg, "project_budget_cny", total)
    for _ in range(2):
        assert (await c.post(url + "/generate")).is_success
        failed = (await c.get(url)).json()
        assert failed["status"] == "failed" and not failed["cost"]["over_budget"]
        async with web_env["session_factory"]() as db:
            rows = (await db.execute(select(UsageCharge).filter_by(kind="project"))).scalars().all()
        assert sum(float(row.amount_cny) for row in rows) == pytest.approx(failed["cost"]["spent_cny"])
    result = await c.post(url + "/generate", json={"estimated_total_cny": failed["cost"]["estimated_total_cny"]})
    assert result.is_success, result.text
    assert api.submitted == ["job-1"]
    assert (await c.get(url)).json()["status"] == "reviewing"
    assert (await c.post(url + "/clips/0/review", json={"action": "cancel"})).is_success
    async with web_env["session_factory"]() as db:
        rows = (await db.execute(select(UsageCharge).filter_by(kind="project"))).scalars().all()
    spent = (await c.get(url)).json()["cost"]["spent_cny"]
    assert sum(float(row.amount_cny) for row in rows) == pytest.approx(spent, abs=0.01)
