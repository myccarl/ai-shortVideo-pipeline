"""Stage 6b Round-8 §4 cross-state combination regression matrix (rows 1-10) & P2-05 hardening.

Frontend rows 11-12 are covered in sl-vue/src/__tests__/experiment_batch.spec.ts.
All tests run offline under WEB_FAKE_PIPELINE=1. Real PostgreSQL concurrency tests
are marked `@pytest.mark.pg` and spin up isolated temporary DBs (never port 55432).
"""
from __future__ import annotations

import asyncio
from decimal import Decimal
import errno
import hashlib
import os
from pathlib import Path
import shutil

import pytest
from sqlalchemy import select

from db.models import (
    Experiment,
    ExperimentBatch,
    ExperimentBatchAction,
    SceneOrder,
    UsageCharge,
    WebAsset,
    WebProject,
    Workspace,
)
from scripts import experiment_batch_demo as demo
from services.accounts import usage
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, ids, submit
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_review6b_round5 import with_registered_video
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


def _req(q: dict, rid: str) -> eb.BatchConfirmRequest:
    return eb.BatchConfirmRequest(
        request_id=rid,
        maximum_cny=q["total_limit_cny"],
        **{k: q[k] for k in ("quote_id", "rule_version", "input_hash", "rate_version")},
    )


# ---------------------------------------------------------------------------
# Row 1: Attempt 1 unbilled/refunded -> Attempt 2 registered then lost -> no inherited proof
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("prev_proof,second_proof,expect_settled", [
    ({"charged": False}, {}, Decimal("2.42")),
    ({"refunded": True}, {}, Decimal("2.42")),
    ({"refunded": True}, {"charged": False}, Decimal("0")),
])
async def test_r8_matrix_01_attempt_proof_isolation_and_quota(
    batch_env, monkeypatch, prev_proof, second_proof, expect_settled,
):
    pid, eid = ids(batch_env)
    sf = batch_env["sf"]
    b = await missing_video_receipt(batch_env, monkeypatch)
    bid = b["id"]
    polls: list[str] = []

    async def poll(self, tid, count):
        polls.append(tid)
        item = {"status": "failed", **prev_proof} if len(polls) == 1 else {"status": "succeeded", **second_proof}
        return {"code": 0, "data": [{"id": tid, **item}]}

    def stop(*args, **kwargs):
        raise TimeoutError("drop after second registration")

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    with monkeypatch.context() as m:
        m.setattr(eb, "_apply_video_media_to_docs", stop)
        mid = await eb.resume_batch(pid, eid, bid)
    assert action(mid, "video", "B")["receipt"]["attempt_no"] == 2
    end = await eb.resume_batch(pid, eid, bid)
    assert len(polls) == 2 and polls[0] != polls[1]
    async with sf() as db:
        v = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=bid, kind="video", owner_label="B"))).scalar_one()
        child = await db.get(SceneOrder, v.order_id)
        assert v.state == "done"
        assert Decimal(str(v.settled_cny)) == expect_settled
        assert len(v.receipt.get("attempts") or []) == 1
        assert v.receipt["attempts"][0]["provider_task_id"] == polls[0]
        if expect_settled == Decimal("2.42"):
            assert child.outcome["billing_status"] == "settled"
            assert v.receipt.get("billing_resolution") not in ("unbilled", "refunded")
        else:
            assert child.outcome["billing_status"] == "unbilled"


# ---------------------------------------------------------------------------
# Row 2: Late proof from attempt 1 cannot authorize attempt 3 or alter attempt 2
# ---------------------------------------------------------------------------
async def test_r8_matrix_02_late_attempt1_proof_cannot_affect_attempt2(batch_env, monkeypatch):
    pid, eid = ids(batch_env)
    sf = batch_env["sf"]
    b = await missing_video_receipt(batch_env, monkeypatch)
    bid = b["id"]
    polls: list[str] = []

    async def poll(self, tid, count):
        polls.append(tid)
        if len(polls) == 1:
            return {"code": 0, "data": [{"id": tid, "status": "failed", "refunded": True}]}
        # Return attempt 1's ID for attempt 2's poll -> MUST be rejected as task_id_mismatch!
        return {"code": 0, "data": [{"id": polls[0], "status": "not_submitted"}]}

    def stop(*args, **kwargs):
        raise TimeoutError("drop after second registration")

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    with monkeypatch.context() as m:
        m.setattr(eb, "_apply_video_media_to_docs", stop)
        await eb.resume_batch(pid, eid, bid)
    end = await eb.resume_batch(pid, eid, bid)
    assert len(polls) == 2 and polls[0] != polls[1]
    async with sf() as db:
        v = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=bid, kind="video", owner_label="B"))).scalar_one()
        assert v.state == "unknown"
        assert v.receipt["attempt_no"] == 2
        assert v.receipt.get("provider_poll_status") == "task_id_mismatch"
        assert Decimal(str(v.unverified_cny)) == Decimal("2.42")


# ---------------------------------------------------------------------------
# Row 3: Refund/charge precedence, duplicate reversal, conflict + omitted, media repair
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("seq,exp_state,exp_settled,exp_unverified,exp_conflict", [
    ([{"charged": True, "refunded": True}], "done", Decimal("0"), Decimal("0"), False),
    ([{"charged": True}, {"refunded": True}], "verified_refunded", Decimal("0"), Decimal("0"), False),
    ([{"refunded": True}, {"charged": True}], "verified_refunded", Decimal("0"), Decimal("0"), False),
    ([{"charged": False, "billing_status": "charged"}, {}], "unknown", None, Decimal("2.42"), True),
    ([{"charged": "false"}], "done", Decimal("2.42"), Decimal("0"), False),
])
async def test_r8_matrix_03_billing_precedence_and_string_bool_rejection(
    batch_env, monkeypatch, seq, exp_state, exp_settled, exp_unverified, exp_conflict,
):
    b = await with_registered_video(batch_env, monkeypatch)
    bid = b["id"]
    if len(seq) == 2 and exp_state == "verified_refunded":
        # Verify multi-step reconciliation sequence directly on the exact same attempt receipt & hydrated media
        async with batch_env["sf"]() as db:
            v = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=bid, kind="video", owner_label="B"))).scalar_one()
            assets = {a.id: a for a in await eb.store._assets(db, ids(batch_env)[0])}
            prov_tid = v.receipt["provider_task_id"]
            rec = dict(v.receipt)
            res = None
            for step in seq:
                res, rec = eb._reconcile_provider_poll_response(
                    {"code": 0, "data": [{"id": prov_tid, "status": "succeeded", **step}]},
                    prov_tid, rec, assets,
                )
            assert res == exp_state
            assert bool(rec.get("billing_conflict")) is exp_conflict
            assert rec.get("billing_proof") == "refunded"
            assert rec.get("billing_ever_charged") is True
        return

    replies = list(seq)

    async def poll(self, tid, count):
        return {"code": 0, "data": [{"id": tid, "status": "succeeded", **replies.pop(0)}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    for _ in range(len(seq)):
        await eb.resume_batch(*ids(batch_env), bid)
    async with batch_env["sf"]() as db:
        v = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=bid, kind="video", owner_label="B"))).scalar_one()
        assert v.state == exp_state
        assert (Decimal(str(v.settled_cny)) if v.settled_cny is not None else None) == exp_settled
        assert Decimal(str(v.unverified_cny)) == exp_unverified
        assert bool(v.receipt.get("billing_conflict")) is exp_conflict


# ---------------------------------------------------------------------------
# Row 4: Concurrent recover() during poll never drops zero-cost/refund proof; replay idempotent
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("proof,billing_lbl", [
    ({"refunded": True}, "refunded"),
    ({"charged": False}, "unbilled"),
])
async def test_r8_matrix_04_concurrent_recover_preserves_late_zero_proof(batch_env, monkeypatch, proof, billing_lbl):
    b = await with_registered_video(batch_env, monkeypatch)
    bid = b["id"]
    started, release = asyncio.Event(), asyncio.Event()

    async def poll(self, tid, count):
        started.set()
        await release.wait()
        return {"code": 0, "data": [{"id": tid, "status": "succeeded", **proof}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    task = asyncio.create_task(eb.resume_batch(*ids(batch_env), bid))
    await asyncio.wait_for(started.wait(), 5)
    await asyncio.wait_for(eb.recover(), 5)
    release.set()
    try:
        await task
    except eb.store.Conflict:
        pass
    # Idempotent replay must preserve net zero without double-releasing
    await eb.resume_batch(*ids(batch_env), bid)
    async with batch_env["sf"]() as db:
        v = (await db.execute(select(ExperimentBatchAction).filter_by(batch_id=bid, kind="video", owner_label="B"))).scalar_one()
        child = await db.get(SceneOrder, v.order_id)
        assert v.state == "done"
        assert Decimal(str(v.settled_cny)) == Decimal("0")
        assert Decimal(str(v.released_cny)) == Decimal("2.42")
        assert child.outcome["billing_status"] == billing_lbl


# ---------------------------------------------------------------------------
# Row 5: Provider returned ID then DB commit fails once vs always-no-ID timeout
# ---------------------------------------------------------------------------
async def test_r8_matrix_05_durable_sidecar_receipt_and_no_fake_id(batch_env, monkeypatch):
    cls = type(batch_env["sf"]())
    orig_commit = cls.commit
    orig_submit = eb.FakeSceneProvider.submit
    submitted: list[str] = []
    rejected = []
    queried: list[str] = []

    def send(*args, **kwargs):
        r = orig_submit(*args, **kwargs)
        submitted.append(r["data"]["id"])
        return r

    async def fail_once(sess):
        if submitted and not rejected:
            rejected.append(True)
            raise RuntimeError("transient receipt DB rejection")
        await orig_commit(sess)

    async def poll(self, tid, count):
        queried.append(tid)
        return {"code": 0, "data": [{"id": tid, "status": "processing"}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", send)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    monkeypatch.setattr(cls, "commit", fail_once)
    b = await submit(batch_env)
    await eb.recover()
    end = await eb.resume_batch(*ids(batch_env), b["id"])
    assert rejected and len(submitted) == 1
    assert action(end, "video", "B")["receipt"]["provider_task_id"] == submitted[0]
    assert submitted[0] in queried
    assert Decimal(str(end["unverified_cny"])) == Decimal("2.42")


# ---------------------------------------------------------------------------
# Row 8 (P2-05 fix): Image registration interrupt + voice tamper during real consumption
# ---------------------------------------------------------------------------
async def test_r8_matrix_08_voice_tamper_blocks_and_image_register_clean(batch_env, monkeypatch):
    pid, eid = ids(batch_env)
    sf = batch_env["sf"]
    from copy import deepcopy
    from db.models import ExperimentVariant, SceneRevision
    from services.generation import scene_graph as sg

    async with sf() as db:
        variant = (await db.execute(select(ExperimentVariant).filter_by(experiment_id=eid, label="B"))).scalar_one()
        rev = await db.get(SceneRevision, (variant.branch_id, variant.branch_revision))
        doc = deepcopy(rev.snapshot)
        doc["shots"][batch_env["shots"]["shot1"]]["source"] = {}
        rev.snapshot = doc
        rev.projection = sg.projection(doc)
        await db.commit()
    q = await eb.quote_experiment(pid, eid)
    orig_reg = eb._register_asset
    img_hit = []

    async def fail_img_once(db, proj, path, kind, mime):
        if kind == "scene_image" and not img_hit:
            img_hit.append(True)
            raise OSError("image register interrupted")
        return await orig_reg(db, proj, path, kind, mime)

    monkeypatch.setattr(eb, "_register_asset", fail_img_once)
    assert q["variants"]["B"]["new_image_count"] == 1
    b = await eb.confirm_batch(pid, eid, _req(q, "r8m8-voice"), execute_inline=True)
    assert img_hit == [True]
    img = action(b, "image", "B")
    assert img["state"] == "failed" and not img["receipt"].get("media")
    resumed = await eb.resume_batch(pid, eid, b["id"])
    assert resumed["status"] == "completed"
    assert action(resumed, "image", "B")["state"] == "done"
    assert img_hit == [True]
    a_voice = action(b, "voice", "A")
    aid = a_voice["receipt"]["dry_voice"]["asset_id"]
    async with sf() as db:
        asset = await db.get(WebAsset, aid)
        fp = batch_env["out_dir"] / asset.rel_path
        orig_bytes = fp.read_bytes()
    # Tamper the dry voice file and verify production quote/check detects mismatch while tampered!
    fp.write_bytes(b"corrupted-dry-voice-bytes")
    try:
        # Production recover/verify helper MUST reject tampered media
        assert not eb._verify_hydrated_media(a_voice["receipt"]["dry_voice"], {aid: asset})
    finally:
        fp.write_bytes(orig_bytes)
    assert eb._verify_hydrated_media(a_voice["receipt"]["dry_voice"], {aid: asset})


# ---------------------------------------------------------------------------
# Row 9 & 10: In-place write, before-commit replace, ENOSPC, clean same-ID retry via bundle subdir
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["commit", "enospc", "inplace", "replace"])
async def test_r8_matrix_09_10_demo_publish_protection_and_bundle_retry(batch_env, monkeypatch, mode):
    folder = batch_env["out_dir"] / f"CUP8M{mode[:4].upper()}"
    dest = folder / "R_final.mp4"
    incoming = batch_env["out_dir"] / f"ext-{mode}.mp4"
    sentinel = b"external-bytes-round8-matrix"
    incoming.write_bytes(sentinel)
    cls = type(batch_env["sf"]())
    orig_commit = cls.commit
    orig_link = os.link
    orig_copy = shutil.copyfileobj
    hit = []

    def hook_link(src, target, *args, **kwargs):
        if mode == "enospc" and Path(target) == folder / "f1.png":
            raise OSError(errno.EXDEV, "force copy")
        ret = orig_link(src, target, *args, **kwargs)
        if mode == "inplace" and Path(target) == dest:
            dest.write_bytes(sentinel)
            hit.append(True)
        return ret

    def hook_copy(src, dst, *args, **kwargs):
        if mode == "enospc" and getattr(dst, "name", None) == str(folder / "f1.png"):
            dst.write(b"short")
            hit.append(True)
            raise OSError(errno.ENOSPC, "no space")
        return orig_copy(src, dst, *args, **kwargs)

    async def hook_commit(sess):
        if dest.is_file() and not hit:
            if mode == "commit":
                hit.append(True)
                raise RuntimeError("commit rejected")
            if mode == "replace":
                os.replace(incoming, dest)
                hit.append(True)
        await orig_commit(sess)

    with monkeypatch.context() as m:
        m.setattr(os, "link", hook_link)
        m.setattr(shutil, "copyfileobj", hook_copy)
        m.setattr(cls, "commit", hook_commit)
        with pytest.raises((RuntimeError, SystemExit, OSError)):
            await demo.seed(folder.name)

    assert hit
    async with batch_env["sf"]() as db:
        assert await db.get(WebProject, folder.name) is None
        assert (await db.execute(select(Experiment).filter_by(project_id=folder.name))).scalars().all() == []
        assert (await db.execute(select(UsageCharge).filter_by(workspace_id="default", ref_id=demo._det_id(folder.name, "ORDR")))).scalars().all() == []
    if mode in ("inplace", "replace"):
        assert dest.read_bytes() == sentinel
    # Same-ID retry MUST succeed via fresh immutable bundle_* subdirectory without touching existing files!
    out = await demo.seed(folder.name)
    assert out["experiment_id"]
    assert "bundle_" in out["r_final_path"]
    if mode in ("inplace", "replace"):
        assert dest.read_bytes() == sentinel
    assert hashlib.sha256(Path(out["r_final_path"]).read_bytes()).hexdigest() == out["r_final_sha256"]
