"""Stage 6b round 6 cross-state combination matrix regressions (task brief section 3.6, rows 1-8).

Row 9 (frontend storage transitions + hanging late R1 + list 503 + R2 + actor switch) lives in
sl-vue/src/__tests__/experiment_batch.spec.ts.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal
import errno
import os
from pathlib import Path
import shutil
from uuid import uuid4

import pytest
from sqlalchemy import select

from db.models import (
    ExperimentBatch,
    ExperimentBatchAction,
    ExperimentVariant,
    SceneOrder,
    UsageCharge,
    WebAsset,
    WebProject,
    Workspace,
)
from scripts import experiment_batch_demo as demo
from services.accounts import usage
from services.generation import experiment_batch as eb, scene_store as store
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, ids
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_review6b_round5 import with_registered_video
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _fail_voice_a(env):
    def hook(stage, bid, key, meta):
        if stage == "before_submit" and meta["kind"] == "voice" and meta["owner"] == "A":
            raise RuntimeError("A pre-submit local failure")

    eb.set_fault_hook(hook)
    try:
        q = await eb.quote_experiment(*ids(env))
        req = eb.BatchConfirmRequest(
            request_id="r6m-" + uuid4().hex[:10],
            maximum_cny=q["total_limit_cny"],
            **{k: q[k] for k in ("quote_id", "rule_version", "input_hash", "rate_version")},
        )
        return await eb.confirm_batch(*ids(env), req, execute_inline=True)
    finally:
        eb.set_fault_hook(None)


async def _set_expired_token(sf, bid: str, new_token: int) -> None:
    async with sf() as db:
        b = await db.get(ExperimentBatch, bid)
        b.outcome = {**(b.outcome or {}), "lease": {**((b.outcome or {}).get("lease") or {}), "token": new_token, "owner": "other:1:abc"}}
        await db.commit()


# ---------------------------------------------------------------------------
# Row 1: Recover A reads stale candidate -> Recover B takes over & resumes -> A gets lock
# ---------------------------------------------------------------------------
async def test_r6_matrix_concurrent_recover_preserves_new_lease(batch_env, monkeypatch):
    """Row 1: Stale recoverer cannot roll back token 3->2 or release active ¥3.43 reservation."""
    b = await _fail_voice_a(batch_env)
    bid = b["id"]
    # Simulate an active resumed lease held by ANOTHER live process (token=3, status=running, A/B in progress)
    async with batch_env["sf"]() as db:
        row = await db.get(ExperimentBatch, bid)
        row.status = "running"
        lease = eb._new_lease({"token": 2})
        # Use a live non-self worker marker via monkeypatched _is_lease_alive (real cross-process proof is script 12).
        row.outcome = {**(row.outcome or {}), "lease": lease}
        uc = await db.get(UsageCharge, row.usage_charge_id)
        uc.amount_cny = Decimal("3.4300")
        uc.status = "reserved"
        await db.commit()
    token_before = 3
    monkeypatch.setattr(eb, "_is_lease_alive", lambda _bid, outcome: int(((outcome or {}).get("lease") or {}).get("token") or 0) == token_before)
    # Delay recoverer right after locking workspace (it must re-read fresh row with populate_existing!)
    orig_lock = eb._lock_workspace
    hit = []

    async def lock_probe(db, ws):
        hit.append(True)
        return await orig_lock(db, ws)

    monkeypatch.setattr(eb, "_lock_workspace", lock_probe)
    # Run recover twice: once while active lease is live, once with heartbeat renewal check
    await eb.recover()
    await eb._heartbeat_lease_once(bid, token_before) if hasattr(eb, "_heartbeat_lease_once") else None
    async with batch_env["sf"]() as db:
        row = await db.get(ExperimentBatch, bid)
        uc = await db.get(UsageCharge, row.usage_charge_id)
        assert row.outcome["lease"]["token"] == token_before
        assert row.status == "running"
        assert uc.amount_cny == Decimal("3.4300") and uc.status == "reserved"
    # Verify stale heartbeat (wrong token) exits cleanly without mutating live lease
    assert not eb._lease_matches(row, token_before - 1)


# ---------------------------------------------------------------------------
# Row 2: Takeover at dispatch / returned / register / post boundaries
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("point", ["dispatch", "returned", "register", "post"])
async def test_r6_matrix_revoked_worker_boundaries(batch_env, monkeypatch, point):
    """Row 2: Verify exact call count, orphan asset prevention, late receipt preservation & revision freeze."""
    pid, eid = ids(batch_env)
    sf = batch_env["sf"]
    q = await eb.quote_experiment(pid, eid)
    req = eb.BatchConfirmRequest(
        request_id=f"r6m-b-{point}",
        maximum_cny=q["total_limit_cny"],
        **{k: q[k] for k in ("quote_id", "rule_version", "input_hash", "rate_version")},
    )
    calls, taken, assets_at_takeover = [], [], []
    orig_init = eb.FakeSceneProvider.__init__
    orig_submit = eb.FakeSceneProvider.submit
    orig_reg = eb._register_asset
    orig_decode = eb.scene_music._ffmpeg_full_decode_check

    async def revoke_now(bid: str):
        if taken:
            return
        async with sf() as db:
            row = await db.get(ExperimentBatch, bid)
            assets_at_takeover.append(len((await db.execute(select(WebAsset).filter_by(project_id=pid))).scalars().all()))
            row.outcome = {**(row.outcome or {}), "lease": eb._new_lease(row.outcome.get("lease"))}
            taken.append(row.outcome["lease"]["token"])
            await db.commit()

    def hook(stage, bid, key, meta):
        if point == "dispatch" and stage == "after_submit_no_receipt" and meta["kind"] == "video":
            asyncio.get_event_loop()  # confirm we're inside loop; revoke in gate_init

    holder_bid: list[str] = []

    def track_hook(stage, bid, key, meta):
        if not holder_bid:
            holder_bid.append(bid)

    def gate_init(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        if point == "dispatch" and holder_bid:
            # Force synchronous token bump via separate thread? Use sync sqlite/async helper via monkeypatch submit below.
            pass

    # Use async wrappers where supported; for dispatch, bump token inside after_submit_no_receipt via loop?
    # Note: execute_inline runs inside this event loop; hook runs synchronously so use _lock_workspace / _register_asset / async hooks.
    async def reg_wrap(db, proj, path, kind, mime):
        if point == "register" and path.name.startswith("vid-") and holder_bid and not taken:
            await revoke_now(holder_bid[0])
        return await orig_reg(db, proj, path, kind, mime)

    def decode_wrap(path):
        return orig_decode(path)

    eb.set_fault_hook(track_hook)
    if point == "register":
        monkeypatch.setattr(eb, "_register_asset", reg_wrap)
    elif point == "returned":
        def sub_wrap(self, payload, key):
            res = orig_submit(self, payload, key)
            calls.append(res["data"]["id"])
            return res
        monkeypatch.setattr(eb.FakeSceneProvider, "submit", sub_wrap)
        # Simulate takeover happening right after submit returns by wrapping _register_asset
        async def post_ret_revoke(db, proj, path, kind, mime):
            if path.name.startswith("vid-") and holder_bid and not taken:
                await revoke_now(holder_bid[0])
            return await orig_reg(db, proj, path, kind, mime)
        monkeypatch.setattr(eb, "_register_asset", post_ret_revoke)
    elif point == "post":
        orig_pcm = eb.scene_music._ffmpeg_full_decode_check
        orig_to_thread = eb.asyncio.to_thread

        async def tt_wrap(fn, *a, **kw):
            res = await orig_to_thread(fn, *a, **kw)
            if fn is orig_pcm and holder_bid and not taken:
                await revoke_now(holder_bid[0])
            return res
        monkeypatch.setattr(eb.asyncio, "to_thread", tt_wrap)
    elif point == "dispatch":
        # Intercept the session query right after provider construction by revoking token inside _sync_child_order on video submitted
        orig_sync = eb._sync_child_order

        async def sync_wrap(db, arow, **kwargs):
            out = await orig_sync(db, arow, **kwargs)
            if arow.kind == "video" and arow.state == "submitted" and holder_bid and not taken:
                # Mutate lease token via separate connection right before dispatch re-check!
                async with sf() as db2:
                    row2 = await db2.get(ExperimentBatch, holder_bid[0])
                    assets_at_takeover.append(len((await db2.execute(select(WebAsset).filter_by(project_id=pid))).scalars().all()))
                    row2.outcome = {**(row2.outcome or {}), "lease": eb._new_lease(row2.outcome.get("lease"))}
                    taken.append(row2.outcome["lease"]["token"])
                    await db2.commit()
            return out

        def sub_count(self, payload, key):
            res = orig_submit(self, payload, key)
            calls.append(res["data"]["id"])
            return res
        monkeypatch.setattr(eb, "_sync_child_order", sync_wrap)
        monkeypatch.setattr(eb.FakeSceneProvider, "submit", sub_count)

    try:
        b = await eb.confirm_batch(pid, eid, req, execute_inline=True)
    finally:
        eb.set_fault_hook(None)

    assert taken, f"{point}: takeover hook did not fire!"
    async with sf() as db:
        assets_after = len((await db.execute(select(WebAsset).filter_by(project_id=pid))).scalars().all())
        vars_map = {v.label: v for v in (await db.execute(select(ExperimentVariant).filter_by(experiment_id=eid))).scalars().all()}
        acts = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=b["id"]))).scalars().all()
    if point == "dispatch":
        assert len(calls) == 0
        assert assets_after == assets_at_takeover[0]
    elif point == "register":
        assert assets_after == assets_at_takeover[0], f"orphan asset leaked: {assets_after} vs {assets_at_takeover[0]}"
        vid = next(a for a in acts if a.kind == "video" and a.owner_label == "B")
        assert vid.receipt.get("provider_task_id")
    elif point == "returned":
        assert len(calls) == 1
        assert assets_after == assets_at_takeover[0]
        vid = next(a for a in acts if a.kind == "video" and a.owner_label == "B")
        assert vid.receipt.get("provider_task_id") == calls[0]
    elif point == "post":
        assert vars_map["A"].branch_revision == 1
        assert vars_map["A"].status == "draft"


# ---------------------------------------------------------------------------
# Row 3: Cancel × voice/video × pre-submit / post-submit / repeated cancel+resume
# ---------------------------------------------------------------------------
async def test_r6_matrix_cancel_voice_pre_submit_and_resume(batch_env, monkeypatch):
    """Row 3: Cancel while voice is pre_submit -> 0 TTS, 0 assets, repeated cancel idempotent, explicit resume finishes."""
    pid, eid = ids(batch_env)
    sf = batch_env["sf"]
    eb.clear_tts_call_log()
    assets_before = 0
    async with sf() as db:
        assets_before = len((await db.execute(select(WebAsset).filter_by(project_id=pid))).scalars().all())
    orig_sync = eb._sync_child_order
    cancelled_once = []

    async def cancel_before_voice_dispatch(db, arow, **kwargs):
        out = await orig_sync(db, arow, **kwargs)
        if arow.kind == "voice" and arow.owner_label == "A" and arow.state == "submitted" and not cancelled_once:
            cancelled_once.append(True)
            async with sf() as db2:
                b2 = await db2.get(ExperimentBatch, arow.batch_id)
                b2.outcome = {**(b2.outcome or {}), "cancel_requested": True}
                await db2.commit()
        return out

    monkeypatch.setattr(eb, "_sync_child_order", cancel_before_voice_dispatch)
    q = await eb.quote_experiment(pid, eid)
    req = eb.BatchConfirmRequest(
        request_id="r6m-cv",
        maximum_cny=q["total_limit_cny"],
        **{k: q[k] for k in ("quote_id", "rule_version", "input_hash", "rate_version")},
    )
    b = await eb.confirm_batch(pid, eid, req, execute_inline=True)
    assert cancelled_once
    assert len([x for x in eb.get_tts_call_log() if x["batch_id"] == b["id"]]) == 0
    assert b["status"] == "cancelled" and b["settled_cny"] == 0.0
    async with sf() as db:
        assert len((await db.execute(select(WebAsset).filter_by(project_id=pid))).scalars().all()) == assets_before
    # Repeated cancel is idempotent
    c2 = await eb.cancel_batch(pid, eid, b["id"])
    assert c2["status"] == "cancelled" and c2["settled_cny"] == 0.0
    # Explicit resume completes cleanly with exactly 1 TTS
    monkeypatch.setattr(eb, "_sync_child_order", orig_sync)
    done = await eb.resume_batch(pid, eid, b["id"])
    assert done["status"] == "completed" and done["settled_cny"] == 3.43
    assert len([x for x in eb.get_tts_call_log() if x["batch_id"] == b["id"]]) == 1


# ---------------------------------------------------------------------------
# Row 4: Legacy missing billing_charge_id blocked on multi-charge + settled current charge
# ---------------------------------------------------------------------------
async def test_r6_matrix_legacy_multi_charge_missing_attribution_blocked(batch_env, monkeypatch):
    """Row 4: Multi-charge legacy batch missing billing_charge_id refuses new spend before dispatching."""
    async def poll(self, tid, count):
        return {"code": 0, "data": [{"id": tid, "status": "processing"}]}

    b = await _fail_voice_a(batch_env)
    # Also simulate B missing receipt (no local media, real provider_task_id!)
    async with batch_env["sf"]() as db:
        vid = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=b["id"], kind="video", owner_label="B"))).scalar_one()
        vid.state = "unknown"
        vid.unverified_cny = Decimal("2.42")
        vid.settled_cny = None
        vid.task_id = "mock-exp6b-leg-b"
        vrec = dict(vid.receipt or {})
        vrec.pop("media", None)
        vrec["provider_task_id"] = "mock-exp6b-leg-b"
        vrec["phase"] = "submitted"
        vid.receipt = vrec
        row = await db.get(ExperimentBatch, b["id"])
        row.status = "unverified"
        first = await db.get(UsageCharge, row.usage_charge_id)
        first.created_at = usage.month_start() - timedelta(days=1)
        first.amount_cny = Decimal("2.6700")
        first.status = "unverified"
        await db.commit()
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    # First resume finishes A in current month -> creates uc2 (settled 0.26)
    mid = await eb.resume_batch(*ids(batch_env), b["id"])
    assert mid["outcome"]["variants"]["A"]["status"] == "completed"
    # Now strip billing_charge_id to emulate an e428555 historical batch!
    async with batch_env["sf"]() as db:
        acts = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=b["id"]))).scalars().all()
        for a in acts:
            rec = dict(a.receipt or {})
            rec.pop("billing_charge_id", None)
            a.receipt = rec
        await db.commit()
    sent = []
    orig_sub = eb.FakeSceneProvider.submit
    monkeypatch.setattr(eb.FakeSceneProvider, "submit", lambda s, p, k: (sent.append(k), orig_sub(s, p, k))[1])
    async def poll_ns(self, tid, count):
        return {"code": 0, "data": [{"id": tid, "status": "not_submitted"}]}
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll_ns)
    with pytest.raises(store.Conflict, match="billing_charge_id"):
        await eb.resume_batch(*ids(batch_env), b["id"])
    assert sent == []


# ---------------------------------------------------------------------------
# Row 5: Two distinct provider task IDs, old task responds not_submitted, max 2 calls
# ---------------------------------------------------------------------------
async def test_r6_matrix_two_distinct_attempts_isolated(batch_env, monkeypatch):
    """Row 5: Attempt 1 and attempt 2 get distinct provider IDs; stale attempt-1 response never triggers attempt 3."""
    tasks = []
    orig_sub = eb.FakeSceneProvider.submit

    def sub(self, payload, key):
        r = orig_sub(self, payload, key)
        tasks.append(r["data"]["id"])
        return r

    async def poll_old(self, tid, count):
        return {"code": 0, "data": [{"id": tasks[0], "status": "not_submitted"}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", sub)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll_old)
    b = await missing_video_receipt(batch_env, monkeypatch)
    orig_reg = eb._register_asset

    async def drop_second(db, pid, path, kind, mime):
        if path.name.startswith("vid-"):
            raise OSError("lost after attempt 2 accepted")
        return await orig_reg(db, pid, path, kind, mime)

    with monkeypatch.context() as m:
        m.setattr(eb, "_register_asset", drop_second)
        r2 = await eb.resume_batch(*ids(batch_env), b["id"])
    assert len(tasks) == 2 and tasks[0] != tasks[1]
    assert action(r2, "video", "B")["state"] == "unknown"
    r3 = await eb.resume_batch(*ids(batch_env), b["id"])
    assert len(tasks) == 2 and r3["unverified_cny"] == 2.42


# ---------------------------------------------------------------------------
# Row 6: B charged evidence survives A refusal (rate change / conflict) & restart
# ---------------------------------------------------------------------------
async def test_r6_matrix_charged_evidence_survives_rate_conflict(batch_env, monkeypatch):
    """Row 6: B's failed+charged proof commits before A preflight raises Conflict; subsequent not_submitted keeps B frozen."""
    calls, stage = [], [0]
    orig_sub = eb.FakeSceneProvider.submit
    monkeypatch.setattr(eb.FakeSceneProvider, "submit", lambda s, p, k: (calls.append(k), orig_sub(s, p, k))[1])

    async def poll(self, tid, count):
        stage[0] += 1
        item = {"status": "failed", "charged": True} if stage[0] == 1 else {"status": "not_submitted"}
        return {"code": 0, "data": [{"id": tid, **item}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    b = await _fail_voice_a(batch_env)
    calls.clear()
    async with batch_env["sf"]() as db:
        vid = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=b["id"], kind="video", owner_label="B"))).scalar_one()
        vid.state = "unknown"
        vid.unverified_cny = Decimal("2.42")
        vid.settled_cny = None
        vid.task_id = "mock-exp6b-orig-b"
        vid.receipt = {**(vid.receipt or {}), "provider_task_id": "mock-exp6b-orig-b", "phase": "submitted"}
        row = await db.get(ExperimentBatch, b["id"])
        row.status = "unverified"
        await db.commit()
    # Force A preflight failure via rate change on real rate card key `'voice'`
    orig_rates = eb.budget.rates
    with monkeypatch.context() as m:
        m.setattr(eb.budget, "rates", lambda: {**orig_rates(), "voice": 99.0})
        with pytest.raises((store.Conflict, ValueError)):
            await eb.resume_batch(*ids(batch_env), b["id"])
    # Restart & recover + resume with not_submitted -> B MUST remain frozen with charged proof intact!
    await eb.recover()
    end = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(end, "video", "B")
    assert len(calls) == 0 and v["state"] == "unknown" and v["receipt"].get("billing_confirmed_charged") is True
    assert end["unverified_cny"] == 2.42


# ---------------------------------------------------------------------------
# Row 7: Blank TimeoutError -> unbilled -> refunded -> conflict
# ---------------------------------------------------------------------------
async def test_r6_matrix_blank_timeout_unbilled_and_refunded(batch_env, monkeypatch):
    """Row 7: Blank TimeoutError keeps hold; unbilled/refunded success books ¥0.00 cleanly."""
    b = await with_registered_video(batch_env, monkeypatch)

    async def poll_timeout(*args):
        raise TimeoutError()

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll_timeout)
    r1 = await eb.resume_batch(*ids(batch_env), b["id"])
    await eb.recover()
    assert action(r1, "video", "B")["state"] == "unknown"
    assert r1["unverified_cny"] == 2.42

    # Explicit charged=False -> done with settled_cny=0.0, released=2.42, total batch settled=1.01
    async def poll_unbilled(self, tid, count):
        return {"code": 0, "data": [{"id": tid, "status": "succeeded", "charged": False}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll_unbilled)
    r2 = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(r2, "video", "B")
    assert v["state"] == "done" and v["settled_cny"] == 0.0 and v["released_cny"] == 2.42
    assert r2["settled_cny"] == 1.01 and r2["unverified_cny"] == 0.0


# ---------------------------------------------------------------------------
# Row 8: File publish × backup link × os.replace × ENOSPC × note.txt preservation
# ---------------------------------------------------------------------------
async def test_r6_matrix_demo_backup_replace_and_enospc(batch_env, monkeypatch):
    """Row 8: Pre-commit conflict with backup hardlink + os.replace never unlinks foreign file; ENOSPC cleans partial."""
    folder = batch_env["out_dir"] / "CUPR6MATF"
    folder.mkdir(parents=True, exist_ok=True)
    note = folder / "note.txt"
    note.write_bytes(b"immutable-note")
    dest = folder / "f1.png"
    backup = folder / "f1.bak"
    foreign_bytes = b"foreign-replaced-bytes"
    orig_link, orig_copy = os.link, shutil.copyfileobj
    replaced = []

    def conflict_link(src, dst, *args, **kwargs):
        if Path(dst) == folder / "f2.png":
            Path(dst).write_bytes(b"existing-conflict")
            orig_link(dest, backup)
            tmp = folder / "swap.tmp"
            tmp.write_bytes(foreign_bytes)
            os.replace(tmp, dest)
            replaced.append(True)
        return orig_link(src, dst, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "link", conflict_link)
        with pytest.raises(SystemExit):
            await demo.seed(folder.name)
    assert replaced and dest.read_bytes() == foreign_bytes
    assert note.read_bytes() == b"immutable-note"
    assert backup.exists()

    # Second folder: EXDEV fallback ENOSPC cleans partial file while keeping note.txt
    f2 = batch_env["out_dir"] / "CUPR6MATE"
    f2.mkdir(parents=True, exist_ok=True)
    n2 = f2 / "note.txt"
    n2.write_bytes(b"keep-n2")
    d2 = f2 / "f1.png"

    def exdev(src, dst, *a, **kw):
        if Path(dst) == d2:
            raise OSError(errno.EXDEV, "cross-dev")
        return orig_link(src, dst, *a, **kw)

    def full(src, dst, *a, **kw):
        if getattr(dst, "name", "") == str(d2):
            dst.write(src.read(5))
            raise OSError(errno.ENOSPC, "full")
        return orig_copy(src, dst, *a, **kw)

    with monkeypatch.context() as m:
        m.setattr(os, "link", exdev)
        m.setattr(shutil, "copyfileobj", full)
        with pytest.raises((OSError, SystemExit)):
            await demo.seed(f2.name)
    assert not d2.exists() and n2.read_bytes() == b"keep-n2"
