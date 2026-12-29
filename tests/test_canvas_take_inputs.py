"""Generation receipts, composition evidence and partial TTS resume. All providers are local doubles."""
from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline.ecommerce_video import audio, visual
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.models import ProductInput, ProductProfile, Shot, shot_from_dict
from pipeline.ecommerce_video.receipt import digest
from services.merchant import canvas_projection
from tests.test_canvas_fidelity import _inspect, job, rendered  # noqa: F401
from tests.test_canvas_source import _save


def _project(plan):
    payload = canvas_projection.build_payload(plan.snapshot, {k: f"id:{k}" for k in plan.hashes},
                                              order_id="order", version=1, source_id="source")
    return payload["completed_review"]["enriched_clips"]


def test_frame_requires_clip_and_input_digest_even_when_all_composed_bytes_match(job):
    for name in ("manifest", "report"):
        path = job / f"{name}.json"
        doc = json.loads(path.read_text())
        first, mid, last = doc.get("result", doc)["render_evidence"]["shots"]
        first.pop("clip_receipt")  # Old composition receipt.
        mid["clip_receipt"]["clip_sha256"] = first["media"]["clip"]
        last["clip_receipt"]["first_frame_sha256"] = first["media"]["frame"]
        _save(path, doc)
    plan = _inspect()
    assert plan.hashes["final"] == digest(job / "final.mp4")
    clips = _project(plan)
    assert [s["source_status"]["frame"] for s in clips] == ["unverified", "unverified", "mismatch"]
    for shot in clips:
        assert shot["source_status"]["clip"] == "verified" and not shot["source_verified"]
        assert shot["frame"] is shot["first_frame_asset_id"] is shot["frame_pick"] is None
        assert not shot["frame_options"] and "first_frame" not in shot["versions"][0]["inputs"]


def test_reference_and_regenerated_image_never_create_a_pick_even_if_bytes_match(job):
    for name in ("manifest", "report"):
        path = job / f"{name}.json"
        doc = json.loads(path.read_text())
        if name == "manifest":
            doc["profile"] = {"ref_images": ["S1.png"]}
        first, mid, last = doc.get("result", doc)["render_evidence"]["shots"]
        mid["frame_regenerated"] = True
        last["clip_receipt"] = {"method": "references", "clip_sha256": last["media"]["clip"],
                                "references": {"ref.0": first["media"]["frame"]},
                                "backup_sha256": last["media"]["frame"]}
        _save(path, doc)
    first, mid, last = _project(_inspect())
    assert first["versions"][0]["inputs"]["first_frame"] == "picked:#1"
    assert mid["frame_role"] == "regenerated" and last["frame_role"] == "backup"
    assert mid["frame_pick"] is last["frame_pick"] is None
    assert last["versions"][0]["inputs"]["reference_asset_ids"] == ["id:ref.0"]
    assert not mid["source_verified"] and not last["source_verified"]
    (job / "S1.png").write_bytes((job / "S2.png").read_bytes())
    last = _project(_inspect())[-1]
    assert not last["references_verified"] and not last["reference_images"]
    assert "reference_asset_ids" not in last["versions"][0]["inputs"]


def test_legacy_saved_shot_is_read_only_without_mutating_its_frozen_snapshot():
    old = {"frame": "S1.frame", "clip": "S1.clip", "source_verified": True,
           "source_status": {"frame": "verified", "clip": "verified"}}
    [view] = canvas_projection.review_shots([old])
    assert not view["source_verified"] and view["frame"] is None and view["frame_role"] == "unknown"
    assert view["source_status"] == {"frame": "unverified", "clip": "verified"}
    assert old["frame"] == "S1.frame" and old["source_verified"] and old["source_status"]["frame"] == "verified"


@pytest.mark.asyncio
async def test_rejected_reference_take_records_only_the_selected_local_pan(tmp_path, monkeypatch):
    frame, clean = tmp_path / "frame.jpg", tmp_path / "clean.jpg"
    frame.write_bytes(b"backup")
    clean.write_bytes(b"real reference")
    product = ProductInput("test", "", [str(frame)])
    profile = ProductProfile("test", "", "", [], clean_images=[str(clean)])
    producer = visual.VisualProducer(product, profile, tmp_path, CostLedger(100), provider="kling4_flash")
    shot = Shot(0, "hook", "lifestyle", "sample", frame_path=str(frame), frame_regenerated=True)

    async def rejected(prompt, output_path, *, ref_image_paths, **kwargs):
        assert ref_image_paths == [str(clean)]
        Path(output_path).write_bytes(b"attempt")

    async def low_score(*args):
        return 0, "inconsistent"

    monkeypatch.setattr(producer.cfg, "product_max_clip_retries", 0)
    monkeypatch.setattr(visual, "_extract_frames", lambda *args: [])
    monkeypatch.setattr(visual, "score_consistency", low_score)
    monkeypatch.setattr(visual, "kling40_flash_refs_to_video", rejected)
    monkeypatch.setattr(visual.F, "ken_burns", lambda src, out, *args: out.write_bytes(Path(src).read_bytes()))
    clip = await producer.make_clip(shot, 2)
    assert Path(clip).read_bytes() == b"backup" and not shot.frame_regenerated
    assert shot.clip_receipt == {"method": "ken_burns", "first_frame_sha256": digest(frame),
                                 "clip_sha256": digest(clip), "references": {}}


@pytest.mark.asyncio
async def test_voice_failure_drains_inflight_success_skips_queued_and_reuses_after_restart(tmp_path, monkeypatch):
    calls, checkpoints = [], []
    started = asyncio.Event()

    async def synth(*, text, output_path, **kwargs):
        calls.append(text)
        if text == "0" and calls.count("0") == 1:
            await started.wait()
            raise RuntimeError("first failed")
        if text == "1":
            started.set()
            await asyncio.sleep(0.01)
        output_path.write_bytes(text.encode())
        return SimpleNamespace(audio_path=output_path, voice_type="effective", word_timestamps=[], duration_ms=700)

    monkeypatch.setattr(audio, "synthesize_with_fallback", synth)
    shots = [Shot(i, "hook", "hero", str(i)) for i in range(3)]
    ledger = CostLedger()

    def save():
        checkpoints.append(([asdict(s) for s in shots], ledger.summary()["items"]))

    with pytest.raises(RuntimeError, match="first failed"):
        await audio.synthesize_shots(shots, tmp_path, ledger, voice="first", checkpoint=save)
    assert calls == ["0", "1"] and len(checkpoints) == 1
    rows, items = checkpoints[0]
    assert len(items) == 1 and rows[1]["voice_receipt"]["voice"] == "first"
    shots = [shot_from_dict(row) for row in rows]
    ledger = CostLedger(items=items)
    await audio.synthesize_shots(shots, tmp_path, ledger, voice="other", checkpoint=save)
    assert calls == ["0", "1", "0", "2"]
    assert len(checkpoints) == len(ledger.items) == len({row.note for row in ledger.items}) == 3
    assert shots[1].voice_receipt == {**rows[1]["voice_receipt"], "source": "reused"}
    await audio.synthesize_shots(shots, tmp_path, ledger, checkpoint=save)
    assert len(checkpoints) == len(ledger.items) == 3 and len(calls) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["orphan", "missing", "substitution"])
async def test_voice_checkpoint_incomplete_stops_before_any_new_purchase(tmp_path, monkeypatch, cause):
    async def forbidden(**kwargs):
        pytest.fail("should not issue TTS while prior fees or files are unknown")

    monkeypatch.setattr(audio, "synthesize_with_fallback", forbidden)
    shots = [Shot(i, "hook", "hero", str(i)) for i in range(2)]
    path = tmp_path / "audio" / "shot01.mp3"
    path.parent.mkdir()
    if cause != "missing":
        path.write_bytes(b"unexpected bytes")
    if cause != "orphan":
        shots[1].voice_receipt = {"audio_sha256": "0" * 64, "source": "synthesized"}
        shots[1].audio_path, shots[1].audio_duration_ms = str(path), 500
    ledger = CostLedger()
    with pytest.raises(ValueError, match="干声"):
        await audio.synthesize_shots(shots, tmp_path, ledger)
    assert not ledger.items


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["timeout", "partial_close", "cancel", "reject", "success", "save_error"])
async def test_voice_session_checkpoint_before_websocket_text(tmp_path, monkeypatch, outcome):
    """Use the real V3 send/receive loop with an in-memory socket. No client or network."""
    from websockets.exceptions import ConnectionClosedError

    from layers.L4_audio import voiceover as tts
    from pipeline.ecommerce_video.runner import Manifest

    shot = Shot(0, "hook", "hero", "现做")
    manifest = Manifest(tmp_path / "manifest.json")
    ledger = CostLedger()
    sent = []
    submitted = asyncio.Event()

    def save():
        if outcome == "save_error":
            raise OSError("cannot save here")
        manifest.data.update(shot=asdict(shot), cost=ledger.summary())
        manifest.save()

    class Socket:
        async def __aenter__(self):
            self.frames = iter([
                {"event": tts.EVENT_CONNECTION_STARTED}, {"event": tts.EVENT_SESSION_STARTED},
                *([{"msg_type": tts.MSG_AUDIO_ONLY, "audio_data": b"dry"}]
                  if outcome in ("success", "partial_close") else []),
            ])
            return self

        async def __aexit__(self, *args):
            pass

        async def send(self, frame):
            if int.from_bytes(frame[4:8], "big") != tts.EVENT_TASK_REQUEST:
                return
            # This is also the only checkpoint a hard-killed process would leave.
            durable = Manifest(manifest.path).data
            session = durable["shot"]["voice_pending"]["session_id"]
            assert session.encode() in frame and not durable["cost"]["items"]
            assert not durable["shot"]["voice_receipt"]
            sent.append(session)
            submitted.set()

        async def recv(self):
            msg = next(self.frames, None)
            if msg is not None:
                return msg
            if outcome == "timeout":
                raise TimeoutError
            if outcome == "partial_close":
                raise ConnectionClosedError(None, None)
            if outcome == "cancel":
                await asyncio.Event().wait()
            return {"msg_type": tts.MSG_FULL_SERVER,
                    "event": tts.EVENT_SESSION_FAILED if outcome == "reject" else tts.EVENT_SESSION_FINISHED}

    monkeypatch.setattr(tts.get_settings(), "volcengine_tts_access_token", "local-test-only")
    monkeypatch.setattr(tts.websockets, "connect", lambda *args, **kwargs: Socket())
    monkeypatch.setattr(tts, "_parse_v3_frame", lambda data: data)
    monkeypatch.setattr(tts, "_probe_audio_duration_ms", lambda _: 500)
    monkeypatch.setattr(audio, "synthesize_with_fallback", tts.synthesize)
    task = asyncio.create_task(audio.synthesize_shots([shot], tmp_path, ledger, checkpoint=save))
    if outcome == "cancel":
        await asyncio.wait_for(submitted.wait(), 2)
        task.cancel()
    if outcome == "success":
        await task
        durable = Manifest(manifest.path).data
        assert durable["shot"]["voice_receipt"]["session_id"] == sent[0]
        assert not durable["shot"]["voice_pending"] and len(durable["cost"]["items"]) == 1
        return
    if outcome == "save_error":
        with pytest.raises(OSError, match="cannot save"):
            await task
        assert not sent and not shot.voice_pending and not manifest.path.exists()
        return
    with pytest.raises(asyncio.CancelledError if outcome == "cancel" else RuntimeError):
        await task
    assert len(sent) == 1 and not ledger.items and not (tmp_path / "audio/shot00.mp3").exists()
    resumed = shot = shot_from_dict(Manifest(manifest.path).data["shot"])
    if outcome == "reject":
        assert not resumed.voice_pending
        with pytest.raises(tts.TTSRejected):
            await audio.synthesize_shots([resumed], tmp_path, ledger, checkpoint=save)
        assert len(set(sent)) == 2
    else:
        assert resumed.voice_pending["session_id"] == sent[0]
        with pytest.raises(ValueError, match="已暂停重发"):
            await audio.synthesize_shots([resumed], tmp_path, ledger, checkpoint=save)
        assert len(sent) == 1
