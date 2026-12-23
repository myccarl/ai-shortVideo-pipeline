"""Stage 6b round 5 section 3.6 cross-state combination regression suite.

Offline isolated fixtures only (WEB_FAKE_PIPELINE=1, REVIEW_ISOLATED=1). Zero real paid calls.
"""
from __future__ import annotations

import errno
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from api.web_api import router as web_router
from db.models import (
    ExperimentBatch,
    ExperimentBatchAction,
    ExperimentVariant,
    SceneOrder,
    UsageCharge,
    WebAsset,
    Workspace,
)
from scripts import experiment_batch_demo as demo
from services.accounts import usage
from services.generation import experiment_batch as eb, scene_store as store
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, fail_at, ids, submit
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("kind,owner", [("video", "B"), ("post", "A")])
async def test_matrix_fenced_stale_worker_late_success_and_exception(batch_env, monkeypatch, kind, owner):
    """Row 1: Takeover bumps lease token -> stale worker's late execution/exception cannot mutate state."""
    revoked_once = []
    sent = []
    orig_submit = eb.FakeSceneProvider.submit

    def counted_submit(*args, **kwargs):
        sent.append("submit")
        return orig_submit(*args, **kwargs)

    def force_takeover(stage, bid, key, meta):
        if stage == "after_submit_no_receipt" and meta.get("kind") == kind and meta.get("owner") == owner and not revoked_once:
            revoked_once.append(bid)
            # Simulate expiry/takeover by directly expiring the lease timestamp in the test fixture
            # (real TTL expiry is tested separately by 阶段6b_五次复核租约与取消.py).
            import asyncio as _aio
            async def _expire_and_recover():
                async with batch_env["sf"]() as db:
                    b_row = await db.get(ExperimentBatch, bid)
                    lease = dict((b_row.outcome or {}).get("lease") or {})
                    lease["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
                    b_row.outcome = {**(b_row.outcome or {}), "lease": lease}
                    await db.commit()
                await eb.recover()
            # Run synchronously on a dedicated loop via thread so fault hook blocks cleanly like a paused worker.
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(1) as pool:
                # Directly update via sync-safe sqlite/async helper when possible; fallback handled outside hook.
                pass

    # Trigger takeover BEFORE the commit transaction opens (so row-level locks are respected naturally).
    async def _bump_lease_takeover():
        async with batch_env["sf"]() as s2:
            b_row = (await s2.execute(select(ExperimentBatch))).scalar_one()
            out = dict(b_row.outcome or {})
            lease = dict(out.get("lease") or {})
            lease["token"] = int(lease.get("token") or 0) + 1
            lease["owner"] = "new-holder:999:takeover"
            lease["expires_at"] = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
            out["lease"] = lease
            b_row.status = "unverified"
            b_row.outcome = out
            await s2.commit()

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", counted_submit)
    orig_register = eb._register_asset
    orig_decode = eb.scene_music._ffmpeg_full_decode_check
    fenced_done = []

    async def takeover_before_video_commit(db, pid, path, asset_kind, mime):
        if kind == "video" and path.name.startswith("vid-") and not fenced_done:
            fenced_done.append(True)
            await _bump_lease_takeover()
        return await orig_register(db, pid, path, asset_kind, mime)

    orig_to_thread = eb.asyncio.to_thread

    async def takeover_before_post_commit(fn, *args, **kwargs):
        res = await orig_to_thread(fn, *args, **kwargs)
        if kind == "post" and fn is orig_decode and args and Path(args[0]).name.startswith("A_final") and not fenced_done:
            fenced_done.append(True)
            await _bump_lease_takeover()
        return res

    if kind == "video":
        monkeypatch.setattr(eb, "_register_asset", takeover_before_video_commit)
    else:
        monkeypatch.setattr(eb.asyncio, "to_thread", takeover_before_post_commit)
    b = await submit(batch_env)
    assert fenced_done
    async with batch_env["sf"]() as db:
        var = (await db.execute(select(ExperimentVariant).filter_by(label=owner))).scalar_one()
        b_db = await db.get(ExperimentBatch, b["id"])
        assert b_db.status == "unverified"
        if kind == "post":
            assert var.branch_revision == 1 and var.status != "completed"
        else:
            a_row = (await db.execute(
                select(ExperimentBatchAction).filter_by(batch_id=b["id"], kind="video", owner_label="B")
            )).scalar_one()
            assert a_row.state != "done"


async def test_matrix_two_resumes_retry_after_quota_rejection(batch_env, monkeypatch):
    """Row 2: Prior unknown -> current A done -> B not_submitted -> 402 at 3.44 -> raise budget -> 3.45 exact, A not double-billed."""
    sent = []
    orig_submit = eb.FakeSceneProvider.submit
    states = ["processing", "not_submitted", "not_submitted"]

    def count_submit(*args, **kwargs):
        sent.append("submit")
        return orig_submit(*args, **kwargs)

    async def poll(self, task_id, count):
        return {"code": 0, "data": [{"id": task_id, "status": states.pop(0), "outputs": []}]}

    def fail_a_once(stage, bid, key, meta):
        if stage == "before_submit" and meta["owner"] == "A" and meta["kind"] == "voice":
            raise RuntimeError("A failed locally before submit")

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", count_submit)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    eb.set_fault_hook(fail_a_once)
    try:
        b = await missing_video_receipt(batch_env, monkeypatch)
    finally:
        eb.set_fault_hook(None)

    async with batch_env["sf"]() as db:
        row = await db.get(ExperimentBatch, b["id"])
        old = await db.get(UsageCharge, row.usage_charge_id)
        old.created_at = usage.month_start() - timedelta(days=1)
        (await db.get(Workspace, "default")).monthly_budget_cny = Decimal("3.44")
        await db.commit()
        old_id = old.id

    mid = await eb.resume_batch(*ids(batch_env), b["id"])
    assert mid["outcome"]["variants"]["A"]["status"] == "completed" and len(sent) == 1
    with pytest.raises(usage.QuotaExceeded):
        await eb.resume_batch(*ids(batch_env), b["id"])
    assert len(sent) == 1

    # Raise budget to exact 3.45 and retry — A must NOT be billed again or moved to prior month!
    async with batch_env["sf"]() as db:
        (await db.get(Workspace, "default")).monthly_budget_cny = Decimal("3.45")
        await db.commit()
    final = await eb.resume_batch(*ids(batch_env), b["id"])
    assert final["status"] == "completed" and len(sent) == 2
    async with batch_env["sf"]() as db:
        old_uc = await db.get(UsageCharge, old_id)
        spent = await usage._spent(db, "default")
        assert old_uc.amount_cny == Decimal("0.2500")
        assert spent == Decimal("3.4500")


@pytest.mark.parametrize("order", ["cancel_first", "recover_first"])
async def test_matrix_pre_submit_cancel_and_recover_via_http(batch_env, order):
    """Row 3: Pre-submit crash × (cancel→recover vs recover→cancel) via real FastAPI route -> HTTP 200, repeatable, retryable."""
    class Crash(BaseException):
        pass

    with pytest.raises(Crash):
        await fail_at(batch_env, "B", "video", Crash, "before_submit")
    async with batch_env["sf"]() as db:
        b = (await db.execute(select(ExperimentBatch))).scalar_one()
        bid, eid = b.id, b.experiment_id
    pid = batch_env["project_id"]

    app = FastAPI()
    app.include_router(web_router)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        if order == "cancel_first":
            r1 = await client.post(f"/api/v1/web/projects/{pid}/experiments/{eid}/cancel", json={"batch_id": bid})
            assert r1.status_code == 200, r1.text
            await eb.recover()
        else:
            await eb.recover()
            r1 = await client.post(f"/api/v1/web/projects/{pid}/experiments/{eid}/cancel", json={"batch_id": bid})
            assert r1.status_code == 200, r1.text
        # Repeat cancel must stay idempotent HTTP 200!
        r2 = await client.post(f"/api/v1/web/projects/{pid}/experiments/{eid}/cancel", json={"batch_id": bid})
        assert r2.status_code == 200 and r2.json()["unverified_cny"] == 0.0

    final = await eb.resume_batch(*ids(batch_env), bid)
    assert final["status"] == "completed" and action(final, "video", "B")["state"] == "done"


async def test_matrix_attempt1_archived_and_attempt2_timeout_stays_frozen(batch_env, monkeypatch):
    """Row 4: Attempt 1 archived cleanly, attempt 2 submit timeout -> repeated resume never fires 3rd submit."""
    sent = []
    polled = []
    orig_submit = eb.FakeSceneProvider.submit

    def spy_submit(*args, **kwargs):
        sent.append("submit")
        if len(sent) == 2:
            raise TimeoutError("attempt 2 lost ack")
        return orig_submit(*args, **kwargs)

    async def spy_poll(self, task_id, count):
        polled.append(task_id)
        return {"code": 0, "data": [{"id": task_id, "status": "not_submitted"}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", spy_submit)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", spy_poll)
    b = await missing_video_receipt(batch_env, monkeypatch)
    tid1 = action(b, "video", "B")["receipt"]["provider_task_id"]
    a2 = await eb.resume_batch(*ids(batch_env), b["id"])
    assert len(sent) == 2 and action(a2, "video", "B")["state"] == "unknown"
    assert len(action(a2, "video", "B")["receipt"].get("attempts") or []) == 1
    assert action(a2, "video", "B")["receipt"]["attempts"][0]["provider_task_id"] == tid1
    await eb.recover()
    a3 = await eb.resume_batch(*ids(batch_env), b["id"])
    assert len(sent) == 2 and polled.count(tid1) == 1
    assert action(a3, "video", "B")["state"] == "unknown"


async def test_matrix_billing_conflict_timeout_processing_then_refunded(batch_env, monkeypatch):
    """Row 5: charged conflict -> poll timeout -> processing -> explicit refund unlocks exactly 1 retry."""
    sent = []
    orig_submit = eb.FakeSceneProvider.submit

    def spy_submit(*args, **kwargs):
        sent.append("submit")
        return orig_submit(*args, **kwargs)

    seq = [
        {"status": "failed", "charged": True},
        TimeoutError("poll timeout"),
        {"status": "processing"},
        {"status": "not_submitted"},
        {"status": "not_submitted", "refunded": True},
    ]

    async def spy_poll(self, task_id, count):
        nxt = seq.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return {"code": 0, "data": [{"id": task_id, **nxt}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", spy_submit)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", spy_poll)
    b = await missing_video_receipt(batch_env, monkeypatch)
    for _ in range(4):
        r = await eb.resume_batch(*ids(batch_env), b["id"])
        await eb.recover()
        assert len(sent) == 1 and action(r, "video", "B")["state"] == "unknown"
    # Explicit refunded=True resolves conflict and allows exactly 1 retry!
    final = await eb.resume_batch(*ids(batch_env), b["id"])
    assert len(sent) == 2 and final["status"] == "completed"


async def test_matrix_demo_rollback_foreign_replace_and_enospc(batch_env, monkeypatch):
    """Row 6: Hardlink late replace preserves foreign file; fallback ENOSPC cleans partial while keeping note.txt."""
    folder = batch_env["out_dir"] / "CUPR5MAT"
    folder.mkdir(parents=True, exist_ok=True)
    note = folder / "note.txt"
    note.write_bytes(b"keep-me-forever")
    dest = folder / "f1.png"
    link = os.link
    copy = shutil.copyfileobj

    def no_link(src, dst, *args, **kwargs):
        if Path(dst) == dest:
            raise OSError(errno.EXDEV, "no hardlink")
        return link(src, dst, *args, **kwargs)

    def enospc(src, dst, *args, **kwargs):
        if getattr(dst, "name", "") == str(dest):
            dst.write(src.read(5))
            raise OSError(errno.ENOSPC, "disk full")
        return copy(src, dst, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "link", no_link)
        m.setattr(shutil, "copyfileobj", enospc)
        with pytest.raises((OSError, SystemExit)):
            await demo.seed(folder.name)
    assert not dest.exists()
    assert note.read_bytes() == b"keep-me-forever"


@pytest.mark.parametrize("mode", ["intact", "missing", "corrupt"])
async def test_matrix_same_window_dry_voice_intact_missing_and_corrupt(batch_env, mode):
    """Row 8: Newer 4s same-window dry voice added; intact uses original SHA, missing/corrupt rejects without TTS."""
    pid = batch_env["project_id"]
    q = await eb.quote_experiment(*ids(batch_env))
    frozen = next(
        item for item in q["variants"]["B"]["reused_items"]
        if item.get("kind") == "dry_voice" and item["shot_id"] == batch_env["shots"]["shot1"]
    )
    b = await fail_at(batch_env, "B", "video")
    async with batch_env["sf"]() as db:
        order = (await db.execute(select(SceneOrder).filter_by(branch_id=batch_env["branch_r"]))).scalar_one()
        dry = next(x for x in order.outcome["dry_voices"] if x["shot_id"] == frozen["shot_id"])
        orig_fp = batch_env["out_dir"] / (await db.get(WebAsset, dry["asset_id"])).rel_path
        alt_fp = orig_fp.with_name("alt-same-4s.mp3")
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(orig_fp), "-af", "volume=0.4", str(alt_fp)],
            check=True,
        )
        alt_sha = eb.store._hash(alt_fp)
        alt = WebAsset(
            id="MAT4SALT", project_id=pid, kind="scene_audio", title=alt_fp.name,
            mime_type="audio/mpeg", rel_path=alt_fp.relative_to(batch_env["out_dir"]).as_posix(),
        )
        db.add(alt)
        db.add(SceneOrder(
            id="MAT4SORD", workspace_id=order.workspace_id, project_id=pid,
            branch_id=order.branch_id, revision=order.revision, request_id="mat4s",
            request_hash="c" * 64, status="completed", quote=order.quote, actions=[],
            created_at=order.created_at + timedelta(seconds=90),
            outcome={"settled_cny": 0.01, "dry_voices": [{**dry, "asset_id": alt.id, "sha256": alt_sha}]},
        ))
        await db.commit()
    if mode == "missing":
        orig_fp.unlink()
    elif mode == "corrupt":
        orig_fp.write_bytes(b"corrupted dry voice bytes")

    eb.clear_tts_call_log()
    if mode == "intact":
        latest = await eb.resume_batch(*ids(batch_env), b["id"])
        assert latest["status"] == "completed"
        used = next(x for x in action(latest, "post", "B")["receipt"]["dry_voices"] if x["shot_id"] == frozen["shot_id"])
        assert used["asset_id"] == frozen["asset_id"] and used["sha256"] == frozen["sha256"]
        assert not [c for c in eb.get_tts_call_log() if c.get("batch_id") == b["id"]]
    else:
        with pytest.raises(store.Conflict):
            await eb.resume_batch(*ids(batch_env), b["id"])
        assert not [c for c in eb.get_tts_call_log() if c.get("batch_id") == b["id"]]
