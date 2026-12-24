"""Round 2: provider choice, flexible durations, multi-reference images, candidates,
cost estimate / budget, native ambience and the character asset library — all on the fake pipeline."""
from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path

import httpx
import pytest

from config.settings import get_settings
from layers.L2_creative.schemas import get_shot_narration_char_limit
from layers.L4_audio import visual_planner
from services.characters import assets as char_assets
from services.generation import cost as gen_cost
from tests.test_web_api import web_env  # noqa: F401 - pytest fixture

PNG_1PX = base64.b64encode(
    bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201a5f2d5fa0000000049454e44ae426082"
    )
).decode()


# ── pure units ──────────────────────────────────────────────────────────────


def test_planner_keeps_5_10_for_legacy_and_flexes_for_new_models():
    clips = [{"clip_no": 1, "narration_segment": "一" * 30}, {"clip_no": 2, "narration_segment": "一" * 60}]
    legacy = visual_planner.plan_clip_durations(clips)
    assert [p.target_video_sec for p in legacy] == [5, 10]
    same = visual_planner.plan_clip_durations(clips, allowed_durations=(5, 10))
    assert [p.target_video_sec for p in same] == [5, 10]
    flex = visual_planner.plan_clip_durations(clips, allowed_durations=tuple(range(3, 16)))
    # 30 chars / 7.5 = 4.0s (+0.4 pad) → 5 ; 60 chars → 8.0s + 0.4 → 9
    assert [p.target_video_sec for p in flex] == [5, 9]
    too_long = visual_planner.plan_clip_durations(
        [{"clip_no": 1, "narration_segment": "一" * 200}], allowed_durations=tuple(range(3, 16))
    )
    assert too_long[0].target_video_sec == 15 and too_long[0].is_fallback


def test_shot_char_limit_is_unchanged_for_5_10_and_linear_otherwise():
    assert get_shot_narration_char_limit(5) == 40
    assert get_shot_narration_char_limit(10) == 82
    assert get_shot_narration_char_limit(7) == 57
    assert get_shot_narration_char_limit(15) == 123


def test_cost_estimate_counts_candidates_and_budget(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "first_frame_candidates", 1)
    monkeypatch.setattr(cfg, "video_candidates", 1)
    one = gen_cost.estimate_clip_cost("kling4_flash", 6, narration_chars=40)
    monkeypatch.setattr(cfg, "first_frame_candidates", 3)
    three = gen_cost.estimate_clip_cost("kling4_flash", 6, narration_chars=40)
    assert round(three.total - one.total, 2) == round(2 * cfg.image_cost_cny, 2)
    assert one.video == round(cfg.kling40_flash_cny_per_sec * 6, 2)  # 国内站人民币价

    # legacy provider is priced at the official 2.5 Turbo list price ($0.042/s at 720p)
    monkeypatch.setattr(cfg, "first_frame_candidates", 1)
    legacy = gen_cost.estimate_clip_cost("kling", 5, narration_chars=20)
    assert legacy.video == round(0.042 * cfg.usd_cny_rate * 5, 2)

    monkeypatch.setattr(cfg, "project_budget_cny", 1.0)
    with pytest.raises(gen_cost.BudgetExceeded):
        gen_cost.check_budget(0.6, spent=0.5)
    gen_cost.check_budget(0.4, spent=0.5)
    monkeypatch.setattr(cfg, "project_budget_cny", 0.0)
    gen_cost.check_budget(999)


def test_reference_order_prefers_distinct_views_front_first(tmp_path):
    files = {}
    for name in ("a", "b", "c", "d"):
        f = tmp_path / f"{name}.png"
        f.write_bytes(b"x")
        files[name] = str(f)
    assets = [
        {"id": "1", "view": "side", "path": files["a"], "enabled": True},
        {"id": "2", "view": "front", "path": files["b"], "enabled": True},
        {"id": "3", "view": "front", "path": files["c"], "enabled": True},
        {"id": "4", "view": "back", "path": files["d"], "enabled": False},
        {"id": "5", "view": "half_body", "path": str(tmp_path / "missing.png"), "enabled": True},
    ]
    picked = char_assets.order_for_shot(assets, 3)
    assert [a["id"] for a in picked] == ["2", "1", "3"]
    assert char_assets.order_for_shot(assets, 1)[0]["id"] == "2"


def _mean_db(path: Path, start: float, filt: str) -> float:
    out = subprocess.run(
        ["ffmpeg", "-nostats", "-ss", str(start), "-t", "0.5", "-i", str(path), "-vn", "-af", f"{filt},volumedetect", "-f", "null", "-"],
        capture_output=True, text=True,
    ).stderr
    for line in out.splitlines():
        if "mean_volume" in line:
            return float(line.split("mean_volume:")[1].split("dB")[0])
    raise AssertionError(out[-400:])


@pytest.mark.asyncio
async def test_native_ambience_is_kept_quietly_and_ducked_under_voice(tmp_path):
    from layers.L4_audio import mixer

    video = tmp_path / "v.mp4"
    voice = tmp_path / "voice.wav"
    # video carries a 200 Hz "ambience" tone; voice is 1 kHz for 0-2s and 5-7s only
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=7",
                    "-f", "lavfi", "-i", "sine=f=200:d=7", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(video)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "aevalsrc='0.3*sin(2*PI*1000*t)*(lt(t,2)+gte(t,5))':s=44100:d=7", str(voice)], check=True)
    dropped = tmp_path / "dropped.mp4"
    kept = tmp_path / "kept.mp4"
    await mixer.mix_simple(video_path=video, output_path=dropped, voiceover_path=voice)
    await mixer.mix_simple(video_path=video, output_path=kept, voiceover_path=voice, keep_original_audio=True, original_volume=0.35)

    amb = "lowpass=f=300,lowpass=f=300"
    assert _mean_db(dropped, 3.0, amb) < -60  # default: native audio removed
    during_voice = _mean_db(kept, 0.8, amb)
    in_gap = _mean_db(kept, 3.0, amb)
    assert in_gap > -45
    assert in_gap - during_voice >= 6  # ambience ducked while the narrator speaks


# ── web + orchestrator on the fake pipeline ─────────────────────────────────


async def _create_and_select(client: httpx.AsyncClient, **extra) -> dict:
    resp = await client.post("/api/v1/web/projects", json={"theme": "为什么越自律越焦虑", "mode": "vertical", **extra})
    assert resp.status_code == 201, resp.text
    pid = resp.json()["id"]
    sel = await client.post(f"/api/v1/web/projects/{pid}/plans/1/select")
    assert sel.status_code == 200, sel.text
    return sel.json()


@pytest.mark.asyncio
async def test_project_with_kling4_flash_uses_flexible_durations_refs_and_reports_cost(web_env, monkeypatch):
    client: httpx.AsyncClient = web_env["client"]
    monkeypatch.setattr(get_settings(), "first_frame_candidates", 2)

    bad = await client.post("/api/v1/web/projects", json={"theme": "x", "video_provider": "nope"})
    assert bad.status_code == 400

    detail = await _create_and_select(client, video_provider="kling4_flash", character="su_wan")
    pid = detail["id"]
    assert detail["video"]["name"] == "kling4_flash"
    assert detail["video"]["min_duration"] == 3 and detail["video"]["max_duration"] == 20
    assert detail["video"]["ref_images"] == 2  # su_wan front + side from characters.yaml

    # 7s is invalid for the legacy model but fine here; limit follows the duration
    edit = await client.patch(
        f"/api/v1/web/projects/{pid}/shots/0",
        json={"narration": "七秒镜头的旁白可以比五秒多一些字数", "duration_sec": 7},
    )
    assert edit.status_code == 200, edit.text
    shot0 = edit.json()["project"]["shots"][0]
    assert shot0["duration_sec"] == 7 and shot0["narration_limit"] == 57
    too_long = await client.patch(f"/api/v1/web/projects/{pid}/shots/0", json={"duration_sec": 25})
    assert too_long.status_code == 400 and "3–20" in too_long.json()["detail"]

    est = (await client.get(f"/api/v1/web/projects/{pid}/estimate")).json()
    assert est["provider"] == "kling4_flash" and len(est["clips"]) == 2
    assert est["clips"][0]["duration_sec"] == 7
    assert est["clips"][0]["first_frames"] == round(2 * get_settings().image_cost_cny, 2)

    assert (await client.post(f"/api/v1/web/projects/{pid}/generate")).status_code == 202
    for i in range(2):
        r = await client.post(f"/api/v1/web/projects/{pid}/clips/{i}/review", json={"action": "continue"})
        assert r.status_code == 202
    final = (await client.get(f"/api/v1/web/projects/{pid}")).json()
    assert final["status"] == "completed"
    qr = final["final_video"]["quality_report"]
    providers = qr["metrics"]["clip_providers"]
    assert providers["clip_1"]["provider"] == "kling4_flash"
    assert providers["clip_1"]["duration_sec"] == 7.0
    assert providers["clip_1"]["ref_images"] == 2 and providers["clip_1"]["native_audio"] is True
    cands = qr["metrics"]["first_frame_candidates"]["clip_1"]
    assert len(cands) == 2 and sum(1 for c in cands if c["picked"]) == 1
    assert final["cost"]["spent_cny"] > 0


@pytest.mark.asyncio
async def test_budget_blocks_generation_before_any_spend(web_env, monkeypatch):
    client: httpx.AsyncClient = web_env["client"]
    detail = await _create_and_select(client, video_provider="kling3")
    monkeypatch.setattr(get_settings(), "project_budget_cny", 0.5)
    resp = await client.post(f"/api/v1/web/projects/{detail['id']}/generate")
    assert resp.status_code == 400 and "超过项目预算" in resp.json()["detail"]
    after = (await client.get(f"/api/v1/web/projects/{detail['id']}")).json()
    assert after["cost"]["over_budget"] is True and after["status"] == "storyboard_ready"


@pytest.mark.asyncio
async def test_legacy_provider_keeps_5_10_durations(web_env, monkeypatch):
    from config.settings import get_settings

    monkeypatch.setattr(get_settings(), "visual_video_provider", "kling")  # the default is now Kling 4.0 Flash
    client: httpx.AsyncClient = web_env["client"]
    detail = await _create_and_select(client)
    assert detail["video"]["name"] == "kling"
    assert {s["duration_sec"] for s in detail["shots"]} <= {5, 10}
    bad = await client.patch(f"/api/v1/web/projects/{detail['id']}/shots/0", json={"duration_sec": 7})
    assert bad.status_code == 400 and "5 秒或 10 秒" in bad.json()["detail"]


@pytest.mark.asyncio
async def test_character_library_upload_toggle_and_serve(web_env):
    client: httpx.AsyncClient = web_env["client"]
    lib = (await client.get("/api/v1/web/characters")).json()
    su = next(c for c in lib["characters"] if c["key"] == "su_wan")
    assert {a["view"] for a in su["assets"]} >= {"front", "side"}
    assert all("path" not in a for a in su["assets"])  # no server paths leak
    assert su["builtin"] is True

    # examples are read-only: copy first, then add pictures to the copy
    ro = await client.post("/api/v1/web/characters/su_wan/assets", json={"view": "back", "filename": "b.png", "data_base64": PNG_1PX})
    assert ro.status_code == 400 and "复制" in ro.json()["detail"]
    key = (await client.post("/api/v1/web/characters/su_wan/copy")).json()["key"]

    bad = await client.post(f"/api/v1/web/characters/{key}/assets", json={"view": "back", "filename": "x.gif", "data_base64": PNG_1PX})
    assert bad.status_code == 400
    up = await client.post(f"/api/v1/web/characters/{key}/assets", json={"view": "back", "filename": "b.png", "data_base64": PNG_1PX})
    assert up.status_code == 201, up.text
    asset = up.json()
    img = await client.get(asset["url"])
    assert img.status_code == 200 and img.content.startswith(b"\x89PNG")
    small = await client.get(asset["url"] + "?thumb=1")
    assert small.status_code == 200 and small.headers["content-type"] == "image/jpeg"

    off = await client.patch(f"/api/v1/web/character-assets/{asset['id']}", json={"enabled": False})
    assert off.status_code == 200 and off.json()["enabled"] is False
    assert (await client.get("/api/v1/web/character-assets/..%2Fetc/file")).status_code in (400, 404)
    assert (await client.get("/api/v1/web/characters/su_wan/candidates/..%2F..%2Fsecret.png")).status_code in (400, 404)

    quote = await client.post(f"/api/v1/web/characters/{key}/turnaround", json={"views": ["front", "side"]})
    assert quote.status_code == 200 and quote.json()["confirm_required"] is True
    assert quote.json()["estimated_cost_cny"] == round(2 * get_settings().image_cost_cny, 2)
    assert json.dumps(lib, ensure_ascii=False).count(str(web_env["output_dir"])) == 0


@pytest.mark.anyio
async def test_generate_clip_first_frame_and_video_candidates_pick_best(tmp_path, monkeypatch):
    import layers.L3_visual.image_to_video as pipeline
    from layers.L2_creative.style_engine import get_template
    from layers.L3_visual import validators
    from layers.L3_visual.providers.base import ImageResult, VideoResult

    cfg = get_settings()
    monkeypatch.setattr(cfg, "first_frame_candidates", 3)
    monkeypatch.setattr(cfg, "video_candidates", 2)
    images: list[str] = []
    videos: list[str] = []

    async def fake_generate_image(**kw):
        images.append(kw["output_path"])
        Path(kw["output_path"]).write_bytes(f"img{len(images)}".encode())
        return ImageResult(url="", local_path=kw["output_path"], model="fake")

    async def fake_image_to_video(**kw):
        videos.append(kw["output_path"])
        color = "red" if len(videos) == 1 else "blue"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=64x64:d=1",
                        "-pix_fmt", "yuv420p", kw["output_path"]], check=True)
        return VideoResult(url="", local_path=kw["output_path"], model="fake", provider="t", cost_cny=1.0)

    def fake_score(path, prompt, ref=None):
        p = str(path)
        if p.endswith("_cand2.png"):
            s = 0.9  # second first-frame candidate wins
        elif p.endswith("_v2_mid.png"):
            s = 0.8  # second video candidate wins
        else:
            s = 0.3
        return validators.ValidationScore(image_path=p, composite_score=s)

    monkeypatch.setattr(pipeline, "generate_image", fake_generate_image)
    monkeypatch.setattr(pipeline, "image_to_video", fake_image_to_video)
    monkeypatch.setattr(pipeline, "inspect_text_artifacts", lambda path: type("R", (), {"has_artifacts": False, "reason": ""})())
    monkeypatch.setattr(pipeline, "_inspect_video_text_artifacts", lambda path: None)
    monkeypatch.setattr(validators, "composite_score", fake_score)

    out = tmp_path / "clip_01.mp4"
    res = await pipeline.generate_clip(
        image_prompt="a quiet library", kling_prompt="slow push in", output_path=str(out),
        style=get_template("hot_news_commentary"), clip_no=1,
    )
    assert len(images) == 3
    picked = [c for c in res.first_frame_candidates if c["picked"]]
    assert len(picked) == 1 and picked[0]["path"].endswith("_cand2.png")
    assert (tmp_path / "clip_01_first_frame.png").read_bytes() == b"img2"
    assert len(videos) == 2 and len(res.video_candidates) == 2
    assert res.video_candidates[1]["picked"] is True
    assert res.cost_cny == 2.0  # both video candidates are paid for
    assert res.extra_attempts >= 2


@pytest.mark.asyncio
async def test_turnaround_confirm_and_adopt_on_fake_pipeline(web_env):
    client: httpx.AsyncClient = web_env["client"]
    key = (await client.post("/api/v1/web/characters/lin_yue/copy")).json()["key"]
    gen = await client.post(f"/api/v1/web/characters/{key}/turnaround", json={"views": ["front", "side"], "confirm": True})
    assert gen.status_code == 200, gen.text
    cands = gen.json()["candidates"]
    assert [c["view"] for c in cands] == ["front", "side"] and all(c["candidate"] for c in cands)
    img = await client.get(cands[0]["url"])
    assert img.status_code == 200
    adopted = await client.post(
        f"/api/v1/web/characters/{key}/candidates/adopt", json={"candidate": cands[1]["candidate"], "view": "side"}
    )
    assert adopted.status_code == 201 and adopted.json()["source"] == "generated"
    lib = (await client.get("/api/v1/web/characters")).json()
    lin = next(c for c in lib["characters"] if c["key"] == key)
    assert any(a["source"] == "generated" for a in lin["assets"])
