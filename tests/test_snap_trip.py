"""Real API, queue and budget with an entirely offline Kling double."""
import asyncio

import pytest

from services.accounts import context, usage
from services.ecom.library import LibraryNotFound
from services.effects import snap_trip, stories, story_kling, story_media
from tests.test_effects import _picture, client, env, quota_db  # noqa: F401

BASE = stories.ROOT
pytestmark = pytest.mark.asyncio


@pytest.fixture
def model(monkeypatch):
    calls = {"post": [], "get": [], "fail": "", "render": []}

    async def post(auth, path, body):
        calls["post"].append(body)
        if calls["fail"] == "submit":
            raise TimeoutError()
        return str(len(calls["post"]))

    async def get(auth, task, target, kind):
        calls["get"].append(task)
        if calls["fail"] == target.name.split("_")[0]:
            raise TimeoutError()
        if calls["fail"] == "rejected":
            raise story_kling.Rejected("failed")
        if kind == "image":
            target.write_bytes((target.parent/"source.jpg").read_bytes())
        else:
            target.write_bytes(b"native")

    def render(paths, lines, mode, out, voice):
        calls["render"].append(paths)
        if calls["fail"] == "render":
            raise RuntimeError()
        out.write_bytes(b"finished")
        out.with_suffix(".srt").write_text(lines[0]["zh"])

    monkeypatch.setattr(story_kling, "account", lambda image: True)
    monkeypatch.setattr(story_kling, "submit", post)
    monkeypatch.setattr(story_kling, "collect", get)
    def trial(src, out, lines, voice, mode, already_synced=False):
        out.write_bytes(src.read_bytes())
        return []

    monkeypatch.setattr(story_media, "trial", trial)
    monkeypatch.setattr(story_media, "verify", lambda *args: None)
    monkeypatch.setattr(story_media, "align", lambda *args: [])
    monkeypatch.setattr(story_media, "render", render)
    return calls


async def create(c):
    res = await c.post(BASE, json={"image": _picture()})
    assert res.status_code == 201, res.text
    return res.json()


def body(s, action):
    q = s["plans"].get(action, {"rows": [], "total": 0})
    return dict(revision=s["revision"], units=[r["unit"] for r in q["rows"]],
                agreed_cny=q["total"], action=action, consent=True)


async def do(c, s, action):
    url = BASE+"/"+s["id"]
    result = await c.post(url+"/actions", json=body(s, action))
    assert result.status_code == 200, result.text
    await asyncio.gather(*stories._tasks)
    return (await c.get(url)).json()


async def save(c, s):
    res = await c.put(BASE+"/"+s["id"], json={k: s[k] for k in ("lines", "approved", "voice", "mode", "revision")})
    assert res.status_code == 200, res.text
    return res.json()


async def ready(c):
    s = await do(c, await create(c), "portrait")
    assert s["refs"][0] and not s["refs"][1] and "full" not in s["plans"]
    s = await do(c, s, "looks")
    assert all(s["refs"]) and "full" not in s["plans"]
    s["approved"] = True
    return await save(c, s)


async def test_direct_story_and_edit_costs(client, model):
    s = await ready(client)
    assert len(model["post"]) == 5
    assert all(len(p["contents"]) == 3 for p in model["post"][1:])
    s = await do(client, s, "full")
    assert len(s["versions"]) == 1 and s["spent"] == 20
    a, b = model["post"][-2:]
    assert [v["settings"]["duration"] for v in (a,b)] == [11,19]
    assert all(v["settings"]["audio"] == "native" for v in (a,b))
    assert a["contents"][1]["url"] == b["contents"][-1]["url"]
    assert "SILENT" in b["contents"][0]["text"]
    s["lines"][0]["zh"] = "换一个译文"
    s["lines"][1]["advance"] = 70
    s = await save(client, s)
    assert s["plans"]["full"]["total"] == 0
    s = await do(client, s, "full")
    assert len(model["post"]) == 7
    assert (await client.get(s["versions"][0]["srt"])).text == "换一个译文"
    assert (await client.get(s["versions"][1]["srt"])).text != "换一个译文"
    s["lines"][-1]["en"] = "Just order in."
    s = await save(client, s)
    assert s["plans"]["full"]["total"] == 11.4
    s = await do(client, s, "full")
    assert len(model["post"]) == 8 and s["spent"] == 31.4
    assert model["render"][-1][0] == model["render"][0][0]
    s = await do(client, s, "ref1")
    assert not s["approved"]
    s["approved"] = True
    assert (await save(client, s))["plans"]["full"]["total"] == 6.6
    assert (await usage.summary())["spent_cny"] == 31.8


async def test_quote_consent_revision_and_collect_only(client, model):
    s = await ready(client)
    url = BASE+"/"+s["id"]+"/actions"
    pay = body(s, "full")
    for bad in [{"agreed_cny": 0}, {"consent": False}, {"units": ["B"]}]:
        assert (await client.post(url, json=pay | bad)).status_code == 409
    model["fail"] = "B"
    s = await do(client, s, "full")
    assert s["resume"] and s["parts"].keys() == {"A"}
    assert (await client.post(url, json=pay)).status_code == 409
    assert len(model["post"]) == 7
    model["fail"] = ""
    s = await do(client, s, "resume")
    assert len(model["post"]) == 7 and model["get"][-2:] == ["7", "7"]
    assert s["spent"] == 20 and len(s["versions"]) == 1
    assert (await usage.summary())["spent_cny"] == 20


async def test_failed_unit_render_and_trial(client, model):
    s = await ready(client)
    s = await do(client, s, "trial")
    assert s["spent"] == 9.2 and s["versions"][0]["kind"] == "trial"
    assert s["plans"]["full"]["total"] == 18
    model["fail"] = "render"
    s = await do(client, s, "full")
    assert s["error"] and s["plans"]["full"]["total"] == 0
    model["fail"] = ""
    s = await do(client, s, "full")
    assert len(model["post"]) == 8
    model["fail"] = "rejected"
    s = await do(client, s, "redoA")
    assert s["error"] and s["spent"] == 27.2 and not s["resume"]
    model["fail"] = "submit"
    s = await do(client, s, "redoA")
    assert s["uncertain"] and not s["plans"]


async def test_privacy_and_guardrails(client, model):
    s = await create(client)
    key = s["id"]
    assert (await client.get(s["source"])).status_code == 200
    assert (await client.get(s["source"].replace("source.jpg", "job.json"))).status_code == 404
    token = context.set_current(context.Principal("another"))
    try:
        assert not stories.listing()
        with pytest.raises(LibraryNotFound):
            stories.asset(key, "source.jpg")
    finally:
        context.reset_current(token)
    s["lines"][9]["start"] = 21000
    assert (await client.put(BASE+"/"+key, json=s)).status_code == 400
    assert (await client.delete(BASE+"/"+key, params={"revision":s["revision"]})).status_code == 204
    assert (await client.get(s["source"])).status_code == 404


async def test_local_opt_in_is_scoped(monkeypatch):
    monkeypatch.setenv("WEB_FAKE_PIPELINE","1")
    monkeypatch.setattr(story_kling, "_local", ("local", "example"))
    assert not story_kling.account(True)
    token = context.set_current(context.Principal("local", user_id="reviewer"))
    try:
        assert story_kling.account(True) and story_kling.account(False)
    finally:
        context.reset_current(token)
    assert "SILENT" in snap_trip.prompt(snap_trip.defaults(), "trial")


async def test_one_click_one_reservation(client, model, monkeypatch):
    s = await create(client)
    started, proceed = asyncio.Event(), asyncio.Event()
    reserve = usage.reserve

    async def hold(*args, **kwargs):
        started.set()
        await proceed.wait()
        await reserve(*args, **kwargs)

    monkeypatch.setattr(usage, "reserve", hold)
    url = BASE+"/"+s["id"]+"/actions"
    pay = body(s, "portrait")
    first = asyncio.create_task(client.post(url, json=pay))
    await asyncio.wait_for(started.wait(), 5)
    try:
        assert (await client.post(url, json=pay)).status_code == 409
    finally:
        proceed.set()
    assert (await first).status_code == 200
    await asyncio.gather(*stories._tasks)
    assert (await usage.summary())["spent_cny"] == .4
    assert len(model["post"]) == 1


async def test_mouth_estimate_and_no_cross_scene_audio():
    import numpy as np
    t = np.arange(1, 40)/24
    wave = np.zeros(32000)
    gap = np.random.default_rng(11).uniform(0, 10, len(t))
    for sec, opening in zip(t, gap):
        center = round((sec+.08)*16000)
        wave[center-280:center+280] = opening**2
    assert abs(story_media._estimate(t, gap, wave)-80) <= 10
    assert story_media._estimate(t, np.ones_like(t), wave) == 0
    source = np.zeros((48000, 2))
    source[24000] = 1
    mixed = source.copy()
    story_media._move(source, mixed, 80, 0, 1000)
    assert np.argmax(mixed[:,0]) == 24000-80*48
    assert np.all(mixed[:1000] == 0) and np.all(mixed[-1000:] == 0)


async def test_voice_and_subtitles_are_independent(client, model):
    s = await do(client, await ready(client), "full")
    english_parts = s["parts"].copy()
    s["mode"] = "ru"
    s["lines"][0]["ru"] = "Хочу поесть."
    s["lines"][0]["advance"] = 80
    s = await do(client, await save(client, s), "full")
    assert len(model["post"]) == 7 and s["versions"][0]["mode"] == "ru"
    assert s["voice"] == "en"
    s.update(voice="ru", mode="en_ru")
    s = await save(client, s)
    assert s["lines"][0]["advance"] == 0 and s["plans"]["full"]["total"] == 18
    assert s["trial"][0] == "Хочу поесть."
    s = await do(client, s, "full")
    for request in model["post"][-2:]:
        prompt = request["contents"][0]["text"]
        assert "native Russian" in prompt and "British English" not in prompt
        assert request["settings"]["audio"] == "native"
    assert "Хочу поесть." in model["post"][-2]["contents"][0]["text"]
    assert s["versions"][0]["voice"] == "ru" and s["versions"][1]["voice"] == "en"
    s["lines"][0]["en"] = "I fancy hot pot."
    s = await save(client, s)
    assert s["plans"]["full"]["total"] == 0
    s["lines"][0]["en"] = snap_trip.defaults()[0]["en"]
    s["lines"][10]["ru"] = "Закажу доставку."
    s = await save(client, s)
    assert s["plans"]["full"]["total"] == 11.4
    s["voice"] = "en"
    s = await save(client, s)
    assert s["parts"] == english_parts and s["plans"]["full"]["total"] == 0
    assert s["lines"][0]["advance"] == 80


async def test_wrong_language_stops_before_second_paid_submission(client, model, monkeypatch):
    s = await ready(client)
    s["voice"] = "ru"
    s = await save(client, s)

    def wrong(*args):
        raise story_media.WrongLanguage()

    monkeypatch.setattr(story_media, "align", wrong)
    s = await do(client, s, "full")
    assert len(model["post"]) == 6 and not s["versions"]
    assert s["error"] and (await client.get(s["review"])).status_code == 200
    assert (await usage.summary())["spent_cny"] == 8.6
    assert s["plans"]["full"]["total"] == 18


async def test_trial_subtitles_are_local_and_legacy_voice_is_preserved(client, model):
    s = await ready(client)
    s = await do(client, s, "trial")
    s["mode"] = "ru_zh"
    s = await save(client, s)
    assert s["plans"]["trial"]["total"] == 0
    assert s["plans"]["redoTrial"]["total"] == 7.2
    s = await do(client, s, "trial")
    assert len(model["post"]) == 6
    assert s["versions"][0]["mode"] == "ru_zh"
    legacy = stories.load(s["id"])
    del legacy["voice"]
    for line in legacy["lines"]:
        del line["ru"]
    legacy["parts"]["trial"]["inputs"].pop()
    legacy["lines"][1]["en"] = "I changed this."
    stories.store(legacy)
    s = (await client.get(BASE+"/"+s["id"])).json()
    assert s["voice"] == "en" and s["lines"][0]["ru"] == "Хочу хого."
    assert s["lines"][1]["ru"] == ""
    assert s["plans"]["trial"]["total"] == 0


async def test_multilingual_alignment_and_modes():
    from types import SimpleNamespace
    lines = snap_trip.defaults()
    for lang in ("en", "zh", "ru"):
        snap_trip.check(lines,lang,"ru_en")
        assert lines[0][lang] in snap_trip.prompt(lines,"trial",lang)
        words = [SimpleNamespace(word=l[lang], start=l["start"]/1000, end=l["end"]/1000) for l in lines[:5]]
        warnings = []
        story_media._match(words,"A",lines,warnings,lang)
        assert not warnings
    assert story_media._normal("Орёл, ещё!") == "орелеще"
    assert snap_trip.caption_languages("ru_en") == ["ru","en"]
    assert snap_trip.caption_languages("both") == ["en","zh"]
    assert snap_trip.caption_languages("off") == []
