"""The selling-point and price card at the end of an e-commerce video (services/ecom/offer_card.py)."""
from __future__ import annotations

import asyncio
import shutil
import subprocess

import pytest

from services.ecom import offer_card, web_jobs
from services.ecom.offer_card import OfferCardError
from tests.test_ecom_library import LOGO, _product
from tests.test_ecom_web import _wait, client, env  # noqa: F401
from tests.test_web_api import quota_db  # noqa: F401

BASE = "/api/v1/web/ecom"
CARD = {"points": [{"key": "6 叶刀头", "text": "打得更细"}], "price": "¥199", "note": "到手价"}
needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="需要 ffmpeg / ffprobe")


def _clip(path, sec: float, size="1080x1920", color="red", sound=True):
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s={size}:d={sec}:r=24"]
    if sound:
        cmd += ["-f", "lavfi", "-i", f"sine=d={sec}", "-c:a", "aac"]
    subprocess.run([*cmd, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


@pytest.fixture
def renderer(monkeypatch):
    """Stands in for Node + Chrome; records what was drawn and can be told to fail. The film itself
    is a tiny ready-made one: test_ecom_web.py already runs the whole pipeline."""
    from pipeline.ecommerce_video import runner

    calls: list[dict] = []

    async def film(product, *, job_id, budget, provider):
        base = web_jobs.job_dir(job_id)
        await asyncio.to_thread(_clip, base / "final.mp4", 2, "360x640", "blue")
        report = {"video": str(base / "final.mp4"), "duration_sec": 2.0}
        web_jobs._write_json(base / "manifest.json", {"profile": {"name": "榨汁杯"}, "steps": [s for s, _ in web_jobs.STAGES]})
        web_jobs._write_json(base / "report.json", report)
        return report

    monkeypatch.setattr(runner, "run_ecom_video", film)

    async def render(card, name, image, work):
        assert image.is_file()
        calls.append({"card": card, "name": name})
        if card["price"] == "404":
            raise OfferCardError("渲染失败，请重试")
        work.mkdir(parents=True, exist_ok=True)
        return await asyncio.to_thread(_clip, work / "card.mp4", 1, "360x640")

    monkeypatch.setattr(offer_card, "render_card", render)
    monkeypatch.setattr(offer_card, "unavailable_reason", lambda: "")
    return calls


@pytest.mark.parametrize("change,msg", [
    ({"points": []}, "至少要写一条"),
    ({"points": [{"key": "", "text": "好用"}]}, "缺重点词"),
    ({"points": [{"key": "这个重点词实在太长了", "text": ""}]}, "太长"),
    ({"points": [{"key": str(i), "text": ""} for i in range(4)]}, "最多 3 条"),
    ({"price": "面议"}, "填数字"),
    ({"price": ""}, "填数字"),
    ({"note": "全网最低价"}, "广告法"),
])
def test_bad_cards_are_refused(change, msg):
    with pytest.raises(OfferCardError, match=msg):
        offer_card.validate({**CARD, **change})


def test_price_is_normalised_and_separators_cannot_break_the_template():
    ok = offer_card.validate({**CARD, "price": "￥59.90元", "points": [{"key": "a|b", "text": "一\n二"}]})
    assert ok["price"] == "59.90" and ok["points"] == [{"key": "a/b", "text": "一 二"}]


@pytest.mark.asyncio
async def test_drafts_never_state_numbers_the_seller_did_not_give(monkeypatch):
    monkeypatch.delenv("WEB_FAKE_PIPELINE", raising=False)

    async def llm(system, user, temperature=0.4):
        return ('{"name": "榨汁杯", "points": [{"key": "6 叶刀头", "text": "打得更细"},'
                '{"key": "500ml", "text": "一杯刚好"}, {"key": "无线充电", "text": "走到哪喝到哪"}]}')

    monkeypatch.setattr(offer_card, "call_deepseek", llm)
    got = await offer_card.draft_points("便携榨汁杯", "无线充电，6 叶刀头")
    assert [p["key"] for p in got["points"]] == ["6 叶刀头", "无线充电"]


@needs_ffmpeg
@pytest.mark.parametrize("sound", [True, False])
def test_join_keeps_the_videos_size_and_adds_sound(tmp_path, sound):
    out = tmp_path / "out.mp4"
    sec = offer_card.join(_clip(tmp_path / "a.mp4", 2, "720x1280", "blue", sound), _clip(tmp_path / "b.mp4", 5), out)
    info = offer_card._probe(out)
    assert (info["w"], info["h"], info["audio"]) == (720, 1280, True)
    assert sec == pytest.approx(6.6, abs=0.1) and info["sec"] == pytest.approx(sec, abs=0.1)


@needs_ffmpeg
@pytest.mark.asyncio
async def test_card_from_creation_to_change_and_removal(client, monkeypatch, renderer):  # noqa: F811
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    kit = (await client.post(f"{BASE}/brand-kits", json={"name": "满杯"})).json()
    await client.post(f"{BASE}/brand-kits/{kit['id']}/logo", json={"data_base64": LOGO})
    made = await client.post(f"{BASE}/jobs", json={**_product(), "budget_cny": 8, "brand_kit_id": kit["id"], "offer_card": CARD})
    assert made.status_code == 201, made.text
    url = f"{BASE}/jobs/{made.json()['job_id']}"
    job_id = made.json()["job_id"]
    await _wait(job_id)

    done = (await client.get(url)).json()
    assert done["status"] == "done" and done["progress"]["stages"][-1] == {
        "key": "offer_card", "label": "渲染价格卡", "done": True, "detail": ""}
    assert done["offer_card"]["status"] == "done" and done["offer_card"]["applied"]
    assert renderer[0]["card"]["price"] == "199" and renderer[0]["name"] == "榨汁杯"
    assert done["branded"]["kit_id"] == kit["id"]
    original = (await client.get(done["original_video_url"])).content
    with_card = (await client.get(done["video_url"])).content
    length = done["duration_sec"]
    assert with_card != original

    # a failed change keeps the finished video and says why
    async def change(card):
        resp = await client.post(f"{url}/offer-card", json={"offer_card": card})
        assert resp.status_code == 200, resp.text
        assert resp.json()["offer_card"]["status"] == "rendering"
        busy = await client.post(f"{url}/offer-card", json={"offer_card": None})
        assert busy.status_code == 409
        await asyncio.wait_for(web_jobs._CARD_TASKS[job_id], 60)
        return (await client.get(url)).json()

    failed = await change({**CARD, "price": "404"})
    assert failed["status"] == "done" and failed["offer_card"]["status"] == "failed" and failed["offer_card"]["applied"]
    assert (await client.get(failed["video_url"])).content == with_card

    changed = await change({**CARD, "price": "159"})
    assert changed["offer_card"]["status"] == "done" and changed["branded"] and changed["duration_sec"] == length
    assert len(list(web_jobs.job_dir(job_id).glob("final_card_*.mp4"))) == 1

    gone = (await client.post(f"{url}/offer-card", json={"offer_card": None})).json()
    assert gone["offer_card"] is None and gone["branded"] and gone["duration_sec"] < length
    plain = (await client.post(f"{url}/brand", json={"brand_kit_id": None})).json()
    assert plain["original_video_url"] == "" and (await client.get(plain["video_url"])).content == original


@needs_ffmpeg
@pytest.mark.asyncio
async def test_a_failed_card_still_delivers_the_video(client, monkeypatch, renderer):  # noqa: F811
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    job_id = (await client.post(f"{BASE}/jobs", json={**_product(), "budget_cny": 8, "offer_card": {**CARD, "price": "404"}})).json()["job_id"]
    await _wait(job_id)
    detail = (await client.get(f"{BASE}/jobs/{job_id}")).json()
    assert detail["status"] == "done" and detail["video_url"] and detail["duration_sec"] == 2.0
    assert all(s["key"] != "offer_card" for s in detail["progress"]["stages"])
    assert detail["offer_card"]["status"] == "failed" and not detail["offer_card"]["applied"]
    assert detail["offer_card"]["error"] == "渲染失败，请重试"


@pytest.mark.asyncio
async def test_a_server_that_cannot_render_says_so_before_charging(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(offer_card, "unavailable_reason", lambda: "价格卡需要服务器装有 Chrome")
    assert (await client.get(f"{BASE}/options")).json()["offer_card"]["unavailable"]
    resp = await client.post(f"{BASE}/jobs", json={**_product(), "offer_card": CARD})
    assert resp.status_code == 400 and "Chrome" in resp.json()["detail"]
    assert (await client.get(f"{BASE}/jobs")).json()["jobs"] == []


def test_a_render_lost_to_a_restart_can_be_retried(env):  # noqa: F811
    from tests.test_ecom_web import _create

    job_id = _create(env)
    web_jobs._update_state(job_id, status="done", offer_card={"spec": CARD, "status": "rendering"})
    card = web_jobs.get_job(job_id)["offer_card"]
    assert card["status"] == "failed" and "中断" in card["error"]


def test_the_docker_images_browser_setting_is_used(tmp_path, monkeypatch):
    chosen = tmp_path / "chromium-headless-shell"
    monkeypatch.setenv("HYPERFRAMES_BROWSER_PATH", str(chosen))
    assert offer_card._chrome() is None  # a wrong path must not fall back to another browser
    chosen.write_bytes(b"")
    assert offer_card._chrome() == str(chosen)


def test_docker_image_carries_what_the_card_needs():
    root = offer_card.MOTION_DIR.parent
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    assert "chromium-headless-shell" in dockerfile
    assert "COPY --from=motion /motion/node_modules ./motion/node_modules" in dockerfile
    ignored = (root / ".dockerignore").read_text(encoding="utf-8").split()
    assert "**/node_modules/" in ignored  # the host's own packages (another OS) must not overwrite them
