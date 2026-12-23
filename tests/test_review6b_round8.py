"""Round 8 independent checks. Only local test fixtures, never contact a model."""
import asyncio
from decimal import Decimal
import errno
from hashlib import sha256
import os
from pathlib import Path
import shutil

import pytest
from sqlalchemy import select

from db.models import Experiment, ExperimentBatch, ExperimentBatchAction, SceneOrder, WebAsset, WebProject
from scripts import experiment_batch_demo as demo
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, ids
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_review6b_round5 import with_registered_video
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("previous", [{"charged": False}, {"refunded": True}])
async def test_attempt_one_zero_cost_is_not_attempt_two_proof(batch_env, monkeypatch, previous):
    b = await missing_video_receipt(batch_env, monkeypatch)
    polls = []

    async def poll(self, task_id, count):
        polls.append(task_id)
        item = {"status": "failed", **previous} if len(polls) == 1 else {"status": "succeeded"}
        return {"code": 0, "data": [{"id": task_id, **item}]}

    def interrupt(*args, **kwargs):
        raise TimeoutError("lost after second registration")

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    with monkeypatch.context() as m:
        m.setattr(eb, "_apply_video_media_to_docs", interrupt)
        mid = await eb.resume_batch(*ids(batch_env), b["id"])
    v2 = action(mid, "video", "B")
    assert v2["state"] == "unknown" and v2["receipt"]["attempt_no"] == 2
    end = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(end, "video", "B")
    assert len(polls) == 2 and polls[0] != polls[1]
    print("R8 attempts", previous, polls, v["receipt"].get("billing_resolution"),
          v["settled_cny"], end["settled_cny"], v["receipt"].get("attempts"))
    # A task with no such response must not inherit a previous refund or non-billing certificate.
    assert v["receipt"].get("billing_resolution") not in ("refunded", "unbilled")
    assert v["state"] == "unknown" or v["settled_cny"] == 2.42


@pytest.mark.parametrize("proof", [{"charged": True, "refunded": True},
                                  {"charged": True, "billing_status": "refunded"}])
async def test_paid_then_refunded_in_same_final_receipt(batch_env, monkeypatch, proof):
    b = await with_registered_video(batch_env, monkeypatch)

    async def poll(self, task_id, count):
        return {"code": 0, "data": [{"id": task_id, "status": "succeeded", **proof}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    end = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(end, "video", "B")
    print("R8 paid-refunded", proof, v["state"], v["receipt"].get("billing_proof"),
          v["settled_cny"], end["settled_cny"])
    assert not v["settled_cny"]


@pytest.mark.parametrize("proof", [{"refunded": True}, {"charged": False}])
async def test_concurrent_recovery_must_not_discard_actual_poll(batch_env, monkeypatch, proof):
    b = await with_registered_video(batch_env, monkeypatch)
    started, release = asyncio.Event(), asyncio.Event()

    async def poll(self, tid, count):
        started.set()
        await release.wait()
        return {"code": 0, "data": [{"id": tid, "status": "succeeded", **proof}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    pending = asyncio.create_task(eb.resume_batch(*ids(batch_env), b["id"]))
    try:
        await asyncio.wait_for(started.wait(), 5)
        await asyncio.wait_for(eb.recover(), 5)
    finally:
        release.set()
    try:
        await pending
    except eb.store.Conflict:
        pass
    async with batch_env["sf"]() as db:
        row = await db.get(ExperimentBatch, b["id"])
        v = (await db.execute(select(ExperimentBatchAction).filter_by(
            batch_id=b["id"], kind="video", owner_label="B"))).scalar_one()
        print("R8 concurrent proof", proof, row.status, v.state, v.settled_cny,
              v.receipt.get("billing_proof"), row.settled_cny)
        assert not v.settled_cny


@pytest.mark.parametrize("scenario", ["in_place", "before_commit"])
async def test_final_changed_during_publication(batch_env, monkeypatch, scenario):
    folder = batch_env["out_dir"] / "CUP8FINAL"
    dest = folder / "R_final.mp4"
    incoming = batch_env["out_dir"] / "incoming.mp4"
    other = b"external output after publish"
    incoming.write_bytes(other)
    old_link = os.link
    cls = type(batch_env["sf"]())
    real_commit = cls.commit
    switched = []

    def link(src, target, *args, **kwargs):
        ret = old_link(src, target, *args, **kwargs)
        if scenario == "in_place" and Path(target) == dest:
            dest.write_bytes(other)
            switched.append(True)
        return ret

    async def commit(s):
        if scenario == "before_commit" and dest.exists() and not switched:
            os.replace(incoming, dest)
            switched.append(True)
        return await real_commit(s)

    with monkeypatch.context() as m:
        m.setattr(os, "link", link)
        m.setattr(cls, "commit", commit)
        try:
            out = await demo.seed(folder.name)
        except (SystemExit, RuntimeError, ValueError, eb.store.Conflict):
            out = None
    async with batch_env["sf"]() as db:
        project = await db.get(WebProject, folder.name)
        exps = (await db.execute(select(Experiment).filter_by(project_id=folder.name))).scalars().all()
    print("R8 replaced", scenario, bool(switched), bool(out), bool(project), len(exps),
          dest.stat().st_size if dest.exists() else None)
    if switched:
        assert dest.read_bytes() == other
        assert not out and not exps and not project
    elif out:
        assert sha256(Path(out["r_final_path"]).read_bytes()).hexdigest() == out["r_final_sha256"]


@pytest.mark.parametrize("mode", ["commit", "enospc"])
async def test_retry_clean_seed_after_unambiguous_failure(batch_env, monkeypatch, mode):
    folder = batch_env["out_dir"] / "CUP8RETRY"
    cls = type(batch_env["sf"]())
    orig_commit = cls.commit
    link, copy = os.link, shutil.copyfileobj

    async def reject(s):
        if (folder / "R_final.mp4").exists():
            raise RuntimeError("transaction rejected before commit")
        await orig_commit(s)

    def fail_link(src, dest, *args, **kwargs):
        if Path(dest) == folder / "f1.png":
            raise OSError(errno.EXDEV, "cross-device")
        return link(src, dest, *args, **kwargs)

    def fail_copy(src, dest, *args, **kwargs):
        if getattr(dest, "name", None) == str(folder / "f1.png"):
            dest.write(b"short")
            raise OSError(errno.ENOSPC, "no space")
        return copy(src, dest, *args, **kwargs)

    with monkeypatch.context() as m:
        if mode == "commit":
            m.setattr(cls, "commit", reject)
        else:
            m.setattr(os, "link", fail_link)
            m.setattr(shutil, "copyfileobj", fail_copy)
        with pytest.raises((RuntimeError, SystemExit, OSError)):
            await demo.seed(folder.name)
    async with batch_env["sf"]() as db:
        assert await db.get(WebProject, folder.name) is None
    files = [p for p in folder.glob("*") if p.is_file()]
    print("R8 retry", mode, len(files), sum(f.stat().st_size for f in files))
    try:
        result = await demo.seed(folder.name)
    except SystemExit as exc:
        pytest.fail(f"same-id retry blocked: {exc}")
    assert result["experiment_id"]


async def test_received_provider_id_survives_one_failed_commit(batch_env, monkeypatch):
    from tests.test_review6b_independent import submit
    cls = type(batch_env["sf"]())
    commit = cls.commit
    dispatch = eb.FakeSceneProvider.submit
    submitted = []
    rejected = []
    queried = []

    def send(*args, **kwargs):
        response = dispatch(*args, **kwargs)
        submitted.append(response["data"]["id"])
        return response

    async def interrupt(session):
        if submitted and not rejected:
            rejected.append(True)
            raise RuntimeError("one rejected receipt transaction")
        await commit(session)

    async def poll(self, task_id, count):
        queried.append(task_id)
        return {"code": 0, "data": [{"id": task_id, "status": "processing"}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", send)
    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    monkeypatch.setattr(cls, "commit", interrupt)
    b = await submit(batch_env)
    await eb.recover()
    end = await eb.resume_batch(*ids(batch_env), b["id"])
    video = action(end, "video", "B")
    print("R8 rejected receipt", submitted, video["receipt"].get("provider_task_id"),
          queried, video["state"], end["unverified_cny"])
    assert rejected and len(submitted) == 1
    assert video["receipt"].get("provider_task_id") == submitted[0] and submitted[0] in queried


async def test_same_attempt_billing_conflict_needs_actual_resolution(batch_env, monkeypatch):
    b = await with_registered_video(batch_env, monkeypatch)
    replies = [{"charged": False, "billing_status": "charged"}, {}]

    async def poll(self, tid, count):
        return {"code": 0, "data": [{"id": tid, "status": "succeeded", **replies.pop(0)}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    first = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(first, "video", "B")
    assert v["state"] == "unknown" and v["receipt"].get("billing_conflict")
    end = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(end, "video", "B")
    print("R8 conflict then omitted", v["state"], v["receipt"].get("billing_conflict"),
          v["settled_cny"], end["unverified_cny"])
    assert v["state"] == "unknown" and v["unverified_cny"] == 2.42
