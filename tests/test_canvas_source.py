"""7c.1 evidence and source writer races, using local synthetic media only."""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from PIL import Image, ImageDraw

from config.settings import get_settings
from services.ecom import branding, offer_card, web_jobs
from services.merchant.canvas_source import inspect_job, inspect_mp4, recheck, source_lock

JOB = "web-20261231-012345-0123ab"
WS = "shop-cup"


def _ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1",
                    *map(str, args)], check=True, timeout=45)


def _save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")


def make_job(output_dir, job_id=JOB, ws=WS, *, width=180):
    """Three encoded shots, real freeze frame, 400-ms dissolve and silent two-second brand tail."""
    base = Path(output_dir) / "ecommerce" / job_id
    base.mkdir(exist_ok=False, parents=True)
    (base / "post").mkdir()
    (base / "offer_card").mkdir()
    height = width * 16 // 9
    size = f"{width}x{height}"
    rows, timing = [], []
    for i, (start, raw, length, voice, hue, label) in enumerate([
        (0, 3, 3, 2.8, "#175588", "杯身"), (3, 3, 4, 3.8, "#02836b", "冲泡"),
        (7, 4, 3.4, 2.2, "#aa6247", "到店"),
    ]):
        sid = f"S{i+1}"
        pic = Image.new("RGB", (width, height), hue)
        draw = ImageDraw.Draw(pic)
        draw.text((12, 16), sid, fill="white", font=branding._font(width // 6))
        pic.save(base / (sid + ".png"))
        pic.save(base / "post" / f"overlay{i:02}.png")
        clip, audio = base / (sid + ".mp4"), base / (sid + ".wav")
        _ff("-loop", 1, "-framerate", 30, "-i", base / (sid + ".png"), "-vf",
            "drawbox=x=0:y=ih*0.45:w=iw:h=ih*0.1:t=fill:color=white,fade=in:d=1",
            "-t", raw, "-an", "-pix_fmt", "yuv420p", "-c:v", "libx264", clip)
        _ff("-i", clip, "-vf", "tpad=stop_mode=clone:stop_duration=1", "-t", length,
            "-an", "-pix_fmt", "yuv420p", "-c:v", "libx264", base / "post" / f"part{i:02}.mp4")
        _ff("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000", "-t", voice, audio)
        rows.append(dict(index=i, type="hero", role=label, narration="蓝杯" + label, onscreen_text=sid,
                         audio_path=audio.name, clip_path=clip.name, frame_path=sid + ".png",
                         word_timestamps=[dict(word="蓝杯", start_ms=50, end_ms=500)],
                         audio_duration_ms=int(voice * 1000)))
        timing.append(dict(shot=i, start=start, duration=length))
    Image.open(base / "S1.png").save(base / "cover.jpg")
    _ff("-i", base / "post/part00.mp4", "-i", base / "post/part01.mp4", "-i", base / "post/part02.mp4",
        "-i", base / "S1.wav", "-i", base / "S2.wav", "-i", base / "S3.wav", "-filter_complex",
        "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v];[3:a]apad=whole_dur=3[a];[4:a]apad=whole_dur=4[b];"
        "[5:a]apad=whole_dur=3.4[c];[a][b][c]concat=n=3:v=0:a=1[s]", "-map", "[v]", "-map", "[s]",
        "-c:v", "libx264", "-c:a", "aac", base / "final.mp4")
    card = Image.new("RGB", (width, height), "#d69724")
    ImageDraw.Draw(card).text((width // 6, height // 3), "19.90", fill="white", font=branding._font(width // 5))
    card.save(base / "offer_card/card.png")
    _ff("-loop", 1, "-framerate", 30, "-i", base / "offer_card/card.png", "-s", size, "-t", 5,
        "-an", "-pix_fmt", "yuv420p", "-c:v", "libx264", base / "offer_card/card.mp4")
    seconds = offer_card.join(base / "final.mp4", base / "offer_card/card.mp4", base / "final_card_test.mp4")
    kit = dict(name="CUP", end_card=True, end_card_sec=2, color="#25425e", slogan="CUP")
    branding.brand_video(str(base / "final_card_test.mp4"), kit, base / "final_branded.mp4")
    branding.brand_cover(str(base / "cover.jpg"), kit, base / "cover_branded.jpg")
    result = dict(video="final.mp4", duration_sec=10.4, timeline=timing, cover="cover.jpg")
    _save(base / "manifest.json", dict(result=result, script={"shots": rows}, voice="tone", voice_speed=1.0))
    _save(base / "report.json", dict(job_id=job_id, **result))
    _save(base / "web_job.json", dict(
        job_id=job_id, workspace_id=ws, source="web", status="done", image_paths=["S1.png"],
        spec=dict(title="桂花拿铁", details="离线计时样本", price="19.90", cta="欢迎到店"),
        offer_card=dict(status="done", video="final_card_test.mp4", duration_sec=seconds,
                        spec=dict(price="19.90", note="到店价", cta="欢迎到店")),
        branded=dict(video="final_branded.mp4", cover="cover_branded.jpg", base_variant="card",
                     kit_id="b_0123456789", kit_name=kit["name"], config=kit, has_logo=False)))
    return base


@pytest.fixture(scope="module")
def seed(tmp_path_factory):
    return make_job(tmp_path_factory.mktemp("synth-ecom"))


@pytest.fixture
def job(seed, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    return shutil.copytree(seed, tmp_path / "ecommerce" / JOB)


def _digest_tree(folder):
    return {p.relative_to(folder): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in folder.rglob("*") if p.is_file()}


def _check(code, call, *args):
    with pytest.raises(HTTPException) as error:
        call(*args)
    assert error.value.status_code == code


def test_exact_three_versions_and_media_clock(job):
    before = _digest_tree(job)
    plans = [inspect_job(WS, JOB, variant) for variant in ("original", "card", "branded")]
    assert _digest_tree(job) == before
    assert len({p.snapshot["fingerprint"] for p in plans}) == 3
    for p, ms, name in zip(plans, (10400, 15000, 17000), ("final.mp4", "final_card_test.mp4", "final_branded.mp4")):
        s = p.snapshot
        assert p.files["final"] == job / name and p.hashes["final"] == before[Path(name)][1]
        assert set(p.files) == set(p.hashes) == set(s["dependencies"])
        assert s["duration_ms"] == ms and s["mode"] == "shots" and s["has_audio"]
        assert s["pixel_format"] == "yuv420p"
        assert s["job_id"] == JOB == s["charge_ref"]["ref_id"]
        assert s["brand"] is None if ms < 17000 else s["brand"]["kit_name"] == "CUP"
        assert s["has_card"] == (ms >= 15000)
        assert [(x["shot_id"], x["index"]) for x in s["shots"]] == [("S1", 0), ("S2", 1), ("S3", 2)]
        assert all(not x["missing"] for x in s["shots"])
        assert s["shots"][1]["freeze_ms"] == 1000 and s["shots"][2]["trim_ms"] == 600
        assert s["shots"][2]["audio_duration_ms"] == 2200
        assert s["shots"][0]["word_timestamps"][0]["word"] == "蓝杯"
        assert s["voice"] == "tone" and s["speed"] == 1
        assert str(job) not in json.dumps(s)
    timeline = plans[-1].snapshot["timeline"]
    assert [(r["kind"], r["start_ms"], r["end_ms"], r.get("shot_id")) for r in timeline] == [
        ("shot", 0, 3000, "S1"), ("shot", 3000, 6000, "S2"), ("freeze", 6000, 7000, "S2"),
        ("shot", 7000, 10000, "S3"), ("mixed", 10000, 10400, "S3"),
        ("card", 10400, 15000, None), ("brand", 15000, 17000, None),
    ]


def test_inspection_hashes_all_artifacts_and_brand_config(job):
    def probe():
        return inspect_job(WS, JOB, "branded").snapshot["fingerprint"]

    with source_lock(JOB):
        entries = [probe()]
        assert probe() == entries[0]
        Image.new("RGB", (24, 24), "#abc").save(job / "S1.png")
        entries.append(probe())
        Image.new("RGB", (24, 24), "#754").save(job / "cover_branded.jpg")
        entries.append(probe())
        meta = json.loads((job / "web_job.json").read_text())
        meta["branded"]["config"]["color"] = "#fba"
        _save(job / "web_job.json", meta)
        entries.append(probe())
        shutil.copyfile(job / "S3.wav", job / "S2.wav")
        entries.append(probe())
    assert len(set(entries)) == len(entries)


@pytest.mark.parametrize("fields,code", [
    ({"source": "cli"}, 404), ({"workspace_id": None}, 404), ({"workspace_id": "other"}, 404),
    ({"job_id": JOB[:16]}, 404), ({"status": "running"}, 409), ({"status": "queued"}, 409),
    ({"offer_card": {"status": "rendering"}}, 409), ({"brand_pending": True}, 409),
])
def test_ownership_and_activity_disallow_import(job, fields, code):
    _save(job / "web_job.json", dict(json.loads((job / "web_job.json").read_text()), **fields))
    _check(code, inspect_job, WS, JOB, "original")


def test_must_not_fall_back_or_guess(job):
    (job / "final_branded.mp4").unlink()
    _check(409, inspect_job, WS, JOB, "branded")
    (job / "final_card_test.mp4").unlink()
    _check(409, inspect_job, WS, JOB, "card")
    _check(404, inspect_job, WS, "../" + JOB, "original")
    _check(422, inspect_job, WS, JOB, "current")
    _save(job / "manifest.json", {})
    s = inspect_job(WS, JOB, "original").snapshot
    assert s["mode"] == "whole" and not s["shots"] and s["timeline"][0]["kind"] == "unknown"
    (job / "web_job.json").unlink()
    _check(404, inspect_job, WS, JOB, "original")


def test_invalid_metadata_and_mismatched_timing(job):
    _save(job / "report.json", dict(job_id="foreign", video="final.mp4"))
    _check(409, inspect_job, WS, JOB, "original")
    manifest = json.loads((job / "manifest.json").read_text())
    timing = manifest["result"]["timeline"]
    timing[1]["shot"] = 4
    _save(job / "report.json", dict(job_id=JOB, video="final.mp4", timeline=timing))
    assert inspect_job(WS, JOB, "original").snapshot["mode"] == "whole"
    (job / "manifest.json").write_bytes(b"{")
    _check(409, inspect_job, WS, JOB, "original")


def test_missing_items_only_block_corresponding_tracks(job):
    (job / "S2.wav").unlink()
    (job / "S3.mp4").write_bytes(b"bad video")
    (job / "S3.png").unlink()
    s = inspect_job(WS, JOB, "original").snapshot
    first, second, third = s["shots"]
    assert not first["missing"] and first["clip"] == "S1.clip"
    assert second["missing"] == ["audio"] and second["audio"] is None and second["audio_duration_ms"] is None
    assert set(third["missing"]) == {"clip", "frame"} and third["audio"] == "S3.audio"
    assert third["freeze_ms"] is None and third["estimated"]
    assert all("缺失" in w or "估算" in w for w in s["warnings"])


def test_no_cross_job_links(job):
    other = job.parent / "other"
    other.mkdir()
    (job / "final.mp4").rename(other / "final.mp4")
    (job / "final.mp4").symlink_to(other / "final.mp4")
    _check(409, inspect_job, WS, JOB, "original")
    (job / "final.mp4").unlink()
    (job / "final.mp4").hardlink_to(other / "final.mp4")
    _check(409, inspect_job, WS, JOB, "original")
    _save(job / "report.json", dict(video=str(other / "final.mp4")))
    _check(409, inspect_job, WS, JOB, "original")


def test_vfr_upload_and_web_job_keep_real_time_without_inventing_frames(job):
    f = job / "timeline.without-extension"
    _ff("-f", "lavfi", "-i", "color=red:s=64x96:d=1:r=30", "-vf", "setpts=if(lt(N\\,15)\\,N\\,2*N-15)",
        "-fps_mode", "vfr", "-c:v", "libx264", "-f", "mp4", f)
    p = inspect_mp4(f)
    assert p.snapshot["mode"] == "whole" and not p.snapshot["shots"]
    assert p.snapshot["variable_timing"] and not p.snapshot["has_audio"]
    assert p.snapshot["timeline"][-1]["end_ms"] == p.snapshot["duration_ms"] > 1400
    assert p.snapshot["variant"] == "upload" and p.snapshot["charge_ref"] is None
    shutil.copyfile(f, job / "S2.mp4")
    shot = inspect_job(WS, JOB, "original").snapshot["shots"][1]
    assert shot["variable_timing"] and shot["estimated"]
    assert shot["freeze_ms"] is None and shot["trim_ms"] is None
    f.replace(job / "final.mp4")
    s = inspect_job(WS, JOB, "original").snapshot
    assert s["mode"] == "whole" and s["variable_timing"]
    _check(422, inspect_mp4, job / "S2.png")
    disguised = job / "movie.mp4"
    _ff("-i", job / "S1.mp4", "-c", "copy", "-f", "mov", disguised)
    _check(422, inspect_mp4, disguised)


@pytest.mark.asyncio
async def test_writer_lock_spans_background_render_and_cancellation(job, monkeypatch):
    ready = asyncio.Event()

    async def stalled(_):
        ready.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(web_jobs, "_run_card", stalled)
    monkeypatch.setattr(web_jobs, "_CARD_TASKS", {})
    with source_lock(JOB):
        with source_lock(JOB):
            for op in [web_jobs.set_offer_card(JOB, None), web_jobs.apply_brand(JOB, None)]:
                with pytest.raises(HTTPException) as err:
                    await op
                assert err.value.status_code == 409
            _check(409, web_jobs.resume_job, JOB)
    await web_jobs.set_offer_card(JOB, {"price": "22"})
    await asyncio.wait_for(ready.wait(), 2)
    with pytest.raises(HTTPException) as err:
        with source_lock(JOB):
            pytest.fail("reader acquired a writer's lock")
    assert err.value.status_code == 409
    worker = web_jobs._CARD_TASKS[JOB]
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await worker
    with source_lock(JOB):
        pass


def test_directory_lock_survives_atomic_state_replacement_across_processes(job):
    child = """
import sys
from pathlib import Path
from fastapi import HTTPException
from services.ecom.web_jobs import job_lock
from config.settings import get_settings
get_settings().output_dir = Path(sys.argv[1])
try:
    with job_lock(sys.argv[2], write=True):
        print("acquired")
except HTTPException as e:
    print(e.status_code)
"""

    def other_process():
        output = subprocess.check_output([sys.executable, "-c", child, str(job.parent.parent), JOB],
                                         text=True, timeout=30)
        return output.strip().splitlines()[-1]

    with source_lock(JOB):
        (job / "new.json").write_bytes((job / "web_job.json").read_bytes())
        (job / "new.json").replace(job / "web_job.json")
        assert other_process() == "409"
    assert other_process() == "acquired"


def test_legacy_444_is_preserved_for_web_only(job):
    old = job / "old.mp4"
    _ff("-i", job / "final_card_test.mp4", "-pix_fmt", "yuv444p", "-c:v", "libx264", "-c:a", "copy", old)
    path = job / "final_card_test.mp4"
    old.replace(path)
    before = _digest_tree(job)
    plan = inspect_job(WS, JOB, "card")
    assert plan.snapshot["pixel_format"] == "yuv444p"
    assert any("4:4:4" in w and "不转码" in w for w in plan.snapshot["warnings"])
    assert plan.hashes["final"] == before[Path(path.name)][1]
    assert before == _digest_tree(job)
    _check(422, inspect_mp4, path)
    from services.merchant import footage
    _check(422, footage.inspect_clip, path, plan.hashes["final"])


@pytest.mark.asyncio
async def test_cli_and_web_cannot_claim_each_others_workspace(job):
    from pipeline.ecommerce_video.models import ProductInput
    from pipeline.ecommerce_video.runner import run_ecom_video

    before = _digest_tree(job)
    product = ProductInput(title="离线", details="离线", image_paths=[str(job / "S1.png")])
    with pytest.raises(ValueError, match="工作台续跑"):
        await run_ecom_video(product, job_id=JOB)
    assert before == _digest_tree(job)
    (job / "web_job.json").unlink()
    with pytest.raises(FileExistsError):
        web_jobs.create_job(web_jobs.EcomJobSpec("商品", "离线"), [], job_id=JOB)
    assert not (job / "web_job.json").exists()


def test_missing_card_source_does_not_invent_or_fall_back(job):
    (job / "final_card_test.mp4").unlink()
    s = inspect_job(WS, JOB, "branded").snapshot
    assert s["mode"] == "whole" and s["has_card"] and s["has_brand"]
    assert not s["shots"] and [r["kind"] for r in s["timeline"]] == ["unknown"]
    assert any("加卡版底片" in w for w in s["warnings"])


@pytest.mark.asyncio
async def test_resume_cannot_reserve_or_release_under_source_lock(job, monkeypatch):
    from api import ecom_api

    async def unexpected(*args, **kwargs):
        pytest.fail("lock admission must precede any accounting")

    monkeypatch.setattr(ecom_api, "_job_or_404", lambda _: dict(source="web", status="interrupted", title="x"))
    monkeypatch.setattr(ecom_api, "_reserve_or_402", unexpected)
    monkeypatch.setattr(ecom_api.usage, "release", unexpected)
    with source_lock(JOB):
        with pytest.raises(HTTPException) as caught:
            await ecom_api.resume_ecom_job(JOB)
        assert caught.value.status_code == 409


def test_stable_original_is_independent_of_sibling_card_brand_and_display_state(job):
    first = inspect_job(WS, JOB, "original")
    card = inspect_job(WS, JOB, "card")
    state = job / "web_job.json"
    raw = json.loads(state.read_text())
    raw["offer_card"]["spec"]["price"] = "22.90"
    raw["updated_at"] = "2030-02-12"
    raw["branded"] = None
    _save(state, raw)
    second = inspect_job(WS, JOB, "original")
    assert first.snapshot["metadata_sha256"]["state"] != second.snapshot["metadata_sha256"]["state"]
    assert first.snapshot["available_variants"] != second.snapshot["available_variants"]
    assert first.snapshot["fingerprint"] == second.snapshot["fingerprint"]
    assert inspect_job(WS, JOB, "card").snapshot["fingerprint"] != card.snapshot["fingerprint"]
    _check(409, recheck, first)
    recheck(second)
    raw["spec"]["product_id"] = "p_source"
    _save(state, raw)
    product = inspect_job(WS, JOB, "original")
    assert product.snapshot["product_id"] == "p_source"
    assert product.snapshot["fingerprint"] != second.snapshot["fingerprint"]


def test_current_kit_drift_invalidates_preview_but_not_frozen_render(job, monkeypatch):
    from services.merchant import catalog

    kit_id = "b_0123456789"
    live = {kit_id: {"kind": "brand", "digest": "before"}}
    monkeypatch.setattr(catalog, "sources", lambda workspace, ids: live)
    old = inspect_job(WS, JOB, "branded")
    live[kit_id]["digest"] = "after"
    _check(409, recheck, old)
    updated = inspect_job(WS, JOB, "branded")
    assert updated.snapshot["brand"]["current_kit_digest"] == "after"
    assert old.snapshot["fingerprint"] == updated.snapshot["fingerprint"]
    recheck(updated)


def test_recheck_all_inputs_including_missing_metadata_without_decoding(job, monkeypatch):
    absent = job / "S1.wav"
    absent.unlink()
    broken = job / "S3.png"
    broken.write_bytes(b"bad")
    plan = inspect_job(WS, JOB, "branded")
    upload = inspect_mp4(job / "final_branded.mp4")

    def no_decoder(*args, **kwargs):
        pytest.fail("no subprocess permitted during recheck")

    monkeypatch.setattr(subprocess, "run", no_decoder)
    recheck(plan)
    recheck(upload)
    for file in ("web_job.json", "manifest.json", "report.json", "brand/end_card.png",
                 "S2.wav", "S2.mp4", "S2.png", "cover_branded.jpg", "final_branded.mp4", "S3.png"):
        path = job / file
        before = path.read_bytes()
        path.write_bytes(before + b" ")
        _check(409, recheck, plan)
        if file == "final_branded.mp4":
            _check(409, recheck, upload)
        path.write_bytes(before)
    shutil.copyfile(job / "S2.wav", absent)
    _check(409, recheck, plan)
    absent.unlink()
    recheck(plan)
    final = job / "final_branded.mp4"
    saved = final.rename(job / "backup.mp4")
    _check(409, recheck, plan)
    _check(409, recheck, upload)
    final.symlink_to(saved)
    _check(409, recheck, plan)
    _check(409, recheck, upload)


def test_whole_upload_and_selected_job_reject_long_audio_tail(job):
    long = job / "long.mp4"
    _ff("-f", "lavfi", "-i", "color=red:s=64x96:d=1:r=30", "-f", "lavfi", "-i", "anullsrc=r=44100",
        "-t", 20, "-c:v", "libx264", "-c:a", "aac", long)
    with pytest.raises(HTTPException, match="音轨") as error:
        inspect_mp4(long)
    assert error.value.status_code == 422
    long.replace(job / "final.mp4")
    _check(422, inspect_job, WS, JOB, "original")


def test_unknown_voice_and_missing_render_layers_are_visible(job):
    file = job / "manifest.json"
    doc = json.loads(file.read_text())
    doc.pop("voice")
    doc.pop("voice_speed")
    _save(file, doc)
    file = job / "web_job.json"
    state = json.loads(file.read_text())
    state["branded"]["has_logo"] = True
    _save(file, state)
    (job / "brand/end_card.png").unlink()
    p = inspect_job(WS, JOB, "branded")
    assert p.snapshot["voice"] is p.snapshot["speed"] is None
    for term in ("音色或语速", "品牌标志图层", "品牌片尾图层"):
        assert any(term in warning for warning in p.snapshot["warnings"])
    recheck(p)
