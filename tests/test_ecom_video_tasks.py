"""Video receipts must survive retries, worker exits, missing images and conflicting writers."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

from layers.L3_visual.providers.base import ProviderPendingError, ProviderTaskFailedError, VideoResult
from layers.L3_visual.providers.task_receipt import RESUMABLE_PROVIDERS, find_task
from pipeline.ecommerce_video import runner, visual
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.job_lock import writer_lock
from pipeline.ecommerce_video.models import ProductInput, ProductProfile, Shot, shot_from_dict
from pipeline.ecommerce_video.receipt import digest


def _setup(root, monkeypatch, provider="openrouter"):
    path = root / "first.png"
    if not path.exists():
        path.write_bytes(b"red")
    product = ProductInput("test", "", [str(path)])
    profile = ProductProfile("test", "", "", [])
    manifest = runner.Manifest(root / "manifest.json")
    data = manifest.data
    shot = shot_from_dict(data["shot"]) if data else Shot(0, "hook", "motion", "test", frame_path=str(path))
    ledger = CostLedger(budget=20 if not data else 0, items=data.get("cost", {}).get("items"))

    def save():
        manifest.data.update(shot=asdict(shot), cost=ledger.summary())
        manifest.save()

    async def high(*args):
        return 10, ""

    monkeypatch.setattr(visual, "_extract_frames", lambda *args: [])
    monkeypatch.setattr(visual, "score_consistency", high)
    prod = visual.VisualProducer(product, profile, root, ledger, provider, checkpoint=save)
    return prod, shot, ledger


def _record(cand, provider, **fields):
    doc = dict(provider=provider, task_id="initial", status="submitted", **fields)
    Path(f"{cand}.{provider}.json").write_text(json.dumps(doc))
    return doc


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["changed", "extraction", "moved", "missing", "replaced"])
async def test_before_acceptance_failure_never_resubmits(tmp_path, monkeypatch, problem):
    producer, shot, _ = _setup(tmp_path, monkeypatch)
    first = digest(shot.frame_path)
    calls = []

    async def video(**kw):
        path = Path(kw["output_path"])
        calls.append(path)
        path.write_bytes(b"candidate")
        if problem == "changed":
            Path(shot.frame_path).write_bytes(b"blue")
        return VideoResult("local", task_id="confirmed", cost_is_estimate=False, cost_cny=.72)

    def stop(*args):
        raise OSError("local extraction error")

    monkeypatch.setattr(visual, "image_to_video", video)
    if problem != "changed":
        monkeypatch.setattr(visual, "_extract_frames", stop)
    with pytest.raises((ValueError, OSError), match="素材发生变化|extraction"):
        await producer.make_clip(shot, 2)

    producer, restored, ledger = _setup(tmp_path, monkeypatch)
    task, = restored.video_tasks
    assert task["state"] == "received" and task["task_id"] == "confirmed" and task["charge_index"] == 0
    assert len(ledger.items) == 1 and ledger.total == task["amount"] == .72
    assert task["inputs"]["first_frame_sha256"] == first and task["clip_sha256"] == digest(calls[0])
    if problem == "moved":
        calls[0].rename(tmp_path / "clips/shot00.mp4")
    if problem in ("missing", "replaced"):
        if problem == "missing":
            calls[0].unlink()
        else:
            calls[0].write_bytes(b"other")
        with pytest.raises(ValueError, match="已取回"):
            await producer.make_clip(restored, 2)
    else:
        Path(restored.frame_path).write_bytes(b"red")
        assert Path(await producer.make_clip(restored, 2)).read_bytes() == b"candidate"
        assert restored.clip_receipt["first_frame_sha256"] == first
    assert len(calls) == len(ledger.items) == 1 and ledger.total == .72


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", RESUMABLE_PROVIDERS)
@pytest.mark.parametrize("cause", ["changed", "lost_receipt", "wrong_id", "old_job"])
async def test_retrieve_only_the_submitted_task(tmp_path, monkeypatch, provider, cause):
    producer, shot, _ = _setup(tmp_path, monkeypatch, provider)
    first = Path(shot.frame_path)
    old = digest(first)
    cand = tmp_path / "clips/shot00_try1.mp4"
    record = Path(f"{cand}.{provider}.json")
    calls = []

    async def video(**kw):
        calls.append(kw.get("existing_task"))
        if len(calls) == 1:
            _record(cand, provider, submitted_images=[old])
            raise ProviderPendingError("poll interrupted")
        assert kw["provider"] == provider and kw["existing_task"] == "initial"
        cand.write_bytes(b"red video")
        return VideoResult("local", task_id="initial", cost_is_estimate=False, cost_cny=.72)

    monkeypatch.setattr(visual, "image_to_video", video)
    with pytest.raises(ProviderPendingError, match="interrupted"):
        await producer.make_clip(shot, 4)
    if cause == "lost_receipt":
        record.unlink()
    elif cause == "wrong_id":
        data = find_task(cand)
        record.write_text(json.dumps({**data, "task_id": "other"}))
    elif cause == "old_job":
        _record(cand, provider)
        (tmp_path / "manifest.json").unlink()
    first.write_bytes(b"blue")
    # Even switching the default provider must not select a new model for the old order.
    producer, shot, ledger = _setup(tmp_path, monkeypatch, "kling3" if provider != "kling3" else "fliq")
    if cause in ("wrong_id", "lost_receipt"):
        with pytest.raises(ProviderPendingError, match="不匹配"):
            await producer.make_clip(shot, 4)
        assert calls == [None] and not ledger.items
    else:
        assert Path(await producer.make_clip(shot, 4)).read_bytes() == b"red video"
        assert calls == [None, "initial"] and ledger.total == .72 and len(ledger.items) == 1
        if cause == "old_job":
            assert not shot.clip_receipt
        else:
            assert shot.clip_receipt["first_frame_sha256"] == old != digest(first)


@pytest.mark.asyncio
@pytest.mark.parametrize("swapped", [False, True])
async def test_a_clip_made_from_references_alone_is_tied_to_them(tmp_path, monkeypatch, swapped):
    producer, shot, _ = _setup(tmp_path, monkeypatch, "kling4_flash")
    shot.type = "lifestyle"

    async def video(prompt, output_path, *, ref_image_paths, **kw):
        sent = "0" * 64 if swapped else digest(ref_image_paths[0])
        Path(output_path).write_bytes(b"red video")
        doc = _record(output_path, "kling4_flash", submitted_images=[sent], video_sha256=digest(output_path))
        return VideoResult("local", task_id=doc["task_id"], ref_images_used=1)

    monkeypatch.setattr(visual, "kling40_flash_refs_to_video", video)
    await producer.make_clip(shot, 4)

    if swapped:
        assert not shot.clip_receipt
    else:
        assert shot.clip_receipt["method"] == "references"
        assert list(shot.clip_receipt["references"].values()) == [digest(shot.frame_path)]


@pytest.mark.asyncio
@pytest.mark.parametrize("resumed", [False, True])
@pytest.mark.parametrize("actual", [None, 0, .34])
async def test_a_failed_job_is_booked_once_and_nothing_else_is_bought(tmp_path, monkeypatch, resumed, actual):
    producer, shot, ledger = _setup(tmp_path, monkeypatch)
    calls = []

    async def video(**kw):
        calls.append(kw.get("existing_task"))
        if resumed and len(calls) == 1:
            _record(kw["output_path"], "openrouter")
            raise ProviderPendingError("poll interrupted")
        raise ProviderTaskFailedError("initial failed", "initial", actual_cny=actual)

    monkeypatch.setattr(visual, "image_to_video", video)
    monkeypatch.setattr(visual.F, "ken_burns", lambda src, out, *args: out.write_bytes(b"local pan"))
    if resumed:
        with pytest.raises(ProviderPendingError):
            await producer.make_clip(shot, 2)
        producer, shot, ledger = _setup(tmp_path, monkeypatch)

    assert Path(await producer.make_clip(shot, 2)).read_bytes() == b"local pan"

    task, = shot.video_tasks
    assert (task["state"], task["task_id"]) == ("failed", "initial")
    assert calls == ([None, "initial"] if resumed else [None])
    assert [i.amount for i in ledger.items] == [task["amount"]] == [task["estimate"] if actual is None else actual]


@pytest.mark.asyncio
async def test_completion_sidecar_recovers_after_exit_before_manifest(tmp_path, monkeypatch):
    producer, shot, _ = _setup(tmp_path, monkeypatch)
    calls = []

    async def interrupted(**kw):
        calls.append(kw)
        p = Path(kw["output_path"])
        p.write_bytes(b"complete")
        doc = _record(p, "openrouter", submitted_images=[digest(shot.frame_path)])
        Path(f"{p}.openrouter.json").write_text(json.dumps({
            **doc, "status": "completed", "actual_cost_cny": .67, "video_sha256": digest(p),
        }))
        raise KeyboardInterrupt("exit before return")

    monkeypatch.setattr(visual, "image_to_video", interrupted)
    with pytest.raises(KeyboardInterrupt, match="exit before return"):
        await producer.make_clip(shot, 2)
    for _ in range(2):
        producer, restored, ledger = _setup(tmp_path, monkeypatch)
        assert Path(await producer.make_clip(restored, 2)).read_bytes() == b"complete"
        assert restored.clip_receipt["first_frame_sha256"] == digest(shot.frame_path)
        assert len(ledger.items) == len(calls) == 1 and ledger.total == .67


@pytest.mark.asyncio
async def test_submission_without_recoverable_receipt_stops(tmp_path, monkeypatch):
    producer, shot, _ = _setup(tmp_path, monkeypatch)
    calls = []

    async def interrupted(**kw):
        calls.append(kw)
        raise KeyboardInterrupt

    monkeypatch.setattr(visual, "image_to_video", interrupted)
    with pytest.raises(KeyboardInterrupt):
        await producer.make_clip(shot, 2)
    producer, restored, _ = _setup(tmp_path, monkeypatch)
    with pytest.raises(ProviderPendingError, match="提交结果未知"):
        await producer.make_clip(restored, 2)
    assert len(calls) == 1


def test_cli_writer_lock_survives_manifest_replacement_and_process_exit(tmp_path):
    # A separate process loses the race while the first writer owns the job.
    # Its next run sees the promoted manifest. Exiting without __exit__ also releases the lock.
    script = """
import os, sys
from pathlib import Path
from pipeline.ecommerce_video.job_lock import JobBusy, writer_lock
p=Path(sys.argv[1])
try:
    with writer_lock(p):
        assert (p/'manifest.json').read_bytes()==b'latest'
        os._exit(42)
except JobBusy:
    sys.exit(2)
"""
    def child():
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
        return subprocess.run([sys.executable, "-c", script, str(tmp_path)], env=env, timeout=60).returncode

    manifest = tmp_path / "manifest.json"
    manifest.write_bytes(b"first")
    with writer_lock(tmp_path):
        new = tmp_path / "manifest.tmp"
        new.write_bytes(b"latest")
        new.replace(manifest)
        assert child() == 2
    assert child() == 42
    with writer_lock(tmp_path):
        assert manifest.read_bytes() == b"latest"


def test_one_charge_per_provider_task_even_after_reload():
    ledger = CostLedger()
    assert ledger.record_video("openrouter", "t1", 1.22, "attempt 1") == 0
    ledger = CostLedger(items=ledger.summary()["items"])
    assert ledger.record_video("openrouter", "t1", 1.22, "recovered") == 0
    assert ledger.record_video("wanyou", "t1", 1.22, "other provider") == 1
    with pytest.raises(ValueError, match="不同费用"):
        ledger.record_video("openrouter", "t1", 2.22, "inconsistent")
    assert ledger.total == 2.44


@pytest.mark.asyncio
@pytest.mark.parametrize("ready", [True, False])
async def test_fallback_only_before_dispatch(tmp_path, monkeypatch, ready):
    monkeypatch.setattr(visual.video_registry, "fallback_chain", lambda _: ["openrouter", "wanyou"])
    monkeypatch.setattr(visual.video_registry, "is_available", lambda name: ready or name == "wanyou")
    prod, shot, _ = _setup(tmp_path, monkeypatch)
    calls = []

    async def send(**kw):
        calls.append((kw["provider"], kw["allow_fallback"]))
        raise ProviderPendingError("timeout")

    monkeypatch.setattr(visual, "image_to_video", send)
    with pytest.raises(ProviderPendingError):
        await prod.make_clip(shot, 4)
    assert calls == [("openrouter" if ready else "wanyou", False)]


@pytest.mark.asyncio
async def test_retry_failed_composite_uses_paid_background_once(tmp_path, monkeypatch):
    producer, shot, _ = _setup(tmp_path, monkeypatch)
    shot.type, shot.frame_path = "scene", ""
    calls = []

    async def image(**kw):
        calls.append(kw["output_path"])
        Path(calls[-1]).write_bytes(b"paid background")

    def fail(*args):
        raise OSError("composite failed")

    monkeypatch.setattr(visual.VisualProducer, "_cutout", lambda self, i: self._image(i))
    monkeypatch.setattr(visual, "generate_image", image)
    monkeypatch.setattr(visual.F, "composite_on_scene", fail)
    with pytest.raises(OSError, match="composite failed"):
        await producer.make_frame(shot)
    resumed, shot, ledger = _setup(tmp_path, monkeypatch)
    assert ledger.total == CostLedger.image_cost()
    monkeypatch.setattr(visual.F, "composite_on_scene", lambda cut, bg, out: Path(bg).read_bytes())
    assert await resumed.make_frame(shot) == b"paid background"
    Path(calls[0]).write_bytes(b"replaced")
    with pytest.raises(ValueError, match="生图"):
        await resumed.make_frame(shot)
    assert len(calls) == 1 and ledger.total == CostLedger.image_cost()
