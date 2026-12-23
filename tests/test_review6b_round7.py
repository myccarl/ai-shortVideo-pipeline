"""Seventh independent review. Isolated batch_env only. No real model calls."""
from decimal import Decimal
import errno
from hashlib import sha256
import os
from pathlib import Path
import shutil

import pytest
from sqlalchemy import select

from db.models import ExperimentBatch, ExperimentBatchAction, SceneOrder, WebAsset, WebProject, Workspace
from scripts import experiment_batch_demo as demo
from services.accounts import usage
from services.generation import experiment_batch as eb
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import action, ids
from tests.test_review6b_round3 import missing_video_receipt
from tests.test_review6b_round5 import with_registered_video
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("proof", [{"charged": False}, {"refunded": True}])
async def test_free_receipt_outlives_temporary_media_failure(batch_env, monkeypatch, proof):
    b = await with_registered_video(batch_env, monkeypatch)
    vid = action(b, "video", "B")["receipt"]["media"]
    async with batch_env["sf"]() as db:
        file = batch_env["out_dir"] / (await db.get(WebAsset, vid["asset_id"])).rel_path
    original = file.read_bytes()
    assert sha256(original).hexdigest() == vid["sha256"]
    replies = [proof, {}]

    async def poll(self, tid, count):
        return {"code": 0, "data": [{"id": tid, "status": "succeeded", **replies.pop(0)}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    try:
        file.write_bytes(b"offline corruption")
        mid = await eb.resume_batch(*ids(batch_env), b["id"])
    finally:
        file.write_bytes(original)
    result = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(result, "video", "B")
    print("R7 proof", proof, action(mid, "video", "B")["state"], v["state"],
          v["settled_cny"], result["settled_cny"], v["receipt"].get("billing_resolution"))
    assert not v["settled_cny"]


async def test_no_stale_child_after_not_submitted_and_quota_refusal(batch_env, monkeypatch):
    b = await missing_video_receipt(batch_env, monkeypatch)
    async with batch_env["sf"]() as db:
        (await db.get(Workspace, "default")).monthly_budget_cny = Decimal("3.69")
        await db.commit()

    async def poll(self, tid, count):
        return {"code": 0, "data": [{"id": tid, "status": "not_submitted"}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "poll", poll)
    with pytest.raises(usage.QuotaExceeded):
        await eb.resume_batch(*ids(batch_env), b["id"])
    async with batch_env["sf"]() as db:
        saved = await db.get(ExperimentBatch, b["id"])
        v = (await db.execute(select(ExperimentBatchAction).filter_by(
            batch_id=b["id"], owner_label="B", kind="video"))).scalar_one()
        child = await db.get(SceneOrder, v.order_id)
        print("R7 quota", saved.status, saved.unverified_cny, v.state, v.unverified_cny,
              child.status, child.outcome.get("unverified_cny"), child.outcome.get("task_id"))
        assert not child.outcome["unverified_cny"] and child.status != "unverified"


@pytest.mark.parametrize("failure", ["commit_link", "commit_copy", "disk_full"])
async def test_shared_path_changed_after_final_check(batch_env, monkeypatch, failure):
    folder = batch_env["out_dir"] / "CUP7CLEAN"
    path = folder / "f1.png"
    incoming = batch_env["out_dir"] / "incoming.png"
    incoming.write_bytes(b"new independent content")
    replaced = []
    link, copy, unlink = os.link, shutil.copyfileobj, Path.unlink
    session_type = type(batch_env["sf"]())
    commit = session_type.commit

    def intercept_link(src, dest, *args, **kwargs):
        if Path(dest) == path and failure != "commit_link":
            raise OSError(errno.EXDEV, "simulate exclusive copy")
        return link(src, dest, *args, **kwargs)

    def intercept_copy(src, dest, *args, **kwargs):
        if failure == "disk_full" and getattr(dest, "name", None) == str(path):
            dest.write(b"partial")
            raise OSError(errno.ENOSPC, "disk full")
        return copy(src, dest, *args, **kwargs)

    async def reject(session):
        if (folder / "R_final.mp4").exists():
            raise RuntimeError("db rejected commit")
        return await commit(session)

    def on_unlink(p, *args, **kwargs):
        if p == path and not replaced:
            os.replace(incoming, path)
            replaced.append(True)
        return unlink(p, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "link", intercept_link)
        m.setattr(shutil, "copyfileobj", intercept_copy)
        m.setattr(session_type, "commit", reject)
        m.setattr(Path, "unlink", on_unlink)
        with pytest.raises((RuntimeError, SystemExit, OSError)):
            await demo.seed(folder.name)
    print("R7 foreign", failure, bool(replaced), path.exists(), incoming.exists())
    assert (path if replaced else incoming).read_bytes() == b"new independent content"


async def test_publish_cannot_claim_different_shared_final(batch_env, monkeypatch):
    folder = batch_env["out_dir"] / "CUP7SWAP"
    dest = folder / "R_final.mp4"
    incoming = batch_env["out_dir"] / "other.mp4"
    incoming.write_bytes(b"foreign, not an mp4")
    link = os.link
    staged = []

    def replace(src, dst, *args, **kwargs):
        result = link(src, dst, *args, **kwargs)
        if Path(dst) == dest:
            staged.append(sha256(Path(src).read_bytes()).hexdigest())
            os.replace(incoming, dest)
        return result

    monkeypatch.setattr(os, "link", replace)
    try:
        seed = await demo.seed(folder.name)
    except (RuntimeError, SystemExit, eb.store.Conflict, ValueError):
        async with batch_env["sf"]() as db:
            assert await db.get(WebProject, folder.name) is None
        return
    print("R7 publish", staged, seed["r_final_sha256"], dest.stat().st_size, seed["experiment_id"])
    assert seed["r_final_sha256"] in staged
    assert dest.read_bytes() == b"foreign, not an mp4"


@pytest.mark.parametrize("phase", ["submit", "poll"])
async def test_json_false_is_not_numeric_success(batch_env, monkeypatch, phase):
    from tests.test_review6b_independent import submit

    sent = []
    original = eb.FakeSceneProvider.submit

    def count(self, payload, key):
        sent.append(key)
        response = original(self, payload, key)
        if phase == "submit":
            response["code"] = False
        return response

    async def invalid(self, tid, count):
        return {"code": False, "data": [{"id": tid, "status": "not_submitted"}]}

    monkeypatch.setattr(eb.FakeSceneProvider, "submit", count)
    if phase == "submit":
        end = await submit(batch_env)
    else:
        b = await missing_video_receipt(batch_env, monkeypatch)
        monkeypatch.setattr(eb.FakeSceneProvider, "poll", invalid)
        end = await eb.resume_batch(*ids(batch_env), b["id"])
    v = action(end, "video", "B")
    print("R7 false-code", phase, len(sent), v["state"], v["settled_cny"], end["unverified_cny"])
    assert len(sent) == 1 and v["state"] == "unknown" and not v["settled_cny"]
