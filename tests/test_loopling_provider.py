from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from config.settings import Settings
from layers.L3_visual.providers import loopling, registry
from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError, ProviderTaskFailedError
from layers.L3_visual.providers.task_receipt import PaidTask, find_task
from tests.http_fakes import mp4_bytes, png_bytes

KEY = "test-loopling-key"
VIDEO_URL = "https://media.example.com/clip.mp4?sig=1"
CLIP = mp4_bytes(b"clip")


def _model(model_id, resolutions, *, available=True, frames=True, paused=(), kind="video"):
    return {
        "id": model_id,
        "type": kind,
        "available": available,
        "availability": {"resolutions": {name: name not in paused for name in resolutions}},
        "pricing": {"usd_payg_per_second": resolutions},
        "constraints": {"frames": frames},
    }


MODELS = [
    _model("seedance-2.0-mini", {"480p": 0.027, "720p": 0.0582}),
    _model("dear", {"720p": 0.1945}),
    _model("paused", {"720p": 0.05}, available=False),
    _model("half-paused", {"480p": 0.03, "720p": 0.05}, paused=("720p",)),
    _model("text-only", {"720p": 0.05}, frames=False),
    {"id": "an-image-model", "type": "image"},
]


def _generation(status, **extra):
    return {
        "id": "vgen_1",
        "object": "video.generation",
        "status": status,
        "model": "seedance-2.0-mini",
        "created_at": "2026-12-23T08:00:00Z",
        **extra,
    }


QUEUED = _generation("queued", deadline_at="2026-12-23T08:30:00Z", estimated_seconds=138)
DONE = _generation(
    "succeeded",
    video={"url": VIDEO_URL, "duration_seconds": 5, "resolution": "720p", "aspect_ratio": "9:16"},
    usd_payg_charged=0.3,
)


def _ended(status, *, result_expired=None, charged=0, **error):
    extra = {"result_expired": True} if result_expired else {"error": error} if error else {}
    return httpx.Response(200, json=_generation(status, usd_payg_charged=charged, **extra))


def _error(status, code="some_code", message="Some reason."):
    return httpx.Response(status, json={"error": {"type": "some_error", "code": code, "message": message}})


class FakeLoopling:
    """Plays the queued submit, poll and download answers in order; the last one of each repeats."""

    def __init__(self):
        self.submit = [httpx.Response(202, json=QUEUED)]
        self.poll = [httpx.Response(200, json=DONE)]
        self.download = [httpx.Response(200, content=CLIP, headers={"content-type": "video/mp4"})]
        self.requests: list[httpx.Request] = []
        self.slept: list[float] = []
        self.now = 0.0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = (request.method, request.url.host, request.url.path)
        if route == ("GET", "loopling.ai", "/v1/models"):
            return httpx.Response(200, json={"object": "list", "data": MODELS})
        if route == ("POST", "loopling.ai", "/v1/files"):
            return httpx.Response(201, json={"id": "file_" + "a" * 32, "object": "file"})
        if route == ("POST", "loopling.ai", "/v1/video/generations"):
            answers = self.submit
        elif route == ("GET", "loopling.ai", "/v1/video/generations/vgen_1"):
            answers = self.poll
        elif str(request.url) == VIDEO_URL:
            answers = self.download
        else:
            raise AssertionError(f"unexpected request {route}")
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return httpx.Response(answer.status_code, content=answer.content, headers=answer.headers)

    def sent(self, method, path):
        return [r for r in self.requests if r.method == method and r.url.path == path]

    @property
    def submits(self):
        return self.sent("POST", "/v1/video/generations")

    @property
    def keys(self):
        return [r.headers["idempotency-key"] for r in self.submits]


@pytest.fixture
def api(monkeypatch, tmp_path):
    fake = FakeLoopling()
    fake.settings = Settings(_env_file=None, loopling_api_key=KEY, video_provider_fallback="", usd_cny_rate=7.0)
    real_client = httpx.AsyncClient

    async def _sleep(seconds):
        fake.slept.append(seconds)
        fake.now += seconds

    monkeypatch.setattr(loopling, "get_settings", lambda: fake.settings)
    monkeypatch.setattr(registry, "get_settings", lambda: fake.settings)
    monkeypatch.setattr(loopling, "asyncio", SimpleNamespace(
        sleep=_sleep, get_running_loop=lambda: SimpleNamespace(time=lambda: fake.now)))
    monkeypatch.setattr(
        loopling.httpx,
        "AsyncClient",
        lambda **kw: real_client(**{**kw, "transport": httpx.MockTransport(fake.handler)}),
    )
    frame = tmp_path / "frame.png"
    frame.write_bytes(png_bytes(b"frame"))
    fake.frame, fake.out = frame, tmp_path / "clip.mp4"
    fake.receipt = lambda: json.loads((tmp_path / "clip.mp4.loopling.json").read_text())
    fake.order = tmp_path / "clip.mp4.loopling.json.order"

    async def make(**changes):
        args = dict(image_path=str(frame), prompt="slow pan", output_path=str(fake.out), duration_sec=5)
        return await registry.generate_video(**{**args, "provider": "loopling", **changes})

    fake.make = make
    return fake


def test_is_opt_in(monkeypatch):
    for name in ("VISUAL_VIDEO_PROVIDER", "LOOPLING_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert Settings(_env_file=None).visual_video_provider == "kling4_flash"
    assert Settings(_env_file=None).loopling_api_key == ""
    monkeypatch.setenv("LOOPLING_API_KEY", "from-env")
    assert Settings(_env_file=None).loopling_api_key == "from-env"
    caps = registry.get_capabilities("loopling")
    assert (caps.strict_spec, caps.verified, caps.price_verified) == (True, True, False)


@pytest.mark.anyio
async def test_uploads_the_frame_submits_polls_and_downloads(api):
    api.poll = [httpx.Response(200, json={**QUEUED, "status": "running"}), httpx.Response(200, json=DONE)]
    result = await api.make()

    assert api.out.read_bytes() == CLIP
    assert png_bytes(b"frame") in api.sent("POST", "/v1/files")[0].content
    assert json.loads(api.submits[0].content) == {
        "model": "seedance-2.0-mini",
        "prompt": "slow pan",
        "resolution": "720p",
        "aspect_ratio": "9:16",
        "duration": 5,
        "generate_audio": False,
        "metadata": {"client": "ai-shortVideo-pipeline"},
        "first_frame_url": "file_" + "a" * 32,
    }
    assert api.slept == [13.8]  # a tenth of the estimate, never under 5 s
    for request in api.requests:
        expected = f"Bearer {KEY}" if request.url.host == "loopling.ai" else None
        assert request.headers.get("authorization") == expected
    # The reported charge is recorded instead of the estimate.
    assert (result.task_id, result.cost_usd, result.cost_cny, result.cost_is_estimate) == ("vgen_1", 0.3, 2.1, False)
    assert result.estimated_cost_cny == pytest.approx(0.08 * 7 * 5)
    receipt = api.receipt()
    assert (receipt["status"], receipt["actual_cost_cny"]) == ("completed", 2.1)
    assert receipt["submitted_images"] == [hashlib.sha256(png_bytes(b"frame")).hexdigest()]
    assert receipt["video_sha256"] == hashlib.sha256(CLIP).hexdigest()
    assert receipt["idempotency_key"] == api.keys[0]
    assert KEY not in json.dumps(receipt)
    assert not api.order.exists()


@pytest.mark.anyio
async def test_cost_stays_an_estimate_when_no_charge_is_reported(api):
    api.poll = [httpx.Response(200, json={k: v for k, v in DONE.items() if k != "usd_payg_charged"})]
    result = await api.make()
    assert result.cost_is_estimate is True
    assert result.cost_cny == pytest.approx(0.08 * 7 * 5)
    assert api.receipt()["actual_cost_cny"] is None


@pytest.mark.anyio
async def test_unsupported_requests_stop_before_the_upload(api):
    for changes, needle in [
        ({"ref_image_paths": ["other.png"]}, "first frame only"),
        ({"duration_sec": 3}, "4..15s"),
    ]:
        with pytest.raises(ProviderSpecError, match=re.escape(needle)):
            await api.make(**changes)
    for model, resolution, error, needle in [
        ("nope", "720p", ProviderSpecError, "can be: seedance-2.0-mini, dear, paused, half-paused"),
        ("text-only", "720p", ProviderSpecError, "no image-to-video model"),
        ("seedance-2.0-mini", "1080p", ProviderSpecError, "renders 480p, 720p, not 1080p"),
        ("dear", "720p", ProviderSpecError, "LOOPLING_USD_PER_SEC=0.08"),
        ("paused", "720p", RuntimeError, "not available at 720p right now"),
        ("half-paused", "720p", RuntimeError, "not available at 720p right now"),
    ]:
        api.settings.loopling_video_model, api.settings.loopling_video_resolution = model, resolution
        with pytest.raises(error, match=re.escape(needle)):
            await api.make()
    assert {r.method for r in api.requests} == {"GET"}


@pytest.mark.anyio
@pytest.mark.parametrize(
    "unclear",
    [
        httpx.ReadTimeout("lost"),
        httpx.Response(502, text="<html>Bad gateway</html>"),
        _error(500),
        _error(409, "idempotency_conflict"),
    ],
    ids=["lost", "gateway", "500", "409"],
)
async def test_unclear_submit_is_repeated_with_the_same_key(api, unclear):
    api.submit = [unclear, httpx.Response(202, json=QUEUED)]
    await api.make()
    assert len(api.keys) == 2
    assert len(set(api.keys)) == 1
    assert api.submits[0].content == api.submits[1].content


@pytest.mark.anyio
async def test_unconfirmed_submit_is_finished_by_a_rerun(api):
    api.submit = [httpx.ConnectError("offline")]
    with pytest.raises(ProviderPendingError, match="did not confirm") as caught:
        await api.make()
    assert caught.value.task_id == "" and json.loads(api.order.read_text())["idempotency_key"] == api.keys[0]
    assert not api.out.exists()
    assert (len(api.keys), sum(api.slept)) == (6, 62)

    # A refused repeat does not settle what became of the first submit. It is the first request to the letter, though
    # a film that was cut off has drawn its picture again by then.
    api.frame.write_bytes(png_bytes(b"drawn again"))
    api.submit = [_error(402, "insufficient_ink")]
    with pytest.raises(ProviderPendingError, match="insufficient_ink"):
        await api.make()

    api.submit = [httpx.Response(202, json=QUEUED)]
    assert (await api.make()).task_id == "vgen_1"
    assert len(set(api.keys)) == 1
    assert len({r.content for r in api.submits}) == 1
    assert len(api.sent("POST", "/v1/files")) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("left", ["{", "[]", "{}", '{"request_fingerprint": "%s"}', "locked"])
async def test_an_order_that_cannot_be_read_is_not_sent_again(api, monkeypatch, left):
    api.submit = [httpx.ConnectError("offline")]
    with pytest.raises(ProviderPendingError, match="did not confirm"):
        await api.make()
    before = len(api.requests)
    if left == "locked":
        read = Path.read_bytes

        def denied(path):
            if path == api.order:
                raise PermissionError("locked")
            return read(path)

        monkeypatch.setattr(Path, "read_bytes", denied)
    else:
        api.order.write_text(left.replace("%s", json.loads(api.order.read_text())["request_fingerprint"]))
    with pytest.raises(ProviderPendingError, match="cannot read .*order"):
        await api.make()
    assert len(api.requests) == before


@pytest.mark.anyio
async def test_a_refused_repeat_leaves_the_first_submit_open(api):
    api.submit = [httpx.ReadTimeout("lost"), _error(402, "insufficient_ink")]
    with pytest.raises(ProviderPendingError, match="insufficient_ink"):
        await api.make()

    api.submit = [httpx.Response(202, json=QUEUED)]
    await api.make(prompt="fast pan")  # another request is an order of its own
    assert api.keys[0] == api.keys[1] != api.keys[2]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "error"),
    [(400, ProviderSpecError), (401, RuntimeError), (402, RuntimeError), (422, RuntimeError), (429, RuntimeError),
     (502, RuntimeError), (503, RuntimeError)],
)
async def test_refusal_is_final_and_the_next_run_uses_a_new_key(api, status, error):
    api.submit = [_error(status, message="Top up first."), httpx.Response(202, json=QUEUED)]
    with pytest.raises(error, match="nothing was charged.*Top up first") as caught:
        await api.make()
    assert not isinstance(caught.value, ProviderPendingError)
    assert len(api.keys) == 1
    assert not find_task(api.out) and not api.order.exists()

    await api.make()
    assert len(set(api.keys)) == 2


@pytest.mark.anyio
@pytest.mark.parametrize(
    "download", [httpx.Response(503), httpx.ReadError("cut"), httpx.Response(200, content=b"not a video")]
)
async def test_failed_download_is_collected_later_without_a_second_submit(api, download):
    good = api.download
    api.download = [download]
    with pytest.raises(ProviderPendingError, match="vgen_1") as caught:
        await api.make()
    assert caught.value.task_id == api.receipt()["task_id"] == "vgen_1"
    assert caught.value.actual_cny == api.receipt()["actual_cost_cny"] == 2.1
    assert "sig=1" not in f"{caught.value} {api.receipt()}"

    api.download = good
    assert (await api.make()).task_id == "vgen_1"
    assert api.out.read_bytes() == CLIP
    assert len(api.submits) == 1
    assert len(api.sent("POST", "/v1/files")) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("answer", "needle", "transient", "charged"),
    [
        (_ended("failed", code="content_rejected", message="Try again."), "content_rejected Try again", False, 0),
        (_ended("failed", message="Render cut short.", retryable=True), "Render cut short", True, 0),
        (_ended("cancelled"), "cancelled", False, 0),
        (_ended("succeeded", result_expired=True, charged=0.3), "deleted", False, 2.1),
        (_error(404, "generation_not_found"), "unknown to this API key", False, None),
    ],
)
async def test_ended_generation_is_archived_and_not_resumed(api, answer, needle, transient, charged):
    api.poll = [answer, httpx.Response(200, json=DONE)]
    with pytest.raises(ProviderTaskFailedError, match=needle) as caught:
        await api.make()
    assert (caught.value.task_id, caught.value.transient, caught.value.actual_cny) == ("vgen_1", transient, charged)
    first_key = api.keys[0]

    await api.make()
    assert len(set(api.keys)) == 2
    old = json.loads(api.out.with_name("clip.mp4.loopling.json.vgen_1.failed").read_text())
    assert (old["status"], old["idempotency_key"]) == ("failed", first_key)
    assert needle in old["last_error"]


@pytest.mark.anyio
async def test_a_crash_right_after_the_answer_leaves_no_order_to_repeat(api, monkeypatch):
    accepted = PaidTask.accepted

    def crash(*args):
        accepted(*args)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(PaidTask, "accepted", crash)
        await api.make()
    assert api.order.exists()

    assert (await api.make()).task_id == "vgen_1"
    assert len(api.keys) == 1 and not api.order.exists()
    await api.make()  # the clip is there: this is a new order
    assert len(set(api.keys)) == 2


@pytest.mark.anyio
async def test_a_known_job_is_only_collected(api):
    good, api.download = api.download, [httpx.Response(503)]
    with pytest.raises(ProviderPendingError):
        await api.make()
    api.download = good
    api.frame.write_bytes(png_bytes(b"another frame"))
    before = len(api.requests)

    with pytest.raises(ProviderPendingError):
        await api.make(existing_task="vgen_2")
    assert len(api.requests) == before

    api.settings.loopling_video_model = "dear"
    result = await api.make(existing_task="vgen_1", prompt="other words")
    assert (result.task_id, result.model) == ("vgen_1", "seedance-2.0-mini")
    assert api.out.read_bytes() == CLIP
    assert {r.method for r in api.requests[before:]} == {"GET"}


@pytest.mark.anyio
async def test_waits_for_the_deadline_the_api_names_even_when_it_moves(api):
    late = {**QUEUED, "deadline_at": "2026-12-23T10:00:00Z", "estimated_seconds": None}
    outage = [httpx.ConnectError("offline"), httpx.Response(429), httpx.Response(503, text="busy")]
    api.poll = [httpx.Response(200, json=QUEUED), *outage, httpx.Response(200, json=late)]
    with pytest.raises(ProviderPendingError, match="deadline"):
        await api.make()
    assert api.now == pytest.approx(2 * 3600 + 60)

    api.poll = [httpx.Response(200, json=DONE)]
    await api.make()
    assert len(api.submits) == 1


@pytest.mark.anyio
async def test_refused_poll_keeps_the_generation(api):
    api.poll = [_error(401, "invalid_api_key")]
    with pytest.raises(ProviderPendingError, match="vgen_1.*invalid_api_key"):
        await api.make()
    api.poll = [httpx.Response(200, json=DONE)]
    await api.make()
    assert len(api.submits) == 1
