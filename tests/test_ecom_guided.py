"""Guided product videos: quote before filming, stop and ask instead of retrying, retake one shot."""
from __future__ import annotations

import asyncio
import json
import subprocess
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

import api.ecom_api as ecom_api
from pipeline.ecommerce_video import guided
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.models import ProductInput, ProductProfile, ProductScript, Shot
from pipeline.ecommerce_video.script import length_issues, limits, normalize_script
from pipeline.ecommerce_video.playbooks import HARD_GOODS
from services.ecom import web_jobs
from tests.test_ecom_web import HAS_FFMPEG, _b64, _png, env  # noqa: F401
from tests.test_web_api import quota_db  # noqa: F401

needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg / ffprobe")
JOBS = "/api/v1/web/ecom/jobs"
OK = {"total_cny": 50}  # the price the person saw; high enough unless the test is about it


@pytest_asyncio.fixture
async def client(env, quota_db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    web_jobs._ensure_fakes()
    app = FastAPI()
    app.include_router(ecom_api.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        yield c


@pytest.fixture
def studio(client, monkeypatch):
    """Counts paid video calls; ``scores`` are the product checks to come, then 8.5."""
    from pipeline.ecommerce_video import visual

    class Studio:
        calls: list = []
        scores: list = []

    Studio.calls, Studio.scores = [], []
    for name in ("image_to_video", "kling40_flash_refs_to_video"):
        real = getattr(visual, name)

        def wrap(real):
            async def film(*a, **kw):
                Studio.calls.append(1)
                return await real(*a, **kw)
            return film

        monkeypatch.setattr(visual, name, wrap(real))

    async def score(reference, images):
        return (Studio.scores.pop(0), "吊牌多了一块") if Studio.scores else (8.5, "")

    monkeypatch.setattr(visual, "score_consistency", score)
    return Studio


async def _start(client, **over) -> str:
    body = {"title": "冲锋裤男秋冬加绒直筒休闲裤", "details": "加绒加厚，软壳面料，直筒版型", "price": "¥89",
            "guided": True, "target_sec": 15, "images": [{"filename": "pants.png", "data_base64": _b64(_png())}], **over}
    resp = await client.post(JOBS, json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()["job_id"]


async def _settle(client, job_id) -> dict:
    while not (task := web_jobs._TASKS[job_id]).done():
        await asyncio.wait_for(task, timeout=90)
    return (await client.get(f"{JOBS}/{job_id}")).json()


async def _quoted(client, **over) -> tuple[str, dict]:
    job_id = await _start(client, **over)
    return job_id, await _settle(client, job_id)


def _ai(job) -> list[int]:
    return [s["index"] for s in job["guided"]["shots"] if s["source"] == "ai"]


@needs_ffmpeg
@pytest.mark.asyncio
async def test_nothing_is_filmed_before_the_quote_is_confirmed(client, studio):
    job_id, job = await _quoted(client)
    plan = job["guided"]
    assert (job["status"], plan["stage"], job["resumable"]) == ("waiting", "quote", False)
    assert studio.calls == [] and "video" not in job["cost"]["by_kind"]
    assert plan["spent"] < 0.5, "报价前只有写分镜和配音"
    assert len(plan["shots"]) == 4 and plan["budget"] == web_jobs.GUIDED_BUDGET_CNY
    assert all(s["ai_price"] is None for s in plan["shots"] if s["type"] in ("part", "cta"))
    assert plan["to_spend"] >= sum(s["ai_price"] for s in plan["shots"] if s["source"] == "ai") > 0
    assert (await client.post(f"{JOBS}/{job_id}/shots/0/decision", json={"action": "retake"})).status_code == 409


@needs_ffmpeg
@pytest.mark.asyncio
async def test_all_local_plan_costs_no_video_and_keeps_the_edited_line(client, studio):
    job_id, job = await _quoted(client)
    before = job["guided"]["to_spend"]
    shots = [{"index": s["index"], "source": "local"} for s in job["guided"]["shots"]]
    shots[0]["narration"] = "天冷了，换条厚裤子。"
    assert (await client.post(f"{JOBS}/{job_id}/plan", json={**OK, "shots": shots})).status_code == 200
    done = await _settle(client, job_id)
    assert done["status"] == "done", done["error"]
    assert studio.calls == [] and done["cost"]["by_kind"].get("video") is None and before > 0
    assert done["guided"]["shots"][0]["narration"] == "天冷了，换条厚裤子。" and done["video_url"]
    clip = await client.get(done["guided"]["shots"][0]["clip_url"])
    assert clip.status_code == 200 and clip.headers["content-type"] == "video/mp4"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_a_changed_product_stops_and_asks_instead_of_buying_again(client, studio):
    job_id, job = await _quoted(client)
    studio.scores = [3.0]
    await client.post(f"{JOBS}/{job_id}/plan", json=OK)
    asked = await _settle(client, job_id)
    first = _ai(job)[0]
    shot = asked["guided"]["shots"][first]
    assert asked["status"] == "waiting" and asked["guided"]["stage"] == "shoot"
    assert (shot["needs"], shot["needs_note"], shot["step"]) == ("mismatch", "吊牌多了一块", "needs")
    assert len(studio.calls) == len(_ai(job)), "其余镜头照拍，走样的不自动重拍"
    assert [t["take"] for t in shot["takes"]] == [1]
    assert (await client.get(shot["takes"][0]["url"])).status_code == 200

    # keep it as it is: free
    spent = asked["guided"]["spent"]
    await client.post(f"{JOBS}/{job_id}/shots/{first}/decision", json={"action": "use", "take": 1})
    done = await _settle(client, job_id)
    assert done["status"] == "done", done["error"]
    assert done["guided"]["spent"] == spent and len(studio.calls) == len(_ai(job))


@needs_ffmpeg
@pytest.mark.asyncio
async def test_retake_buys_one_more_and_local_buys_none(client, studio):
    job_id, job = await _quoted(client)
    first = _ai(job)[0]
    studio.scores = [3.0]
    await client.post(f"{JOBS}/{job_id}/plan", json=OK)
    await _settle(client, job_id)
    filmed = len(studio.calls)
    studio.scores = [2.0]
    await client.post(f"{JOBS}/{job_id}/shots/{first}/decision", json={"action": "retake"})
    again = await _settle(client, job_id)
    assert again["status"] == "waiting" and len(studio.calls) == filmed + 1
    assert len(again["guided"]["shots"][first]["takes"]) == 2
    await client.post(f"{JOBS}/{job_id}/shots/{first}/decision", json={"action": "local"})
    done = await _settle(client, job_id)
    assert done["status"] == "done", done["error"]
    assert len(studio.calls) == filmed + 1 and done["guided"]["shots"][first]["source"] == "local"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_a_finished_video_can_retake_one_shot_and_go_back_for_free(client, studio):
    job_id, job = await _quoted(client)
    await client.post(f"{JOBS}/{job_id}/plan", json=OK)
    done = await _settle(client, job_id)
    assert done["status"] == "done", done["error"]
    first, filmed, spent = _ai(job)[0], len(studio.calls), done["guided"]["spent"]
    clips = {s["index"]: s["clip_url"] for s in done["guided"]["shots"]}
    resp = await client.post(f"{JOBS}/{job_id}/shots/{first}/decision", json={"action": "retake"})
    assert resp.status_code == 200 and resp.json()["status"] in ("queued", "running")
    assert not resp.json()["guided"]["remixing"]
    revised = await _settle(client, job_id)
    assert revised["status"] == "done", revised["error"]
    shot = revised["guided"]["shots"][first]
    assert len(studio.calls) == filmed + 1 and [t["selected"] for t in shot["takes"]] == [False, True]
    assert revised["cost"]["total"] == pytest.approx(revised["guided"]["spent"], abs=0.01)
    assert revised["guided"]["spent"] == pytest.approx(spent + shot["ai_price"], abs=0.011)
    assert all(s["clip_url"] == clips[s["index"]] for s in revised["guided"]["shots"] if s["index"] != first)
    await client.post(f"{JOBS}/{job_id}/shots/{first}/decision", json={"action": "use", "take": 1})
    back = await _settle(client, job_id)
    assert back["status"] == "done" and len(studio.calls) == filmed + 1
    assert [t["selected"] for t in back["guided"]["shots"][first]["takes"]] == [True, False]
    assert back["guided"]["spent"] == revised["guided"]["spent"]


@needs_ffmpeg
@pytest.mark.asyncio
async def test_own_footage_replaces_a_shot_without_paying(client, studio, tmp_path):
    clip = tmp_path / "mine.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=640x480:d=2:r=25",
                    "-pix_fmt", "yuv420p", str(clip)], check=True)
    job_id, job = await _quoted(client)
    first = _ai(job)[0]
    bad = await client.post(f"{JOBS}/{job_id}/shots/{first}/footage", content=b"not a video" * 50)
    assert bad.status_code == 400 and "MP4" in bad.json()["detail"]
    ok = await client.post(f"{JOBS}/{job_id}/shots/{first}/footage", content=clip.read_bytes())
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "waiting" and ok.json()["guided"]["shots"][first]["source"] == "footage"
    await client.post(f"{JOBS}/{job_id}/plan", json={**OK, "shots": [{"index": first, "source": "footage"}]})
    done = await _settle(client, job_id)
    assert done["status"] == "done", done["error"]
    assert done["guided"]["shots"][first]["source"] == "footage" and len(studio.calls) == len(_ai(job)) - 1


@needs_ffmpeg
@pytest.mark.asyncio
async def test_over_the_limit_is_refused_until_it_is_raised(client, studio):
    job_id, job = await _quoted(client, budget_cny=0.5)
    refused = await client.post(f"{JOBS}/{job_id}/plan", json=OK)
    assert refused.status_code == 409 and "超过上限" in refused.json()["detail"]
    assert studio.calls == [] and web_jobs.get_job(job_id)["status"] == "waiting"
    assert (await client.post(f"{JOBS}/{job_id}/plan", json={**OK, "budget_cny": 0.2})).status_code == 409
    raised = await client.post(f"{JOBS}/{job_id}/plan", json={**OK, "budget_cny": 20})
    assert raised.status_code == 200, raised.text
    assert (await _settle(client, job_id))["status"] == "done"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_a_failed_shot_asks_and_keeps_the_rest(client, studio, monkeypatch):
    from pipeline.ecommerce_video import visual

    job_id, job = await _quoted(client)
    real, broken = visual.image_to_video, [True]

    async def flaky(*a, **kw):
        if broken:
            broken.pop()
            raise RuntimeError("provider said no")
        return await real(*a, **kw)

    monkeypatch.setattr(visual, "image_to_video", flaky)
    await client.post(f"{JOBS}/{job_id}/plan", json=OK)
    asked = await _settle(client, job_id)
    needing = [s for s in asked["guided"]["shots"] if s["needs"]]
    assert [s["needs"] for s in needing] == ["failed"]
    await client.post(f"{JOBS}/{job_id}/shots/{needing[0]['index']}/decision", json={"action": "retake"})
    assert (await _settle(client, job_id))["status"] == "done"


@pytest.mark.asyncio
async def test_other_jobs_cannot_be_decided_shot_by_shot(client):
    job_id = web_jobs.create_job(web_jobs.validate_request(title="杯子", details="", images=[("a.png", _png())]),
                                 [("a.png", _png())])
    for path, body in (("plan", OK), ("shots/0/decision", {"action": "local"})):
        assert (await client.post(f"{JOBS}/{job_id}/{path}", json=body)).status_code == 409
    assert web_jobs.get_job(job_id)["guided"] is None
    assert (await client.get(f"{JOBS}/{job_id}/shots/0/clip")).status_code == 404


@pytest.mark.asyncio
async def test_options_give_an_estimate_for_every_model(client):
    guided_options = (await client.get("/api/v1/web/ecom/options")).json()["guided"]
    for row in guided_options["estimates"].values():
        assert 0 < row["15"]["total"] < row["30"]["total"]
        for estimate in row.values():
            assert Decimal(str(estimate["total"])) == Decimal(str(estimate["ai"])) + Decimal(str(estimate["other"]))


@pytest.mark.asyncio
async def test_estimate_rounds_each_displayed_subtotal_to_cents(client, monkeypatch):
    monkeypatch.setattr(CostLedger, "video_cost", lambda seconds, provider: 3.0)
    monkeypatch.setattr(CostLedger, "image_cost", lambda: 0.20)
    monkeypatch.setattr(CostLedger, "llm_cost", lambda calls: 0.10)
    monkeypatch.setattr(CostLedger, "tts_cost", lambda chars: chars * 0.0005)
    options = (await client.get("/api/v1/web/ecom/options")).json()
    prices = options["guided"]["estimates"]["kling4_flash"]
    for seconds, expected in [("15", (9.40, 0.14, 9.54)), ("30", (15.80, 0.18, 15.98))]:
        row = prices[seconds]
        assert (row["ai"], row["other"], row["total"]) == expected


# ── plain rules ──────────────────────────────────────────────────────────────


def _shot(**over) -> Shot:
    return Shot(**{"index": 0, "role": "hook", "type": "scene", "narration": "你好", **over})


def test_decisions_apply_twice_with_the_same_result(tmp_path):
    shot = _shot(video_tasks=[{"state": "received"}], clip_path="x", clip_receipt={"a": 1}, needs="mismatch")
    script, manifest = ProductScript("t", [shot]), {}
    guided.save_decisions(tmp_path, shots={0: {"action": "retake"}}, approved_total=5)
    for _ in range(2):  # a crash before the file is cleared must not allow a second extra take
        guided.apply_decisions(script, manifest, tmp_path)
        assert (shot.takes_allowed, shot.needs, shot.clip_path) == (2, "", "")
    guided.clear_decisions(tmp_path)
    assert manifest["approved"] and not guided.apply_decisions(script, manifest, tmp_path)


def test_switching_a_scene_to_the_photo_and_back_keeps_the_paid_picture():
    shot = _shot(frame_path="ai.jpg")
    guided._to_local(shot)
    assert (shot.frame_path, shot.ai_frame) == ("", "ai.jpg")
    shot.frame_path = "photo.jpg"
    guided._to_local(shot)
    assert (shot.frame_path, shot.ai_frame) == ("photo.jpg", "ai.jpg")
    guided._to_ai(shot)
    assert (shot.frame_path, shot.ai_frame) == ("ai.jpg", "")
    hero = _shot(type="hero", frame_path="photo.jpg")
    guided._to_local(hero)
    guided._to_ai(hero)
    assert hero.frame_path == "photo.jpg"


def test_an_edited_line_is_voiced_again_and_the_old_voice_kept(tmp_path):
    mp3 = tmp_path / "shot00.mp3"
    mp3.write_bytes(b"old")
    shot = _shot(audio_path=str(mp3), audio_duration_ms=1000, voice_receipt={"a": 1})
    assert guided.edit_narration(shot, "全网最低价") and "最低" not in shot.narration
    assert (shot.audio_path, shot.audio_duration_ms, shot.voice_receipt) == ("", 0, {})
    assert not mp3.exists() and [f.read_bytes() for f in tmp_path.iterdir()] == [b"old"]
    filmed = _shot(video_tasks=[{"state": "failed"}])
    guided.edit_narration(filmed, "新台词")
    assert filmed.narration == "你好"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_the_quote_is_what_filming_costs_and_a_dearer_line_is_quoted_again(client, studio):
    job_id, job = await _quoted(client)
    plan = job["guided"]
    seen = round(plan["spent"] + plan["to_spend"], 2)
    first = _ai(job)[0]
    long = "这条裤子又厚又暖和，爬山通勤都能穿，口袋还有拉链，手机钥匙放进去都不会掉出来。"
    await client.post(f"{JOBS}/{job_id}/plan", json={"total_cny": seen, "shots": [{"index": first, "narration": long}]})
    again = await _settle(client, job_id)
    assert (again["status"], again["guided"]["stage"], again["guided"]["requoted"]) == ("waiting", "quote", True)
    assert studio.calls == [] and again["guided"]["shots"][first]["narration"] == long
    agreed = round(again["guided"]["spent"] + again["guided"]["to_spend"], 2)
    assert agreed > seen
    await client.post(f"{JOBS}/{job_id}/plan", json={"total_cny": agreed})
    done = await _settle(client, job_id)
    assert done["status"] == "done", done["error"]
    assert done["guided"]["spent"] == pytest.approx(agreed, abs=0.02)


def test_ready_needs_the_quote_and_every_shot(tmp_path):
    manifest = {"script": {"shots": [{"index": 0, "needs": "failed"}, {"index": 1}]}}
    assert not guided.ready(manifest, {"shots": {"0": {}}})
    assert not guided.ready({**manifest, "approved": True}, {})
    assert guided.ready({**manifest, "approved": True}, {"shots": {"0": {"action": "local"}}})


def test_length_sets_the_number_of_words_and_shots():
    product = ProductInput("杯子", "杯子", ["a"], target_sec=15)
    assert limits(product, HARD_GOODS)[3] == 73
    assert limits(ProductInput("杯子", "杯子", ["a"]), HARD_GOODS) == (5, 7, 70, 150)
    profile = ProductProfile(name="杯子", category="", appearance="", selling_points=[])
    raw = {"shots": [{"narration": f"第{i}句", "type": "hero"} for i in range(7)]}
    script = normalize_script(json.loads(json.dumps(raw)), product, profile)
    assert len(script.shots) == 4 and script.shots[-1].type == "cta"


def test_a_chosen_length_flags_long_and_repeated_lines():
    product = ProductInput("山间茶", "净含量50g", ["a"], target_sec=15)
    said = "山间茶净含量50g，到手价39.9，日常泡茶很合适，喜欢就看看。"
    issues = length_issues([said, said[1:], said[2:], said], product)
    assert "念不完" in issues[0] and len(issues) == 4
    assert length_issues(["茶叶在水里慢慢舒展。", "白盒绿底，放桌上清清爽爽。", "到手三十九块九。"], product) == []
    assert length_issues([said, said], ProductInput("茶", "", ["a"])) == []


@pytest.mark.asyncio
async def test_the_claims_check_sees_the_photos_and_never_pads(monkeypatch):
    from pipeline.ecommerce_video import claims

    prompts = []

    async def llm(system, prompt, **kw):
        prompts.append(prompt)
        text = "山间茶净含量50g，日常泡茶很合适，喜欢就看看。" if len(prompts) == 1 else ["小小一盒。", "热水一冲就好。"]
        return json.dumps({"shots": [{"index": i, "unsupported": ["回甘"], "onscreen_text": "",
                                      "narration": text if isinstance(text, str) else text[i]} for i in (0, 1)]})

    monkeypatch.setattr(claims, "call_deepseek", llm)
    monkeypatch.setattr(claims, "MAX_ROUNDS", 1)
    script = ProductScript("茶", [_shot(narration="入口回甘"), _shot(index=1, narration="回甘持久")])
    product = ProductInput("山间茶", "净含量50g", ["a"], target_sec=15)
    await claims.review_claims(script, product, visible=["白盒，绿色叶子图案"])
    assert "绿色叶子图案" in prompts[0] and "80%" not in prompts[0] and "几乎一样" in prompts[1]
    assert [s.narration for s in script.shots] == ["小小一盒。", "热水一冲就好。"]


@pytest.mark.parametrize("line,kept", [("看着就清爽。", False), ("到手价¥39.9，点击下方小黄车带走。", True), ("三十九块九。", True), ("到手价39块9，点下方小黄车。", True)])
def test_the_last_line_always_says_the_price(line, kept):
    from pipeline.ecommerce_video.claims import ensure_price

    script = ProductScript("茶", [_shot(narration=line)])
    ensure_price(script, ProductInput("山间茶", "", ["a"], price="¥39.9", price_note="到手价", cta_text="点击下方小黄车", target_sec=15))
    assert script.shots[0].narration == (line if kept else "到手价¥39.9，点击下方小黄车。")


def test_only_the_price_and_buying_prompt_are_drawn_over_the_film(tmp_path):
    from PIL import Image

    from pipeline.ecommerce_video.assemble import render_overlay

    product = ProductInput("茶", "", ["a"], price="¥39.9", cta_text="点击下方小黄车")
    script = ProductScript("喝茶别将就", [_shot(onscreen_text="茶叶图案"), _shot(index=1, onscreen_text="茶叶图案")])
    for i, shot in enumerate(script.shots):
        assert Image.open(render_overlay(shot, script, product, tmp_path / f"{i}.png", is_first=i == 0)).getbbox() is None
    tail = _shot(index=2, type="cta")
    assert Image.open(render_overlay(tail, script, product, tmp_path / "t.png", is_first=False)).getbbox()


@pytest.mark.parametrize("seen", [False, True])
def test_a_closeup_keeps_the_product_above_the_subtitles(tmp_path, monkeypatch, seen):
    from PIL import Image

    from pipeline.ecommerce_video.frames import SUBTITLE_TOP, make_detail_frame

    photo = Image.new("RGB", (720, 1280), (200, 200, 200))
    photo.paste((20, 90, 40), (160, 300, 560, 960))
    photo.save(tmp_path / "p.png")
    box = None
    if seen:  # 程序自己认不出，用识图给的范围
        monkeypatch.setattr("pipeline.ecommerce_video.frames._product_box", lambda im: None)
        box = [160 / 720, 300 / 1280, 560 / 720, 960 / 1280]
    frame = Image.open(make_detail_frame(tmp_path / "p.png", tmp_path / "f.jpg", product_box=box)).convert("RGB")
    column = [frame.getpixel((540, y))[0] < 110 for y in range(frame.height)]
    assert abs(max(y for y, dark in enumerate(column) if dark) - SUBTITLE_TOP) < 40
    assert sum(column) > 1300


@needs_ffmpeg
@pytest.mark.asyncio
async def test_lines_of_a_finished_video_change_without_filming(client, studio, monkeypatch):
    job_id, job = await _quoted(client)
    await client.post(f"{JOBS}/{job_id}/plan", json=OK)
    done = await _settle(client, job_id)
    assert done["status"] == "done", done["error"]
    shots, filmed, spent = done["guided"]["shots"], len(studio.calls), done["guided"]["spent"]
    bought, local = _ai(done)[0], next(s["index"] for s in shots if s["source"] == "local")
    assert shots[bought]["clip_seconds"] and shots[local]["clip_seconds"] is None
    url, new = f"{JOBS}/{job_id}/lines", {bought: "这条裤子真暖和。", local: "手机钥匙放进去，跑起来也不会掉出来。"}
    for bad in ({"index": bought, "narration": " "}, {"index": bought, "narration": "字" * 61},
                {"index": bought, "narration": shots[bought]["narration"]}):
        assert (await client.post(url, json={"lines": [bad]})).status_code == 409
    resp = await client.post(url, json={"lines": [{"index": i, "narration": t} for i, t in new.items()]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["guided"]["remixing"] and not done["guided"]["shots"][bought]["needs"]
    after = await _settle(client, job_id)
    assert after["status"] == "done", after["error"]
    now = after["guided"]["shots"]
    assert len(studio.calls) == filmed and {i: now[i]["narration"] for i in new} == new
    assert now[bought]["clip_url"] == shots[bought]["clip_url"] and now[bought]["source"] == "ai"
    assert now[local]["source"] == "local" and now[local]["seconds"] != shots[local]["seconds"]
    assert [s["narration"] for s in now if s["index"] not in new] == [s["narration"] for s in shots if s["index"] not in new]
    voice = sum(len(t) for t in new.values()) * done["guided"]["voice_cny_per_char"]
    assert after["cost"]["total"] - done["cost"]["total"] == pytest.approx(voice, abs=0.006)
    assert spent <= after["guided"]["spent"] < spent + 0.05
    assert not (web_jobs.job_dir(job_id) / guided.DECISIONS).exists()
    # 全部台词都改、改很多次，也不会退回报价页
    monkeypatch.setattr(guided, "costs_more_than_agreed", lambda *a: True)
    await client.post(url, json={"lines": [{"index": s["index"], "narration": f"第{s['index']}句新台词。"} for s in now]})
    again = await _settle(client, job_id)
    assert (again["status"], len(studio.calls)) == ("done", filmed), again["error"]


@pytest.mark.asyncio
async def test_a_script_too_short_for_the_length_is_filled_and_the_best_draft_kept(monkeypatch):
    from pipeline.ecommerce_video import script as S

    product = ProductInput("山间茶", "净含量50g", ["a"], target_sec=15)
    profile = ProductProfile(name="山间茶", category="", appearance="", selling_points=[])
    good = ["早上起来先烧一壶水，桌上放好玻璃杯。", "热水顺着杯壁倒下去，叶子一片片舒展。", "米白盒子配一片绿叶，摆着也清爽。", "到手价三十九块九，点下方小黄车。"]
    drafts = [["喝茶吗？", "热水一冲。", "盒子好看。", "点小黄车。"], good, good]
    prompts = []

    async def llm(system, prompt, **kw):
        prompts.append(prompt)
        return json.dumps({"shots": [{"narration": t, "type": "hero"} for t in drafts[len(prompts) - 1]]})

    monkeypatch.setattr(S, "call_deepseek", llm)
    script = await S.write_script(product, profile)
    assert len(prompts) == 2 and "撑不满 15 秒" in prompts[1] and "热水一冲。" in prompts[1]
    assert [s.narration for s in script.shots] == good
    prompts.clear()
    drafts[:] = [drafts[0], ["喝茶吗？", "喝茶吗？", "喝茶吗？", "点小黄车。"], ["喝茶。", "热水。", "盒子。", "点。"]]
    kept = await S.write_script(product, profile)
    assert len(prompts) == 3 and kept.shots[1].narration == "热水一冲。"
