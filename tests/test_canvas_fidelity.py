"""7c.1. Verify actual drawing calls, composed bytes and TTS checkpoint provenance offline."""
from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from config.settings import get_settings
from pipeline.ecommerce_video import assemble, audio
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.models import ProductInput, ProductScript, Shot, shot_from_dict
from pipeline.ecommerce_video.receipt import digest
from services.ecom import offer_card, web_jobs
from services.merchant.canvas_source import inspect_job, recheck
from tests.test_canvas_source import JOB, WS, _save, make_job


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    base = make_job(tmp_path_factory.mktemp("fidelity"))
    doc = json.loads((base / "manifest.json").read_text())
    shots = [shot_from_dict(row) for row in doc["script"]["shots"]]
    shots[-1].type = "cta"
    script = ProductScript("实绘首屏", shots)
    product = ProductInput("蓝杯", "离线样本", [], price="66.66", price_note="店内价")
    drawn = []
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(base)
        for name in ("_title", "_pill"):
            original = getattr(assemble, name)

            def capture(draw, text, *args, orig=original, **kwargs):
                drawn.append(text)
                return orig(draw, text, *args, **kwargs)

            patch.setattr(assemble, name, capture)
        for i, shot in enumerate(shots):
            # make_job encodes each raw clip directly from that shot's PNG.
            shot.clip_receipt = {"method": "image_to_video", "clip_sha256": digest(shot.clip_path),
                                 "first_frame_sha256": digest(shot.frame_path), "references": {}}
            shot.voice_receipt = {
                "voice": "custom", "speed": 1.2, "style": "轻松", "voice_type": "provider_voice",
                "source": "reused" if i else "synthesized", "audio_sha256": digest(shot.audio_path),
                "text_sha256": hashlib.sha256(shot.narration.encode()).hexdigest(),
            }
        # Production overlay, part, concatenation, mix and final encoder. No model calls.
        result = assemble._assemble_sync(script, product, base, None)
    result["video"], result["cover"] = "final.mp4", "cover.jpg"
    _save(base / "manifest.json", {"script": asdict(script), "input": asdict(product), "result": result})
    _save(base / "report.json", {"job_id": JOB, **result})
    return base, drawn


@pytest.fixture
def job(rendered, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    return shutil.copytree(rendered[0], tmp_path / "ecommerce" / JOB)


def _inspect():
    return inspect_job(WS, JOB, "original")


def test_actual_labels_and_all_links_match_render_time_bytes(job, rendered):
    plan = _inspect()
    view = plan.snapshot
    first, mid, tail = view["shots"]
    assert [line for shot in view["shots"] for line in shot["onscreen_text"].splitlines()] == rendered[1] == [
        "实绘首屏", "S2", "店内价 66.66", "点击下方小黄车 ↓",
    ]
    assert first["script_onscreen_text"] == "S1" and tail["script_onscreen_text"] == "S3"
    assert all(s["onscreen_status"] == "verified" and s["source_verified"] for s in view["shots"])
    assert view["body_offer"] == dict(price="66.66", note="店内价", cta="点击下方小黄车 ↓", status="verified")
    assert (view["voice"], view["speed"], mid["style"]) == ("custom", 1.2, "轻松")
    assert (first["voice_source"], mid["voice_source"], tail["voice_type"]) == (
        "synthesized", "reused", "provider_voice",
    )
    receipt = json.loads((job / "report.json").read_text())["render_evidence"]
    assert receipt["original_sha256"] == plan.hashes["final"]
    for i, row in enumerate(receipt["shots"], 1):
        for key in ("clip", "audio", "frame", "part", "overlay"):
            assert row["media"][key] == plan.hashes[f"S{i}.{key}"]
    recheck(plan)


def test_no_clock_still_checks_all_offers_and_rendered_lines(job):
    for name in ("manifest", "report"):
        path = job / f"{name}.json"
        doc = json.loads(path.read_text())
        result = doc.get("result", doc)
        result["timeline"] = []
        result["render_evidence"]["shots"][1]["labels"].update(price="12", note="特价", cta="欢迎到店")
        _save(path, doc)
    view = _inspect().snapshot
    assert view["mode"] == "whole" and not view["shots"]
    assert [o["price"] for o in view["body_offers"]] == ["12", "66.66"]
    assert set(view["body_lines"]) >= {"实绘首屏", "店内价 66.66", "特价 12", "点击下方小黄车 ↓"}


def test_narration_drift_not_presented_as_actual_voice(job):
    path = job / "manifest.json"
    doc = json.loads(path.read_text())
    doc["script"]["shots"][1]["narration"] = "改成另一份旁白"
    _save(path, doc)
    with pytest.raises(HTTPException) as exc:
        _inspect()
    assert exc.value.status_code == 409 and "配音文本" in exc.value.detail


@pytest.mark.asyncio
async def test_card_and_brand_seal_selected_output_not_sibling(job, monkeypatch):
    from services.ecom import library

    async def card(*args):
        return job / "offer_card/card.mp4"

    kit = dict(name="品牌", end_card=True, end_card_sec=2, color="#25425e", slogan="CUP")
    monkeypatch.setattr(offer_card, "render_card", card)
    monkeypatch.setattr(library, "kit_for_render", lambda _: kit)
    await web_jobs._add_offer_card(JOB)
    await web_jobs._apply_brand(JOB, "b_0123456789")
    state = json.loads((job / "web_job.json").read_text())
    plan = inspect_job(WS, JOB, "branded")
    assert not state["offer_card"]["spec"].get("name")
    assert plan.snapshot["card"]["name"] == "桂花拿铁"
    for key, role, src in (("offer_card", "card_video", "original"), ("branded", "final", "card_video")):
        assert state[key]["video_sha256"] == plan.hashes[role]
        assert state[key]["base_sha256"] == plan.hashes[src]
    assert state["branded"]["cover_sha256"] == plan.hashes["cover"]
    assert state["branded"]["end_card_sha256"] == plan.hashes["brand.end"]
    with plan.files["card_video"].open("ab") as target:
        target.write(b"substituted")
    for variant in ("card", "branded"):
        with pytest.raises(HTTPException) as exc:
            inspect_job(WS, JOB, variant)
        assert exc.value.status_code == 409
    assert _inspect().hashes["final"] == plan.hashes["original"]


def test_same_length_replacement_and_changed_tracks_never_bind_wrong_bytes(job):
    final = digest(job / "final.mp4")
    for suffix in ("mp4", "wav", "png"):
        shutil.copyfile(job / f"S1.{suffix}", job / f"S2.{suffix}")
    shutil.copyfile(job / "post/overlay00.png", job / "post/overlay01.png")
    plan = _inspect()
    first, second, last = plan.snapshot["shots"]
    assert first["source_verified"] and last["source_verified"] and not second["source_verified"]
    assert plan.hashes["final"] == final and second["source_status"]["part"] == "verified"
    assert second["estimated"] and second["freeze_ms"] is None
    assert set(second["missing"]) == {"clip", "frame", "audio"}
    for key in ("clip", "frame", "audio", "overlay"):
        assert second["source_status"][key] == "mismatch"
        assert not second[key] and f"S2.{key}" not in plan.files
    assert second["onscreen_text"] == "S2" and second["onscreen_status"] == "verified"
    recheck(plan)
    shutil.copyfile(job / "S3.mp4", job / "S2.mp4")
    with pytest.raises(HTTPException) as exc:
        recheck(plan)
    assert exc.value.status_code == 409


def test_part_substitution_downgrades_clock_and_final_substitution_blocks(job):
    shutil.copyfile(job / "post/part00.mp4", job / "post/part01.mp4")
    view = _inspect().snapshot
    assert view["shots"][1]["part"] is None and view["shots"][1]["source_status"]["part"] == "mismatch"
    assert all(s["estimated"] for s in view["shots"])
    with (job / "final.mp4").open("ab") as target:
        target.write(b"different bytes, same playback duration")
    with pytest.raises(HTTPException) as exc:
        _inspect()
    assert exc.value.status_code == 409


def test_legacy_estimates_do_not_claim_exact_origin_voice_or_missing_text(job):
    for name in ("manifest", "report"):
        path = job / f"{name}.json"
        doc = json.loads(path.read_text())
        doc.get("result", doc).pop("render_evidence")
        if name == "manifest":
            for row in doc["script"]["shots"]:
                row.pop("voice_receipt")
        _save(path, doc)
    shutil.copyfile(job / "S1.mp4", job / "S2.mp4")
    view = _inspect().snapshot
    a, b, c = view["shots"]
    assert view["voice"] is view["speed"] is b["voice"] is None
    assert a["onscreen_text"] == "实绘首屏" and c["onscreen_status"] == "derived"
    assert view["body_offer"]["status"] == "derived" and view["body_offer"]["price"] == "66.66"
    assert not b["estimated"] and not b["source_verified"] and b["source_status"]["clip"] == "unverified"
    assert any("S2" in w and "S1" in w for w in view["warnings"])
    path = job / "manifest.json"
    doc = json.loads(path.read_text())
    del doc["input"]["cta_text"]
    del doc["script"]["hook_title"]
    _save(path, doc)
    view = _inspect().snapshot
    a, b, c = view["shots"]
    assert a["onscreen_status"] == c["onscreen_status"] == "unknown"
    assert a["onscreen_text"] is c["onscreen_text"] is None
    assert c["overlay"] and c["script_onscreen_text"] == "S3"
    assert view["body_offer"]["status"] == "unknown" and view["body_offers"][0]["price"] == "66.66"
    assert not view["body_offers"][0]["cta"]
    doc["input"]["cta_text"] = "立即下单"
    del doc["input"]["price_note"]
    _save(path, doc)
    view = _inspect().snapshot
    assert view["body_offers"][0] == dict(price="66.66", note="", cta="立即下单 ↓", status="derived")


@pytest.mark.asyncio
async def test_voice_checkpoint_reuse_preserves_effective_parameters_and_does_not_rebuy(tmp_path, monkeypatch):
    billed = []

    async def synth(**kwargs):
        billed.append(kwargs)
        path = kwargs["output_path"]
        path.write_bytes(b"local dry voice fixture")
        return SimpleNamespace(audio_path=path, voice_type="effective", word_timestamps=[], duration_ms=700)

    monkeypatch.setattr(audio, "synthesize_with_fallback", synth)
    shot = Shot(0, "hook", "hero", "蓝杯")
    ledger = CostLedger()
    await audio.synthesize_shots([shot], tmp_path, ledger, voice="one", speed=1.2, style=" 轻松 ")
    record = shot.voice_receipt
    assert record["voice"] == "one" and record["speed"] == 1.2 and record["style"] == "轻松"
    assert record["source"] == "synthesized" and record["voice_type"] == "effective"
    resumed = shot_from_dict(asdict(shot))
    await audio.synthesize_shots([resumed], tmp_path, ledger, voice="other", speed=1.5, style="热情")
    assert resumed.voice_receipt == {**record, "source": "reused"}
    old = shot_from_dict({k: v for k, v in asdict(shot).items() if k != "voice_receipt"})
    await audio.synthesize_shots([old], tmp_path, ledger, voice="other", speed=1.5)
    assert old.voice_receipt["source"] == "reused" and not old.voice_receipt.get("voice")
    assert "text_sha256" not in old.voice_receipt
    billed[0]["output_path"].write_bytes(b"other")
    with pytest.raises(ValueError, match="干声"):
        await audio.synthesize_shots([resumed], tmp_path, ledger)
    assert len(billed) == len(ledger.items) == 1
