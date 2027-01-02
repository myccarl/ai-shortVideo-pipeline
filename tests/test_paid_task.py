"""A provider has a job from the moment it answers with an id. A slow one is collected later, never bought again."""
from __future__ import annotations

import asyncio
import importlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from config.settings import Settings, get_settings
from layers.L2_creative.style_engine import get_template
from layers.L3_visual import image_to_video as i2v
from layers.L3_visual.providers import atlascloud, kling3, registry, task_receipt
from layers.L3_visual.providers.base import ImageResult, ProviderPendingError, ProviderTaskFailedError
from layers.L3_visual.providers.task_receipt import file_sha256, find_task
from services.generation import fakes
from tests.http_fakes import mp4_bytes, png_bytes
from tests.test_confirm_charges import owed  # noqa: F401
from tests.test_failed_job_resubmit import backup  # noqa: F401
from tests.test_product_subjects import pipeline_spy  # noqa: F401
from tests.test_take_budget import confirm, receipt
from tests.test_web_api import web_env  # noqa: F401
from tests.test_workspaces import env  # noqa: F401

pytestmark = pytest.mark.asyncio
LINK = "https://cdn.example.com/clip.mp4"
MODULES = {"kling": "kling_v3", "kling3": "kling3", "kling4_flash": "kling3",
           "atlascloud": "atlascloud", "muapi": "muapi", "uberllm": "uberllm", "loopling": "loopling"}
OFFER = {"data": [{"id": "seedance-2.0-mini", "type": "video", "available": True, "constraints": {"frames": True},
                   "availability": {"resolutions": {"720p": True}}, "pricing": {"usd_payg_per_second": {"720p": 0.05}}}]}
SLOW = 1200  # seconds; the adapters wait 600 or 900


class Shop:
    """One provider's API on its own clock: a job runs for ``takes`` seconds, then it is made or refused."""

    def __init__(self, provider: str, folder, monkeypatch) -> None:
        self.provider, self.frame, self.out = provider, folder / "frame.png", folder / "clip.mp4"
        self.now, self.takes, self.bought = 0, 30, []
        self.refusal, self.lost, self.closed, self.stopped = "", "", False, False
        self.frame.write_bytes(png_bytes())
        key = "test-key-of-32-characters-or-more"
        self.settings = Settings(
            _env_file=None, video_provider_fallback="", kling_access_key=key, kling_secret_key=key,
            kling_api_key=key, atlascloud_api_key=key, muapi_api_key=key, uberllm_api_key=key, loopling_api_key=key)
        module, client = importlib.import_module(f"layers.L3_visual.providers.{MODULES[provider]}"), httpx.AsyncClient

        async def sleep(seconds):
            if self.stopped:
                raise asyncio.CancelledError
            self.now += seconds

        for target in (module, registry):
            monkeypatch.setattr(target, "get_settings", lambda: self.settings)
        monkeypatch.setattr(module, "asyncio", SimpleNamespace(**{
            **vars(asyncio), "sleep": sleep, "get_running_loop": lambda: SimpleNamespace(time=lambda: self.now)}))
        monkeypatch.setattr(module, "httpx", SimpleNamespace(**{
            **vars(httpx), "AsyncClient": lambda **kw: client(**kw, transport=httpx.MockTransport(self.answer))}))

    def answer(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == LINK:
            if self.lost == "ReadTimeout":
                raise httpx.ReadTimeout("")
            return httpx.Response(502) if self.lost else httpx.Response(
                200, content=mp4_bytes(), headers={"content-type": "video/mp4"})
        if job := re.search(r"job-(\d+)", str(request.url)):
            return httpx.Response(200, json=self.job(int(job[1])))
        if request.method == "GET":  # what the model accepts
            return httpx.Response(200, json=OFFER if self.provider == "loopling" else {})
        if request.url.path.endswith(("/files", "/upload_file")):
            return httpx.Response(200, json={"id": "frame", "url": "https://cdn.example.com/frame.png"})
        if self.closed:
            return httpx.Response(503, json={
                "code": 5000, "message": "closed", "error": {"type": "down", "message": "closed"}})
        self.bought.append(self.now)
        name = f"job-{len(self.bought)}"
        return httpx.Response(200, json={"code": 0, "id": name, "data": {"id": name, "task_id": name}})

    def job(self, number: int) -> dict:
        state = "running" if self.now < self.bought[number - 1] + self.takes else "succeeded"
        if state == "succeeded" and self.refusal:
            state = "failed"
        if self.provider == "kling":
            return {"code": 0, "data": {
                "task_status": "succeed" if state == "succeeded" else state, "task_status_msg": self.refusal,
                "task_result": {"videos": [{"url": LINK}]}}}
        if MODULES[self.provider] == "kling3":
            return {"code": 0, "data": [{
                "status": state, "message": self.refusal, "outputs": [{"type": "video", "url": LINK}]}]}
        if self.provider == "loopling":
            return {"status": state, "error": {"message": self.refusal}, "video": {"url": LINK},
                    "created_at": "2026-12-23T08:00:00Z", "deadline_at": "2026-12-23T08:10:00Z"}
        return {"status": state, "error": {"message": self.refusal}, "outputs": [LINK], "results": [{"url": LINK}]}

    async def order(self, **kw):
        return await registry.generate_video(**{
            "image_path": str(self.frame), "prompt": "pan", "output_path": str(self.out), "duration_sec": 5,
            "provider": self.provider, **kw})

    async def order_a_slow_one(self) -> None:
        self.takes = SLOW
        with pytest.raises(ProviderPendingError) as pending:
            await self.order()
        assert (pending.value.task_id, pending.value.job.provider) == ("job-1", self.provider)


@pytest.fixture(params=MODULES)
def shop(request, tmp_path, monkeypatch):
    return Shop(request.param, tmp_path, monkeypatch)


@pytest.mark.parametrize("damage", ["json", "permission", "missing-id", "missing-key", "provider", "orphan"])
async def test_uncertain_receipt_cannot_buy_again(shop, backup, monkeypatch, damage):
    shop.settings.video_provider_fallback = "backup"
    await shop.order_a_slow_one()
    path = Path(f"{shop.out}.{shop.provider}.json")
    row = find_task(shop.out)
    if damage == "json":
        path.write_text("{", encoding="utf-8")
    elif damage == "permission":
        read = Path.read_bytes

        def denied(p):
            if p == path:
                raise PermissionError("locked")
            return read(p)

        monkeypatch.setattr(Path, "read_bytes", denied)
    elif damage == "orphan":
        path.rename(f"{path}.tmp")
    else:
        if damage == "missing-id":
            del row["task_id"]
        elif damage == "missing-key":
            del row["request_fingerprint"]
        else:
            row["provider"] = "different"
        path.write_text(json.dumps(row), encoding="utf-8")

    with pytest.raises(ProviderPendingError):
        await shop.order()
    assert len(shop.bought) == 1 and not backup.await_count


async def test_a_video_slower_than_the_wait_is_collected_by_the_next_run(shop, backup):  # noqa: F811
    shop.settings.video_provider_fallback = "backup"
    await shop.order_a_slow_one()
    assert find_task(shop.out)["submitted_images"] == [file_sha256(shop.frame)]

    result = await shop.order()

    assert result.task_id == "job-1" and shop.out.read_bytes() == mp4_bytes()
    assert len(shop.bought) == 1 and not backup.await_count
    assert find_task(shop.out)["video_sha256"] == file_sha256(shop.out)

    shop.takes = 30
    assert (await shop.order()).task_id == "job-2"  # the clip is there, so this is a retake


async def test_a_run_that_stops_while_it_waits_leaves_the_job_to_the_next_one(shop):
    shop.takes, shop.stopped = SLOW, True
    with pytest.raises(asyncio.CancelledError):
        await shop.order()
    shop.takes, shop.stopped = 30, False
    assert (await shop.order()).task_id == "job-1"


async def test_a_film_cut_off_while_it_waits_draws_its_picture_again_and_finds_the_job(shop, monkeypatch):
    drawn = []

    async def draw(output_path, **_):
        drawn.append(png_bytes(b"%d" % len(drawn)))
        Path(output_path).write_bytes(drawn[-1])
        return ImageResult(url="", local_path=output_path)

    monkeypatch.setattr(i2v, "generate_image", draw)
    monkeypatch.setattr(i2v, "inspect_text_artifacts", lambda *_: SimpleNamespace(has_artifacts=False))
    monkeypatch.setattr(i2v, "_inspect_video_text_artifacts", lambda *_: None)

    async def shoot():
        return await i2v.generate_clip(
            image_prompt="a cup", kling_prompt="pan", output_path=str(shop.out), duration_sec=5,
            style=get_template("hot_news_commentary"), provider=shop.provider)

    shop.takes, shop.stopped = SLOW, True
    with pytest.raises(asyncio.CancelledError):
        await shoot()
    shop.takes, shop.stopped = 30, False
    assert (await shoot()).task_id == "job-1"
    assert len(set(drawn)) == 2 and len(shop.bought) == 1


async def test_a_job_whose_receipt_cannot_be_written_stops_with_its_id(shop, backup, monkeypatch):  # noqa: F811
    replace = task_receipt.os.replace

    def full(*paths):
        if shop.bought:
            raise OSError(28, "No space left on device")
        replace(*paths)

    shop.settings.video_provider_fallback = "backup"
    monkeypatch.setattr(task_receipt.os, "replace", full)
    with pytest.raises(ProviderPendingError, match="No space left") as pending:
        await shop.order()
    assert pending.value.task_id == "job-1" and len(shop.bought) == 1 and not backup.await_count


@pytest.mark.parametrize("lost", ["502", "ReadTimeout"])
async def test_a_video_that_was_not_downloaded_is_fetched_again(shop, lost):
    shop.lost = lost
    with pytest.raises(ProviderPendingError, match=lost):
        await shop.order()
    assert lost in find_task(shop.out)["last_error"]
    shop.lost = ""
    assert (await shop.order()).task_id == "job-1" and len(shop.bought) == 1


async def test_a_failed_job_keeps_its_id_and_the_next_run_buys_a_new_one(shop):
    shop.refusal = "blocked by the content check"
    with pytest.raises(ProviderTaskFailedError, match="content check") as failed:
        await shop.order()
    assert failed.value.task_id == "job-1"
    old, = shop.out.parent.glob("*.failed")
    assert json.loads(old.read_text())["task_id"] == "job-1"

    shop.refusal = ""
    assert (await shop.order()).task_id == "job-2"


@pytest.fixture(params=MODULES)
def model(request, env, pipeline_spy):  # noqa: F811
    pipeline_spy.setattr(get_settings(), "visual_video_provider", request.param)
    return request.param


@pytest.mark.parametrize("refusal", ["", "blocked by the content check"])
async def test_an_administrator_settles_a_retake_by_its_id(model, owed, pipeline_spy, tmp_path, refusal):  # noqa: F811
    entry, settings = registry._entry(model), registry.get_settings
    shop = Shop(model, tmp_path, pipeline_spy)
    shop.refusal, shop.takes = refusal, 30 if refusal else SLOW
    pipeline_spy.setattr(registry, "get_settings", settings)
    pipeline_spy.setattr(entry, "fn", next(fn for at, name, fn in fakes._ORIGINALS if at is entry and name == "fn"))

    _, body = await confirm(owed.member, owed.clip, request="another")
    batch = (await receipt(owed.member, owed.url, await owed.member.post(owed.clip + "/review", json=body)))["batch_id"]

    charge, _ = await owed.seen(batch)
    step, = charge["receipts"]
    assert (len(shop.bought), charge["status"], step["task_id"]) == (1, "unverified", "job-1")
    await owed.decide("refunded", batch=batch, step=step["id"])
    charge, _ = await owed.seen(batch)
    assert (charge["status"], charge["amount_cny"]) == ("released", 0)


@pytest.mark.parametrize("change", ["words", "picture"])
async def test_another_request_is_a_new_order(shop, change):
    await shop.order_a_slow_one()
    another = shop.frame.with_name("another.png")
    another.write_bytes(shop.frame.read_bytes())
    shop.takes = 30
    asked = {"prompt": "zoom"} if change == "words" else {"image_path": str(another)}
    assert (await shop.order(**asked)).task_id == "job-2"


async def test_another_model_is_a_new_order_at_muapi_too(tmp_path, monkeypatch):
    """Its model is part of the address, not of the request."""
    shop = Shop("muapi", tmp_path, monkeypatch)
    await shop.order_a_slow_one()
    shop.takes = 30
    assert (await shop.order(quality="pro")).task_id == "job-2"


async def test_an_order_by_its_id_never_submits(shop):
    await shop.order_a_slow_one()
    shop.frame.write_bytes(png_bytes(b"another"))
    assert (await shop.order(existing_task="job-1", prompt="zoom")).task_id == "job-1"

    shop.out.with_name(f"clip.mp4.{shop.provider}.json").unlink()
    with pytest.raises(ProviderPendingError):
        await shop.order(existing_task="job-1")
    assert len(shop.bought) == 1


@pytest.mark.parametrize("first_frame", [True, False])
async def test_the_receipt_names_every_picture_that_was_sent(tmp_path, monkeypatch, first_frame):
    shop, ref = Shop("kling4_flash", tmp_path, monkeypatch), tmp_path / "ref.png"
    ref.write_bytes(png_bytes(b"reference"))
    shop.takes = SLOW
    with pytest.raises(ProviderPendingError):
        if first_frame:
            await shop.order(ref_image_paths=[str(ref)])
        else:
            await kling3.kling40_flash_refs_to_video("pan", str(shop.out), ref_image_paths=[str(ref)])
    sent = [shop.frame, ref] if first_frame else [ref]
    assert find_task(shop.out)["submitted_images"] == [file_sha256(picture) for picture in sent]
    assert (await shop.order(existing_task="job-1")).task_id == "job-1"


async def test_an_order_nobody_took_goes_to_the_next_model(shop, backup):  # noqa: F811
    shop.settings.video_provider_fallback, shop.closed = "backup", True
    assert (await shop.order()).provider == "backup" and not find_task(shop.out)


@pytest.mark.parametrize(
    "provider,draw", [("kling3", kling3.kling_image30_generate), ("atlascloud", atlascloud.text_to_image)])
@pytest.mark.parametrize("refusal", ["", "blocked by the content check"])
async def test_a_picture_fails_as_before(tmp_path, monkeypatch, provider, draw, refusal):
    shop = Shop(provider, tmp_path, monkeypatch)
    shop.refusal, shop.takes = refusal, 30 if refusal else SLOW
    with pytest.raises((RuntimeError, TimeoutError)) as error:
        await draw("a cafe", str(tmp_path / "cafe.png"))
    assert not isinstance(error.value, (ProviderPendingError, ProviderTaskFailedError))
    assert [f.name for f in tmp_path.iterdir()] == ["frame.png"]
