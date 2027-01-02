"""An order that loopling never answered, in every workflow that buys videos: a film, a confirmed take, a product
video and an effect. It is finished once, it is not bought again whatever was changed in between, and its price stays
on the books until loopling says what became of it. An order that loopling refused costs nothing.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from config.settings import get_settings
from layers.L3_visual.image_to_video import image_to_video
from layers.L3_visual.providers import loopling as adapter
from layers.L3_visual.providers import registry
from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError, ProviderTaskFailedError
from layers.L3_visual.providers.task_receipt import find_task
from pipeline.ecommerce_video import visual
from services.effects import jobs
from services.generation import fakes
from tests.http_fakes import mp4_bytes
from tests.test_ecom_video_tasks import _setup
from tests.test_effects import BASE, _body, _charges, _finish, client, env  # noqa: F401
from tests.test_failed_job_resubmit import film  # noqa: F401
from tests.test_frame_review import setup
from tests.test_product_subjects import pipeline_spy  # noqa: F401
from tests.test_take_budget import confirm, ready, receipt
from tests.test_web_api import quota_db, web_env  # noqa: F401

pytestmark = pytest.mark.asyncio
LINK = "https://media.example.com/clip.mp4"
OFFER = {"data": [
    {"id": name, "type": "video", "available": True, "constraints": {"frames": True},
     "availability": {"resolutions": {"480p": True, "720p": True}},
     "pricing": {"usd_payg_per_second": {"480p": 0.03, "720p": 0.05}}}
    for name in ("seedance-2.0-mini", "kling-4.5")]}
CHARGED = 0.11  # dollars for a finished clip, whatever the estimate was


class Loopling:
    """Two accounts, alice and bob, whose API keys are alice-1, alice-2 and bob-1.

    ``made`` is every clip that was ordered and will be charged, by API key and Idempotency-Key. ``lost``: the
    "request" or the "answer" of a submit does not arrive, or the process "stops" there. ``refuses``: the status
    every new order gets. ``state``: what has become of the clips.
    """

    def __init__(self) -> None:
        self.made: dict[tuple[str, str], tuple[str, bytes]] = {}
        self.submits, self.now = 0, 0.0
        self.lost, self.refuses, self.state = "", 0, "succeeded"

    def answer(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == LINK:
            return httpx.Response(200, content=mp4_bytes(), headers={"content-type": "video/mp4"})
        path, api_key = request.url.path, request.headers["authorization"].removeprefix("Bearer ")
        if path == "/v1/models":
            return httpx.Response(200, json=OFFER)
        if path == "/v1/files":
            return httpx.Response(201, json={"id": "file_1"})
        if request.method == "GET":
            owner = next((key for (key, _), (name, _) in self.made.items() if path.endswith("/" + name)), "nobody")
            if owner.split("-")[0] != api_key.split("-")[0]:
                return self.error(404)
            return httpx.Response(200, json={
                "status": self.state, "video": {"url": LINK, "duration_seconds": 5},
                "usd_payg_charged": {"succeeded": CHARGED, "failed": 0}.get(self.state),
                "created_at": "2027-01-01T08:00:00Z", "deadline_at": "2027-01-01T08:10:00Z"})
        self.submits += 1
        if self.lost == "request":
            raise httpx.ReadError("")
        slot = api_key, request.headers["idempotency-key"]
        if slot not in self.made:
            if self.refuses:
                return self.error(self.refuses)
            self.made[slot] = f"vgen_{len(self.made) + 1}", request.content
        name, body = self.made[slot]
        if body != request.content:
            return self.error(409)
        if self.lost == "stops":
            raise asyncio.CancelledError
        if self.lost:
            raise httpx.ReadTimeout("")
        return httpx.Response(202, json={"id": name, "status": "queued"})

    @staticmethod
    def error(status: int) -> httpx.Response:
        return httpx.Response(status, json={"error": {"type": "some_error", "message": f"Refused with {status}."}})


@pytest.fixture
def loopling(monkeypatch):
    api, real = Loopling(), httpx.AsyncClient

    async def sleep(seconds):
        api.now += seconds

    for key, value in dict(loopling_api_key="alice-1", usd_cny_rate=7.0, video_provider_fallback="").items():
        monkeypatch.setattr(get_settings(), key, value)
    monkeypatch.setattr(adapter, "asyncio", SimpleNamespace(
        sleep=sleep, get_running_loop=lambda: SimpleNamespace(time=lambda: api.now)))
    monkeypatch.setattr(adapter, "httpx", SimpleNamespace(**{
        **vars(httpx), "AsyncClient": lambda **kw: real(**kw, transport=httpx.MockTransport(api.answer))}))
    monkeypatch.setattr(visual, "image_to_video", image_to_video)  # some suites leave the fake pipeline's there
    return api


def _use_the_adapter(monkeypatch) -> None:
    """The fake pipeline stands in for every model. Put this one back."""
    entry = registry._entry("loopling")
    monkeypatch.setattr(entry, "fn", next(fn for at, name, fn in fakes._ORIGINALS if at is entry and name == "fn"))


CHANGES = {
    "nothing": {},
    "settings": {"loopling_video_model": "kling-4.5", "loopling_video_resolution": "480p",
                 "loopling_video_generate_audio": True, "loopling_usd_per_sec": 0.06},
    "another key": {"loopling_api_key": "alice-2"},
    "another account": {"loopling_api_key": "bob-1"},
    "no key": {"loopling_api_key": ""},
}
STOPS = {"another key": "another LOOPLING_API_KEY", "another account": "another LOOPLING_API_KEY",
         "no key": "LOOPLING_API_KEY is required"}
changes = pytest.mark.parametrize("change", CHANGES)
losses = pytest.mark.parametrize("lost", ["request", "answer"])


def settle_by_hand(folder, generation_id: str) -> None:
    """What docs/adding-a-visual-backend.md asks of a person who has looked for the clip of an unconfirmed order."""
    file, = (path for path in Path(folder).rglob("*.loopling.json") if '"order"' in path.read_text())
    row = json.loads(file.read_text())
    if generation_id:
        row["generation_id"] = generation_id
    else:
        del row["order"]
    file.write_text(json.dumps(row))


# ── a film ──


@pytest_asyncio.fixture
async def scene(film, loopling):  # noqa: F811
    """The first shot is done. ``scene.shoot()`` starts the second from what is stored, like a run after a restart."""
    with pytest.MonkeyPatch.context() as patch:  # undone before the fake pipeline is taken away
        patch.setattr(get_settings(), "visual_video_provider", "loopling")
        _use_the_adapter(patch)
        yield await _second_scene(film.orch, loopling)


async def _second_scene(orch, loopling):
    await orch.start_script("chat", "vertical", "手冲咖啡")
    await orch.confirm_plan("chat")
    assert loopling.submits == len(loopling.made) == 1

    async def stored():
        return (await orch.state_store.get("chat")).payload["pending_visual_clip_review"]

    async def shoot():
        await orch.generate_next_clip("chat", await stored(), start_index=1)

    async def rewrite(words: str) -> str:
        review = await stored()
        shot = review["enriched_clips"][1]
        before, shot["kling_prompt"] = shot["kling_prompt"], words
        await orch.state_store.save("chat", pending_visual_clip_review=review)
        return before

    before = (await stored())["spent_cny"]

    def costs(video: float, *, frames: int = 1):
        """What the film has cost with ``video`` for the second shot. The voice adds a cent."""
        return pytest.approx(before + video + frames * get_settings().image_cost_cny, abs=0.02)

    seconds = (await stored())["enriched_clips"][1]["duration_sec"]
    return SimpleNamespace(stored=stored, shoot=shoot, rewrite=rewrite, costs=costs,
                           held=registry.estimate_cost("loopling", seconds))


@losses
@changes
async def test_a_film_finishes_the_order_it_has(scene, loopling, monkeypatch, change, lost):
    loopling.lost = lost
    with pytest.raises(ProviderPendingError, match="did not confirm"):
        await scene.shoot()
    loopling.lost, submits, made = "", loopling.submits, len(loopling.made)
    review = await scene.stored()
    books = review["spent_cny"]
    assert len(review["enriched_clips"][1]["open_videos"]) == 1 and books == scene.costs(scene.held)

    with monkeypatch.context() as patch:
        for key, value in CHANGES[change].items():
            patch.setattr(get_settings(), key, value)
        if change in STOPS:
            for _ in range(2):
                with pytest.raises(ProviderPendingError, match=STOPS[change]):
                    await scene.shoot()
            assert (loopling.submits, len(loopling.made)) == (submits, made)
            assert (await scene.stored())["spent_cny"] == books
        else:
            await scene.shoot()
    if change in STOPS:  # the key is back
        await scene.shoot()

    review = await scene.stored()
    assert len(loopling.made) == 2 and not review["enriched_clips"][1]["open_videos"]
    assert review["spent_cny"] == scene.costs(CHARGED * 7)


@losses
async def test_a_film_finishes_its_order_in_three_runs(scene, loopling, lost):
    """The second run gets the id, and the clip still renders. The film knows the job by its first name."""
    loopling.lost = lost
    with pytest.raises(ProviderPendingError, match="did not confirm"):
        await scene.shoot()
    loopling.lost, loopling.state = "", "running"
    with pytest.raises(ProviderPendingError, match="deadline"):
        await scene.shoot()
    review = await scene.stored()
    assert len(review["enriched_clips"][1]["open_videos"]) == 1 and review["spent_cny"] == scene.costs(scene.held)
    loopling.state = "succeeded"
    await scene.shoot()
    review = await scene.stored()
    assert len(loopling.made) == 2 and not review["enriched_clips"][1]["open_videos"]
    assert review["spent_cny"] == scene.costs(CHARGED * 7)


@losses
async def test_a_person_can_settle_the_order_of_a_film(scene, loopling, monkeypatch, lost):
    """The API key it was ordered with is gone for good."""
    loopling.lost = lost
    with pytest.raises(ProviderPendingError, match="did not confirm"):
        await scene.shoot()
    loopling.lost = ""
    monkeypatch.setattr(get_settings(), "loopling_api_key", "alice-2")
    settle_by_hand((await scene.stored())["output_dir"], "vgen_2" if lost == "answer" else "")
    if lost == "request":  # the order is placed anew, and its answer gets lost as well
        loopling.lost = "answer"
        with pytest.raises(ProviderPendingError, match="did not confirm"):
            await scene.shoot()
        loopling.lost = ""
    await scene.shoot()
    review = await scene.stored()
    assert len(loopling.made) == 2 and not review["enriched_clips"][1]["open_videos"]
    assert review["spent_cny"] == scene.costs(CHARGED * 7)


@losses
async def test_a_rewritten_shot_waits_for_the_order_of_the_old_words(scene, loopling, monkeypatch, lost):
    monkeypatch.setattr(get_settings(), "video_provider_fallback", "kling")  # which would take any order here
    loopling.lost = lost
    with pytest.raises(ProviderPendingError, match="did not confirm"):
        await scene.shoot()
    loopling.lost, submits, made = "", loopling.submits, len(loopling.made)

    old = await scene.rewrite("fast pan over the cup")
    with pytest.raises(ProviderSpecError, match="has not confirmed order-"):
        await scene.shoot()
    assert (loopling.submits, len(loopling.made)) == (submits, made)
    review = await scene.stored()
    assert len(review["enriched_clips"][1]["open_videos"]) == 1  # booked once, with the picture of each try
    assert review["spent_cny"] == scene.costs(scene.held, frames=2)

    await scene.rewrite(old)
    await scene.shoot()
    review = await scene.stored()
    assert len(loopling.made) == 2 and not review["enriched_clips"][1]["open_videos"]
    assert review["spent_cny"] == scene.costs(CHARGED * 7, frames=2)


async def test_a_clip_under_another_account_is_not_bought_again(scene, loopling, monkeypatch):
    """The order is confirmed and the clip still renders when the API key is replaced."""
    loopling.state = "running"
    with pytest.raises(ProviderPendingError, match="vgen_2.*deadline"):
        await scene.shoot()
    loopling.state, books = "succeeded", (await scene.stored())["spent_cny"]
    with monkeypatch.context() as patch:
        patch.setattr(get_settings(), "loopling_api_key", "bob-1")
        with pytest.raises(ProviderPendingError, match="vgen_2.*of the account that ordered it"):
            await scene.shoot()
        assert (await scene.stored())["spent_cny"] == books == scene.costs(scene.held)
        patch.setattr(get_settings(), "loopling_api_key", "alice-2")  # the same account
        await scene.shoot()
    assert len(loopling.made) == 2 and (await scene.stored())["spent_cny"] == scene.costs(CHARGED * 7)


async def test_a_refused_order_leaves_the_books_of_a_film_alone(scene, loopling):
    loopling.refuses = 402
    with pytest.raises(RuntimeError, match="nothing was charged"):
        await scene.shoot()
    review = await scene.stored()
    assert review["spent_cny"] == scene.costs(0) and not review["enriched_clips"][1].get("open_videos")
    loopling.refuses = 0
    await scene.shoot()
    assert len(loopling.made) == 2
    assert (await scene.stored())["spent_cny"] == scene.costs(CHARGED * 7, frames=2)


async def test_an_open_order_that_failed_for_free_comes_off_the_books(scene, loopling):
    loopling.lost = "answer"
    with pytest.raises(ProviderPendingError, match="did not confirm"):
        await scene.shoot()
    loopling.lost, loopling.state = "", "failed"
    with pytest.raises(ProviderTaskFailedError, match="vgen_2"):
        await scene.shoot()
    review = await scene.stored()
    assert review["spent_cny"] == scene.costs(0) and not review["enriched_clips"][1]["open_videos"]


@losses
async def test_the_first_shot_on_the_web_is_ordered_once(web_env, pipeline_spy, loopling, lost):  # noqa: F811
    """It fails before the film has a review to keep its books in."""
    pipeline_spy.setattr(get_settings(), "visual_video_provider", "loopling")
    c, _, url, _ = await setup(web_env)
    _use_the_adapter(pipeline_spy)
    loopling.lost = lost
    assert (await c.post(url + "/generate")).is_success
    stopped = (await c.get(url)).json()
    held = registry.estimate_cost("loopling", stopped["shots"][0]["duration_sec"])
    assert stopped["status"] == "failed" and "did not confirm" in stopped["error"]
    assert stopped["cost"]["spent_cny"] == pytest.approx(held, abs=0.01)
    loopling.lost = ""
    assert (await c.post(url + "/generate")).is_success
    shot = (await c.get(url)).json()
    assert shot["status"] == "reviewing" and len(loopling.made) == 1
    assert shot["cost"]["spent_cny"] == pytest.approx(CHARGED * 7 + get_settings().image_cost_cny, abs=0.02)


# ── a take the customer confirmed ──


@pytest.mark.parametrize("lost,refuses", [("answer", 0), ("request", 0), ("", 402)])
async def test_a_confirmed_take_holds_its_price_only_while_it_may_be_charged(
        web_env, pipeline_spy, loopling, lost, refuses):  # noqa: F811
    pipeline_spy.setattr(get_settings(), "visual_video_provider", "loopling")
    c, url, clip = await ready(web_env, picked=True)
    spent = (await c.get(url)).json()["cost"]["spent_cny"]
    _use_the_adapter(pipeline_spy)
    loopling.lost, loopling.refuses = lost, refuses
    quote, body = await confirm(c, clip)

    batch = await receipt(c, url, await c.post(clip + "/review", json=body))

    step = batch["receipts"][0]
    held = quote["rates"]["video"] if lost else 0
    assert (step["state"], step["amount_cny"]) == ("unknown" if lost else "failed", held)
    assert bool(step.get("task_id")) is bool(lost)  # an administrator can only settle a take that has one
    assert batch["settled_cny"] == held and (batch["billing_status"] == "unverified") is bool(lost)
    assert (await c.get(url)).json()["cost"]["spent_cny"] == pytest.approx(spent + held, abs=0.01)


# ── a product video ──


@pytest.mark.parametrize("lost", ["request", "answer", "stops"])
@changes
async def test_a_product_video_finishes_the_order_it_has(tmp_path, monkeypatch, loopling, change, lost):
    producer, shot, _ = _setup(tmp_path, monkeypatch, "loopling")
    loopling.lost = lost
    with pytest.raises(asyncio.CancelledError if lost == "stops" else ProviderPendingError):
        await producer.make_clip(shot, 4)
    loopling.lost, submits, made = "", loopling.submits, len(loopling.made)

    with monkeypatch.context() as patch:
        for key, value in CHANGES[change].items():
            patch.setattr(get_settings(), key, value)
        producer, shot, ledger = _setup(tmp_path, monkeypatch, "loopling")
        if change in STOPS:
            with pytest.raises(ProviderPendingError, match=STOPS[change]):
                await producer.make_clip(shot, 4)
            assert (loopling.submits, len(loopling.made)) == (submits, made)
            assert shot.video_tasks[0]["state"] in ("pending", "submitting") and not ledger.items
        else:
            await producer.make_clip(shot, 4)
    if change in STOPS:
        producer, shot, ledger = _setup(tmp_path, monkeypatch, "loopling")
        await producer.make_clip(shot, 4)

    assert (tmp_path / "clips/shot00.mp4").read_bytes() == mp4_bytes()
    assert len(loopling.made) == len(ledger.items) == 1 and ledger.total == pytest.approx(CHARGED * 7)


@losses
async def test_a_product_video_finishes_its_order_in_three_runs(tmp_path, monkeypatch, loopling, lost):
    for loopling.lost, loopling.state, words in ((lost, "running", "did not confirm"), ("", "running", "deadline")):
        producer, shot, ledger = _setup(tmp_path, monkeypatch, "loopling")
        with pytest.raises(ProviderPendingError, match=words):
            await producer.make_clip(shot, 4)
    loopling.state = "succeeded"
    producer, shot, ledger = _setup(tmp_path, monkeypatch, "loopling")
    await producer.make_clip(shot, 4)
    assert len(loopling.made) == len(ledger.items) == 1 and ledger.total == pytest.approx(CHARGED * 7)


@losses
async def test_a_person_can_settle_the_order_of_a_product_video(tmp_path, monkeypatch, loopling, lost):
    producer, shot, _ = _setup(tmp_path, monkeypatch, "loopling")
    loopling.lost = lost
    with pytest.raises(ProviderPendingError, match="did not confirm"):
        await producer.make_clip(shot, 4)
    loopling.lost = ""
    monkeypatch.setattr(get_settings(), "loopling_api_key", "alice-2")
    settle_by_hand(tmp_path, "vgen_1" if lost == "answer" else "")
    producer, shot, ledger = _setup(tmp_path, monkeypatch, "loopling")
    await producer.make_clip(shot, 4)
    assert len(loopling.made) == len(ledger.items) == 1 and ledger.total == pytest.approx(CHARGED * 7)


@pytest.mark.parametrize("status", [402, 422, 429, 503])
async def test_a_refused_order_costs_a_product_video_nothing(tmp_path, monkeypatch, loopling, status):
    monkeypatch.setattr(visual.F, "ken_burns", lambda image, out, *_: Path(out).write_bytes(b"pan"))
    producer, shot, ledger = _setup(tmp_path, monkeypatch, "loopling")
    loopling.refuses = status
    await producer.make_clip(shot, 4)
    row, = shot.video_tasks
    assert (row["state"], row["amount"], ledger.total) == ("failed", 0, 0)
    assert not loopling.made and not find_task(tmp_path / "clips/shot00_try1.mp4")


async def test_an_unknown_error_still_holds_the_estimate(tmp_path, monkeypatch):
    """Only an order that certainly does not exist is free."""
    monkeypatch.setattr(visual.F, "ken_burns", lambda image, out, *_: Path(out).write_bytes(b"pan"))
    producer, shot, ledger = _setup(tmp_path, monkeypatch, "loopling")

    async def broken(**_):
        raise OSError("what was that?")

    monkeypatch.setattr(registry._entry("loopling"), "fn", broken)
    await producer.make_clip(shot, 4)
    assert ledger.total == registry.estimate_cost("loopling", 4)


# ── an effect ──


@losses
@changes
async def test_an_effect_finishes_the_order_it_has(client, loopling, monkeypatch, change, lost):  # noqa: F811
    loopling.lost = lost
    job = await _finish((await client.post(f"{BASE}/jobs", json=_body(provider="loopling"))).json()["id"])
    assert (job["status"], job["retry_cny"]) == ("pending", 0) and "did not confirm" in job["error"]
    assert await _charges(job["id"]) == [("settled", job["price_cny"])]
    loopling.lost, submits, made = "", loopling.submits, len(loopling.made)

    async def retry():
        assert (await client.post(f"{BASE}/jobs/{job['id']}/retry", json={"agreed_cny": 0})).status_code == 200
        return await _finish(job["id"])

    with monkeypatch.context() as patch:
        for key, value in CHANGES[change].items():
            patch.setattr(get_settings(), key, value)
        now = await retry()
        if change in STOPS:
            assert now["status"] == "pending" and STOPS[change] in now["error"]
            assert (loopling.submits, len(loopling.made)) == (submits, made)
            assert await _charges(job["id"]) == [("settled", job["price_cny"])]
    if change in STOPS:
        now = await retry()
    assert now["status"] == "done" and len(loopling.made) == 1
    assert await _charges(job["id"]) == [("settled", pytest.approx(CHARGED * 7))]


async def test_a_refused_order_costs_an_effect_nothing(client, loopling):  # noqa: F811
    loopling.refuses = 503
    job = await _finish((await client.post(f"{BASE}/jobs", json=_body(provider="loopling"))).json()["id"])
    assert job["status"] == "failed" and not list(jobs._folder(job["id"]).glob("*.loopling.json"))
    assert await _charges(job["id"]) == [("settled", 0.0)]
