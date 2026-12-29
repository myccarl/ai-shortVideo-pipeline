"""A job the provider took and then failed is over, but it may still be on the bill.

So it keeps its id and its price, a rerun submits a new job beside the old receipt, and nothing
more is bought without asking unless the fault was a passing one and the budget has room for it.
"""
from __future__ import annotations

import importlib
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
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


class FakeApi:
    """Answers the routes of all three backends. The jobs numbered in ``failing`` end as failed."""

    def __init__(self):
        self.submitted: list[str] = []
        self.failing, self.reason, self.outages = {1}, REFUSED, 0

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
        elif self.outages:
            self.outages -= 1
            raise httpx.ReadTimeout("no answer", request=request)
        else:
            job = re.search(r"job-\d+", path)[0]
            data = {"id": job, "status": "completed", "url": VIDEO_URL}
            if int(job[4:]) in self.failing:
                data = {"id": job, "status": "failed", "error": {"message": self.reason}}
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
    job.api.failing, job.api.outages = set(), 1
    with pytest.raises(ProviderPendingError):
        await job()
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


@pytest.mark.parametrize("reason,left", [(TIMED_OUT, 0.49), (TIMED_OUT, 0.0), (REFUSED, 99.0), ("failed", 99.0)])
async def test_otherwise_the_failed_job_is_the_last_one(job, backup, reason, left):
    job.settings.video_provider_fallback = "backup"
    job.api.reason = reason
    with pytest.raises(ProviderTaskFailedError) as failed:
        await job(fallback_budget_cny=left)
    assert job.api.submitted == ["job-1"] and not backup.await_count
    assert [a.provider for a in failed.value.video_attempts] == [job.provider]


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


async def test_a_failed_refresh_is_settled_at_its_quote(web_env):  # noqa: F811
    c = web_env["client"]
    with pytest.MonkeyPatch.context() as patch:
        url, product = await completed(web_env, patch)
        library.update_product(product, {}, [("cup.png", _png((20, 200, 80)))])
        plan = (await c.get(url + "/refresh-plan")).json()
        before = (await c.get(url)).json()
        entry = registry._entry(before["video"]["name"])
        fn = AsyncMock(side_effect=ProviderTaskFailedError(f"job-1 failed: {REFUSED}", "job-1"))
        patch.setattr(entry, "fn", fn)
        quoted = plan["items"][0]
        assert quoted["kind"] == "reshoot"
        assert (await c.post(url + "/refresh", json={"plan_id": plan["plan_id"]})).status_code == 202
        film = (await c.get(url)).json()
        assert fn.await_count == 1 and film["status"] == "completed"
        assert [s["status"] for s in film["shots"]] == [s["status"] for s in before["shots"]]
        price = registry.estimate_cost(entry.caps.name, film["shots"][quoted["index"]]["duration_sec"])
        assert film["cost"]["spent_cny"] == pytest.approx(before["cost"]["spent_cny"] + price, abs=0.01)
        async with web_env["session_factory"]() as db:
            charge = (await db.execute(select(UsageCharge).filter_by(kind="refresh"))).scalar_one()
            assert float(charge.amount_cny) == pytest.approx(quoted["cost_cny"], abs=0.01)


# ── the automatic job ──


@pytest.fixture
def film(monkeypatch, tmp_path):
    """The automatic job on the production clip loop, registry and OpenRouter backend. Only the network is fake."""
    cfg, api = get_settings(), FakeApi()
    for key, value in dict(output_dir=tmp_path, visual_video_provider="openrouter", openrouter_api_key="test-key",
                           video_provider_fallback="", project_budget_cny=0.0).items():
        monkeypatch.setattr(cfg, key, value)
    entry = registry._entry("openrouter")
    backend = entry.fn

    async def picture(**kw):
        Path(kw["output_path"]).write_bytes(png_bytes())
        return ImageResult(url="", local_path=kw["output_path"])

    orch = GenerationOrchestrator(
        state_store=ConversationStateStore(session_factory=_NoopFactory(), db_timeout_sec=0.05),
        notifier=RecordingNotifier(), persistence=_NoopPersistence(session_factory=_NoopFactory()))
    install_fake_pipeline(force=True)
    with pytest.MonkeyPatch.context() as patch:
        api.serve(patch, importlib.import_module("layers.L3_visual.providers.openrouter"))
        patch.setattr(entry, "fn", backend)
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

        run.api, run.dir = api, tmp_path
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


@pytest.mark.parametrize("reason,shots_paid", [(TIMED_OUT, 1.5), (REFUSED, 9)])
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


async def shoot(folder: Path, **kw):
    return await i2v.generate_clip(
        image_prompt="a cup", kling_prompt="pan", output_path=str(folder / "clip.mp4"), duration_sec=5,
        style=get_template("hot_news_commentary"), clip_no=1, provider="openrouter", **kw)


async def test_a_failed_extra_candidate_is_counted_too(film, monkeypatch):
    monkeypatch.setattr(get_settings(), "video_candidates", 2)
    film.api.failing = {2}
    clip = await shoot(film.dir)
    assert film.api.submitted == ["job-1", "job-2"] and failed_receipts(film.dir) == ["job-2"]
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
