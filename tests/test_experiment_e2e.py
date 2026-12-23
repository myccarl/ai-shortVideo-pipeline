import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import select

from layers.L2_creative.structure_library import experiment_preferences
from services.accounts import context
from services.feedback import experiment_import as imp, experiment_report as report
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_experiment_import import confirm, prepare, upload
from tests.test_experiment_delivery import registration
from tests.test_review6b_round13 import pg_batch_env  # noqa: F401
from tests.test_review6b_independent import action, fail_at, ids
from tests.test_web_api import web_env  # noqa: F401


@pytest_asyncio.fixture
async def owner(batch_env):
    token = context.set_current(context.Principal("default",user_id="demo6b"))
    try:
        yield batch_env
    finally:
        context.reset_current(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalidate",["revoke","undo","correction","publication"])
async def test_publish_import_freeze_and_revoke(owner,monkeypatch,invalidate):
    env = owner
    pubs = await prepare(env,monkeypatch)
    key = ids(env)
    imported = await confirm(env,upload())
    response = await report.read(*key)
    assert not response["history"]
    result = response["current"]
    decision = result["decision"]
    assert decision["winner"]=="B" and decision["gap_pp"]==6 and decision["relative_pp"]["B"]==9
    assert result["most_views"]==["C"] and result["simulated"] and result["suggestion"]
    assert result["rows"]["B"]["shots"][0]["frame"]
    assert result["rows"]["B"]["cost"]["total_cny"] is not None
    assert (await report.read(*key))["current"]==result
    rid = (await report.freeze(*key,report.Freeze(request_id="freeze",evidence_hash=result["evidence_hash"])))["id"]
    assert (await report.freeze(*key,report.Freeze(request_id="same",evidence_hash=result["evidence_hash"])))["id"]==rid
    scope = dict(category="手冲杯",style="product",platform="douyin",account="demo-6b")
    async def preferences(**changes):
        async with env["sf"]() as db:
            return await experiment_preferences(db,**{**scope,"simulated":True,**changes})
    assert not await preferences()
    req = report.Review(request_id="approve",reason="认可差异",category=scope["category"],style=scope["style"])
    await report.review(*key,rid,"approve",req)
    assert not await preferences(simulated=False)
    assert not await preferences(account="another")
    assert not await preferences(category="wrong")
    token = context.set_current(context.Principal("default",user_id="other"))
    try:
        assert not await preferences()
        with pytest.raises(LookupError):
            await report.review(*key,rid,"revoke",req)
    finally:
        context.reset_current(token)
    assert not (await confirm(env,upload()))["inserted"]
    entry, = await preferences()
    assert entry["evidence_id"]==rid and entry["preference"]==result["suggestion"] and entry["structure"]
    if invalidate=="undo":
        await imp.undo(*key,imp.Undo(import_id=imported["import_id"],reason="撤销数据",request_id="undo"))
    elif invalidate=="correction":
        await confirm(env,upload(["ITEM2,11000,35%,5.6%"]),corrections=[2],reason="更正指标")
    elif invalidate=="publication":
        await report.pub.register(*key,report.pub.Withdrawal(request_id="withdraw",publication_id=pubs["B"]["id"],
                                   status="deleted",reason="删帖",version=1))
    else:
        await report.review(*key,rid,"revoke",report.Review(request_id="revoke",reason="撤回"))
    assert not await preferences()
    after = await report.read(*key)
    frozen, = after["history"]
    assert frozen["report"] == result
    assert frozen["invalidated"] or frozen["approval"]=="revoked"
    assert after["audit"][0]["result"]["approval"]=="approved"


@pytest.mark.asyncio
@pytest.mark.pg
async def test_pg_parallel_freeze_one_evidence(pg_batch_env, monkeypatch):
    env = pg_batch_env
    token = context.set_current(context.Principal("default", user_id="demo6b"))
    try:
        await prepare(env, monkeypatch)
        await confirm(env, upload())
        key = ids(env)
        result = (await report.read(*key))["current"]
        assert result["decision"]["winner"] == "B" and result["suggestion"]
        first, second = await asyncio.gather(*(report.freeze(
            *key, report.Freeze(request_id=str(i), evidence_hash=result["evidence_hash"])
        ) for i in (1, 2)))
        assert first == second
        frozen, = (await report.read(*key))["history"]
        assert frozen["report"] == result
    finally:
        context.reset_current(token)


@pytest.mark.asyncio
async def test_observed_primary_cannot_be_replaced_by_editing_in_place(owner, monkeypatch):
    pubs = await prepare(owner, monkeypatch)
    key = ids(owner)
    await confirm(owner, upload())
    b = pubs["B"]
    for i, changes in enumerate([dict(item_id="new-item"), dict(item_id=None),
                                 dict(account="elsewhere", primary=False), dict(platform="other"),
                                 dict(published_at="2026-10-01T09:00:00+08:00")]):
        with pytest.raises(report.Conflict, match="主发布"):
            await report.pub.register(*key, registration(
                b["manifest"], request_id=f"change-{i}", publication_id=b["id"],
                version=1, reason="改绑", **changes))
    assert (await report.read(*key))["current"]["rows"]["B"]["publication"] == b
    amended = await report.pub.register(*key, registration(
        b["manifest"], request_id="supplement", publication_id=b["id"], item_id="fixed",
        primary=False, version=1, reason="原绑定有误，不参与排名"))
    assert amended["binding_version"] == 2 and not amended["primary"]
    assert not (await report.read(*key))["current"]["decision"]["winner"]


@pytest.mark.asyncio
async def test_cannot_pick_best_repost_or_hide_missing_receipt(owner, monkeypatch):
    pubs = await prepare(owner, monkeypatch)
    key = ids(owner)
    await confirm(owner, upload())
    b = pubs["B"]
    await report.pub.register(*key, registration(b["manifest"], request_id="demote", primary=False,
                              publication_id=b["id"], version=1, reason="改为补充"))
    with pytest.raises(report.Conflict, match="主发布"):
        await report.pub.register(*key, registration(b["manifest"], request_id="swap", item_id="other"))
    async with owner["sf"]() as db:
        post = (await db.execute(select(report.ExperimentBatchAction).filter_by(
            kind="post", owner_label="A"
        ))).scalar_one()
        post.receipt = {}
        await db.commit()
    view = (await report.read(*key))["current"]
    cost = view["rows"]["A"]["cost"]
    assert cost["total_cny"] is None and cost["known_cny"] is not None and cost["missing"]
    assert not view["decision"]["winner"]


@pytest.mark.asyncio
async def test_offline_acceptance_with_partial_resume(owner, monkeypatch):
    """Opt-in export contains only synthetic inputs, verified media and scoped receipts."""
    key = ids(owner)
    cfg = report.experiments.get_settings()
    for field in ("experiment_import_workspaces", "experiment_insight_workspaces"):
        monkeypatch.setattr(cfg, field, "default")
    first = await fail_at(owner, "B", "post")
    assert first["status"] == "partial_failed" and first["conservation_ok"]
    done = await report.batch.resume_batch(*key, first["id"])
    assert done["status"] == "completed" and done["conservation_ok"] and done["is_simulated"]
    paid = action(first, "video", "B")
    assert paid["state"] == "done" and action(done, "video", "B")["task_id"] == paid["task_id"]
    experiment = await report.experiments.get_experiment(*key)
    files = {}
    for variant in experiment["variants"]:
        manifest, stream = await report.pub.delivery(*key, variant["id"], download=True)
        with stream:
            video = stream.read()
        assert hashlib.sha256(video).hexdigest() == manifest["sha256"] and manifest["simulated"]
        files[manifest["label"] + ".mp4"] = video
        await report.pub.register(*key, registration(manifest))
    bad = await imp.upload(*key, upload(["UNKNOWN,100,20%,1%", "ITEM1,-1,310%,4%"]))
    assert all(r["state"] == "invalid" for r in bad["rows"]) and not await imp.history(*key)
    good = upload()
    preview = await imp.upload(*key, good)
    assert [r["label"] for r in preview["rows"]] == list("RABC")
    assert (await confirm(owner, good))["inserted"] == 4
    assert (await confirm(owner, upload()))["inserted"] == 0
    current = (await report.read(*key))["current"]
    assert current["decision"]["winner"] == "B" and current["most_views"] == ["C"]
    frozen = await report.freeze(*key, report.Freeze(request_id="freeze", evidence_hash=current["evidence_hash"]))
    rid = frozen["id"]
    await report.review(*key, rid, "approve", report.Review(
        request_id="approve", category="手冲杯", style="product", reason="仅限离线演示"))
    scope = dict(category="手冲杯", style="product", platform="douyin", account="demo-6b")
    async with owner["sf"]() as db:
        assert not await experiment_preferences(db, **scope)
        entry, = await experiment_preferences(db, **scope, simulated=True)
        assert entry["evidence_id"] == rid
    await report.review(*key, rid, "revoke", report.Review(request_id="revoke", reason="演示完成"))
    async with owner["sf"]() as db:
        assert not await experiment_preferences(db, **scope, simulated=True)
    history = await report.read(*key)
    assert [e["result"]["approval"] for e in history["audit"]] == ["approved", "revoked"]
    if export := os.getenv("PHASE6_EVIDENCE_DIR"):
        folder = Path(export)
        folder.mkdir(parents=True, exist_ok=False)
        files["sample.csv"] = base64.b64decode(good.content)
        evidence = dict(simulated=True, real_samples=0, provider_spend_cny=0,
                        failed_state=first["status"], resumed_state=done["status"],
                        paid_video_task=paid["task_id"], settled_cny=done["settled_cny"],
                        actions=[{k:v for k,v in a.items() if k != "receipt"} for a in done["actions"]],
                        invalid=bad["rows"], mapping=preview["rows"], report=history, approved_example=entry)
        files["evidence.json"] = json.dumps(evidence, ensure_ascii=False, indent=2).encode()
        for name, data in files.items():
            (folder / name).write_bytes(data)
