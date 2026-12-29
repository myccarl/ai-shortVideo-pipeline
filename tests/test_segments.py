"""Shooting a few seconds of a shot again and keeping the rest exactly as it was."""
import base64
import subprocess

import pytest
from PIL import Image

from api import web_api
from config.settings import get_settings
from layers.L3_visual import clip_splice
from layers.L3_visual.providers import kling3, registry
from layers.L3_visual.providers.base import ProviderSpecError, ProviderTaskFailedError, VideoResult
from services.generation import fakes, graph, segments
from tests.test_drafts import draft_film, prepared
from tests.test_fliq_provider import _cfg, _img, call, fake, run  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401

needs_ffmpeg = pytest.mark.skipif(not fakes._ffmpeg_bin(), reason="needs ffmpeg")


def video(path, color, seconds, size="270x480", fps=24, tone=440):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s={size}:r={fps}:d={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency={tone}:duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)], check=True, capture_output=True)
    return str(path)


def color_at(path, frame, tmp_path):
    r, g, b = Image.open(clip_splice.frame_at(path, frame, str(tmp_path / f"f{frame}.png"))).convert("RGB").getpixel((50, 50))
    return "red" if r > 120 > b else "blue" if b > 120 > r else (r, g, b)


def sound(path):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", "0:a", "-c", "copy", "-f", "md5", "-"],
                          check=True, capture_output=True).stdout


# ── putting the part back ──


@needs_ffmpeg
@pytest.mark.parametrize("start,end", [(24, 96), (0, 72), (48, 120)])
def test_only_the_chosen_frames_change(tmp_path, start, end):
    base = video(tmp_path / "base.mp4", "red", 5)
    # another size, frame rate and a slightly different length, as models return them
    piece = video(tmp_path / "piece.mp4", "blue", 3.2, size="360x640", fps=30, tone=900)
    out = clip_splice.splice(base, piece, start, end, str(tmp_path / "out.mp4"))
    assert clip_splice.frame_rate(out) == clip_splice.frame_rate(base) == (24, 120)
    checks = {start: "blue", end - 1: "blue", 0: "blue" if start == 0 else "red", 119: "blue" if end == 120 else "red"}
    if start:
        checks[start - 1] = "red"
    if end < 120:
        checks[end] = "red"
    assert {f: color_at(out, f, tmp_path) for f in checks} == checks
    assert sound(out) == sound(base)


@needs_ffmpeg
def test_failed_edit_leaves_nothing_behind(tmp_path):
    base = video(tmp_path / "base.mp4", "red", 2)
    with pytest.raises(ValueError):
        clip_splice.splice(base, base, 0, 48, str(tmp_path / "out.mp4"))
    assert [p.name for p in tmp_path.iterdir()] == ["base.mp4"]


# ── requests sent to the video services ──


def test_closing_picture_reaches_the_models_that_take_one(tmp_path, fake):  # noqa: F811
    first = _img(tmp_path)
    last = str(tmp_path / "last.png")
    Image.new("RGB", (720, 1280), "red").save(last)
    contents = kling3.build_kling30_payload(
        image_path=first, end_image_path=last, prompt="p", duration_sec=3, resolution="720p", native_audio=False)["contents"]
    assert [c["type"] for c in contents] == ["prompt", "first_frame", "last_frame"]
    with open(last, "rb") as f:
        assert contents[2]["url"] == base64.b64encode(f.read()).decode()

    f = fake()
    call(tmp_path, first, end_image_path=last)
    images = [c for c in f.submits[0]["content"] if c["type"] == "image_url"]
    assert [i["role"] for i in images] == ["first_frame", "last_frame"] and f.submits[0]["ratio"] == "adaptive"
    call(tmp_path, first)  # another request, not the same task again
    assert len(f.submits) == 2 and len(f.submits[1]["content"]) == 2


def test_final_quality_is_really_1080p(tmp_path, fake):  # noqa: F811
    f = fake()
    call(tmp_path, _img(tmp_path), quality="final")
    assert f.submits[0]["resolution"] == "1080p" and "draft" not in f.submits[0]


def test_other_models_refuse_a_closing_picture():
    assert not registry.get_capabilities("kling4_flash").end_frame
    with pytest.raises(ProviderSpecError):
        run(registry.generate_video(image_path="a.png", end_image_path="b.png", prompt="p", output_path="o.mp4",
                                    provider="kling4_flash", allow_fallback=False))


# ── what can be shot again ──


def clip_with(tmp_path, seconds=6, provider="kling4_flash", **inputs):
    path = video(tmp_path / "take.mp4", "red", seconds)
    return {"clip_no": 1, "current_version": 1,
            "versions": [{"n": 1, "path": path, "inputs": {"provider": provider, **inputs}}]}


@needs_ffmpeg
def test_the_right_model_shoots_the_part(tmp_path, monkeypatch):
    monkeypatch.setattr(registry._REGISTRY["kling3"], "available_fn", lambda: True)
    clip = clip_with(tmp_path)
    end = segments.plan(clip, "kling4_flash")
    assert (end["start_sec"], end["end_sec"], end["provider"], end["other_model"]) == (3, 6, "kling4_flash", False)
    middle = segments.plan(clip, "kling4_flash", 1, 1.0, 3)
    assert (middle["start_sec"], middle["end_sec"], middle["provider"], middle["other_model"]) == (1, 4, "kling3", True)
    assert middle["cost_cny"] == round(registry.estimate_cost("kling3", 3), 2)
    assert middle["plan_id"] != end["plan_id"]
    assert segments.plan(clip, "kling4_flash", 1, 2.9, 3)["to_end"]  # close enough to the end

    monkeypatch.setattr(registry._REGISTRY["kling3"], "available_fn", lambda: False)
    assert segments.plan(clip, "kling4_flash")["middle_lengths"] == []
    with pytest.raises(segments.Unavailable):
        segments.plan(clip, "kling4_flash", 1, 1.0, 3)


@needs_ffmpeg
def test_parts_that_make_no_sense_are_refused(tmp_path):
    with pytest.raises(segments.Unavailable, match="样片"):
        segments.plan(clip_with(tmp_path, provider="fliq", tier="draft"), "fliq")
    with pytest.raises(segments.Unavailable, match="4 秒"):
        segments.plan(clip_with(tmp_path, seconds=4, provider="fliq"), "fliq")
    clip = clip_with(tmp_path, provider="fliq", tier="final")
    assert segments.plan(clip, "fliq")["cost_cny"] == round(registry.estimate_cost("fliq", 4, "final"), 2)
    with pytest.raises(segments.Unavailable):
        segments.plan(clip, "fliq", 1, 0, 6)


def test_next_shot_only_follows_when_the_ending_changed():
    def review(**new):
        return {"enriched_clips": [
            {"clip_no": 1, "current_version": 3, "versions": [{"n": 1}, {"n": 2, "draft_of": 1}, {"n": 3, **new}]},
            {"clip_no": 2, "current_version": 1, "versions": [{"n": 1, "first_frame_source": "chain", "chained_from": 1}]},
        ]}

    kept = review(ends_like=1)
    assert graph.ending(kept["enriched_clips"][0], 2) == 1
    assert "shot:1" not in graph.stale(graph.build(kept, {}))
    assert "shot:1" in graph.stale(graph.build(review(), {}))


# ── web flow ──


@pytest.fixture(autouse=True)
def room(monkeypatch):
    monkeypatch.setattr(get_settings(), "project_budget_cny", 0)


async def ask(c, url, index=0, **params):
    r = await c.get(f"{url}/clips/{index}/part-plan", params=params)
    return r.json() if r.status_code == 200 else r


def confirm(plan, note="手再抬高一点"):
    return {k: plan[k] for k in ("plan_id", "version", "start_sec", "length_sec")} | {"note": note}


@needs_ffmpeg
@pytest.mark.asyncio
@pytest.mark.parametrize("finished", [False, True])
async def test_reshooting_the_middle_of_a_shot(web_env, finished):  # noqa: F811
    c = web_env["client"]
    url, d = await prepared(c, "kling4_flash")
    await c.post(url + "/generate")
    if finished:
        for i in range(len(d["shots"])):
            await c.post(f"{url}/clips/{i}/review", json={"action": "continue"})
    before = (await c.get(url)).json()
    plan = await ask(c, url, version=1, start=1, length=3)
    assert plan["provider"] == "kling3" and "frames" not in plan
    assert (await c.post(url + "/clips/0/reshoot-part", json=confirm(plan, " "))).status_code == 422
    stale = {**confirm(plan), "start_sec": 0.5}
    assert (await c.post(url + "/clips/0/reshoot-part", json=stale)).status_code == 409
    r = await c.post(url + "/clips/0/reshoot-part", json=confirm(plan))
    assert r.status_code == 202, r.text
    d = (await c.get(url)).json()
    assert d["status"] == before["status"] and not d["error"], d["error"]
    shot = d["shots"][0]
    assert shot["current_version"] == 1 and len(shot["versions"]) == 2
    new = shot["versions"][1]
    assert new["note"] == "重拍 1.0–4.0 秒：手再抬高一点" and new["cost_cny"] == plan["cost_cny"]
    assert new["part"]["of"] == 1 and new["part"]["provider"] == "kling3"
    assert d["cost"]["spent_cny"] == pytest.approx(before["cost"]["spent_cny"] + plan["cost_cny"], abs=0.02)

    assert (await c.post(url + "/clips/0/versions/2/select")).status_code == 200
    d = (await c.get(url)).json()
    assert d["shots"][0]["current_version"] == 2
    assert not any(s["chain_stale"] for s in d["shots"])  # the ending is still the old one
    assert bool(d["final_stale"]) is finished


@needs_ffmpeg
@pytest.mark.asyncio
async def test_a_paid_part_is_not_bought_again_after_a_failed_edit(web_env, monkeypatch):  # noqa: F811
    c = web_env["client"]
    url, _ = await prepared(c, "kling3")
    await c.post(url + "/generate")
    real, calls = clip_splice.splice, []
    real_fn = registry._REGISTRY["kling3"].fn

    async def shoot(**kw):
        calls.append(kw)
        return await real_fn(**kw)

    monkeypatch.setattr(registry._REGISTRY["kling3"], "fn", shoot)

    def broken(*a):
        raise RuntimeError("disk full")

    monkeypatch.setattr(clip_splice, "splice", broken)
    plan = await ask(c, url, version=1, start=1, length=3)
    await c.post(url + "/clips/0/reshoot-part", json=confirm(plan))
    d = (await c.get(url)).json()
    assert d["status"] == "reviewing" and "disk full" in d["error"] and len(d["shots"][0]["versions"]) == 1
    spent = d["cost"]["spent_cny"]
    monkeypatch.setattr(clip_splice, "splice", real)
    await c.post(url + "/clips/0/reshoot-part", json=confirm(await ask(c, url, version=1, start=1, length=3)))
    d = (await c.get(url)).json()
    assert len(d["shots"][0]["versions"]) == 2 and d["cost"]["spent_cny"] == spent and len(calls) == 1
    assert calls[0]["prompt"].startswith("手再抬高一点\n") and calls[0]["end_image_path"]


@needs_ffmpeg
@pytest.mark.asyncio
async def test_nothing_is_charged_when_the_model_fails(web_env, monkeypatch):  # noqa: F811
    c = web_env["client"]
    url, _ = await prepared(c, "kling3")
    await c.post(url + "/generate")
    before = (await c.get(url)).json()

    async def fail(**kw) -> VideoResult:
        raise RuntimeError("busy")

    monkeypatch.setattr(registry._REGISTRY["kling3"], "fn", fail)
    ended = []

    async def release(kind, ref):
        ended.append(kind)

    monkeypatch.setattr(web_api.usage, "release", release)
    await c.post(url + "/clips/0/reshoot-part", json=confirm(await ask(c, url)))
    d = (await c.get(url)).json()
    assert d["cost"]["spent_cny"] == before["cost"]["spent_cny"] and ended == ["clip_part"]
    assert len(d["shots"][0]["versions"]) == 1 and d["status"] == "reviewing"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_a_part_the_model_took_and_failed_is_charged(web_env, monkeypatch):  # noqa: F811
    c = web_env["client"]
    url, _ = await prepared(c, "kling3")
    await c.post(url + "/generate")
    before = (await c.get(url)).json()

    async def fail(**kw) -> VideoResult:
        raise ProviderTaskFailedError("job-1 failed: blocked by the content check", "job-1")

    monkeypatch.setattr(registry._REGISTRY["kling3"], "fn", fail)
    ended = []

    async def settle(kind, ref, amount):
        ended.append((kind, amount))

    monkeypatch.setattr(web_api.usage, "settle", settle)
    plan = await ask(c, url)
    await c.post(url + "/clips/0/reshoot-part", json=confirm(plan))
    d = (await c.get(url)).json()
    assert ended == [("clip_part", pytest.approx(plan["cost_cny"], abs=0.01))]
    assert d["cost"]["spent_cny"] == pytest.approx(before["cost"]["spent_cny"] + plan["cost_cny"], abs=0.02)
    assert len(d["shots"][0]["versions"]) == 1 and d["status"] == "reviewing" and "job-1" in d["error"]


@needs_ffmpeg
@pytest.mark.asyncio
async def test_drafts_and_shots_not_made_yet_have_no_part_to_reshoot(web_env):  # noqa: F811
    c = web_env["client"]
    url, _ = await draft_film(c)
    r = await ask(c, url)
    assert r.status_code == 400 and "样片" in r.json()["detail"]
    url, _ = await prepared(c, "kling3")
    assert (await ask(c, url)).status_code == 400
    await c.post(url + "/generate")
    assert (await ask(c, url, index=1)).status_code == 400
