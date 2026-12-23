"""Stage 6b independent checks. Only the isolated batch_env, no external renderer."""
import asyncio
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from config.settings import get_settings
from db.models import ExperimentBatch, SceneOrder, SceneBranch, SceneRevision, Workspace
from scripts import experiment_batch_demo as demo
from services.generation import experiment_batch as eb, scene_graph as sg
from services.generation import scene_store as store, scene_render, take_budget
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


def ids(env):
    return env["project_id"], env["exp_id"]


async def submit(env, req_id="request-1", q=None):
    q = q or await eb.quote_experiment(*ids(env))
    req = eb.BatchConfirmRequest(
        request_id=req_id, maximum_cny=q["total_limit_cny"],
        **{k: q[k] for k in ("quote_id", "input_hash", "rule_version", "rate_version")},
    )
    return await eb.confirm_batch(*ids(env), req, execute_inline=True)


async def fail_at(env, label, kind, exc=RuntimeError, event="before_submit"):
    def fault(stage, bid, key, meta):
        if stage == event and meta["owner"] == label and meta["kind"] == kind:
            raise exc("offline fault")

    eb.set_fault_hook(fault)
    try:
        return await submit(env)
    finally:
        eb.set_fault_hook(None)


def action(batch, kind, label):
    return next(a for a in batch["actions"] if a["kind"] == kind and a["owner_label"] == label)


async def test_rendered_revisions_ready(batch_env):
    b = await submit(batch_env)
    assert b["status"] == "completed"
    failures = {}
    for label, v in b["outcome"]["variants"].items():
        g = await store.read(batch_env["project_id"], v["branch_id"], v["branch_revision"])
        if not g["ready"]:
            failures[label] = g["planned"]
    print("AUDIT readiness", failures)
    assert failures == {}


@pytest.mark.parametrize("label", ["B", "A"])
async def test_resume_uses_already_paid_media(batch_env, label):
    first = await fail_at(batch_env, label, "post")
    assert first["status"] == "partial_failed"
    paid = action(first, "video" if label == "B" else "voice", label)
    assert paid["state"] == "done"
    b = await eb.resume_batch(*ids(batch_env), first["id"])
    post = action(b, "post", label)
    print("AUDIT resume", label, b["status"], post["state"], str(post["receipt"].get("error", ""))[:150])
    assert b["status"] == "completed"
    if label == "B":
        expected = paid["receipt"]["media"]["asset_id"]
        actual = post["receipt"]["timeline"]["clips"][0]["asset_id"]
        print("AUDIT B paid vs timeline", expected, actual, "same_as_R",
              b["outcome"]["variants"]["B"]["sha256"] == store._hash(Path(batch_env["r_final_path"])))
        assert expected == actual
    else:
        assert len(eb.get_tts_call_log()) == 1


async def test_unknown_does_not_allow_rebuy(batch_env):
    b = await fail_at(batch_env, "B", "video", eb.UnverifiedError, "after_submit_no_receipt")
    assert b["status"] == "unverified" and b["unverified_cny"] > 0
    try:
        new = await submit(batch_env, req_id="request-2")
    except store.Conflict:
        return
    old_vid, new_vid = [action(x, "video", "B") for x in (b, new)]
    print("AUDIT unknown vs new", b["unverified_cny"], new["settled_cny"],
          old_vid["action_key"] == new_vid["action_key"], old_vid["task_id"], new_vid["task_id"])
    assert new_vid["task_id"] == old_vid["task_id"]


async def test_worker_exit_can_be_recovered(batch_env):
    with pytest.raises(asyncio.CancelledError):
        await fail_at(batch_env, "B", "video", asyncio.CancelledError, "after_submit_no_receipt")
    await take_budget.recover()
    await scene_render.recover()
    from services.generation.web_notifier import mark_interrupted_projects
    await mark_interrupted_projects()
    async with batch_env["sf"]() as db:
        stuck = (await db.execute(select(ExperimentBatch))).scalar_one()
        bid = stuck.id
    b = await eb.cancel_batch(*ids(batch_env), bid)
    print("AUDIT worker exit, restart and cancel", b["status"], action(b, "video", "B")["state"], b["frozen_cny"])
    if b["status"] != "unverified":
        assert (await eb.resume_batch(*ids(batch_env), bid))["status"] == "unverified"


async def test_resume_only_needs_released_delta(batch_env):
    q = await eb.quote_experiment(*ids(batch_env))
    async with batch_env["sf"]() as db:
        ws = await db.get(Workspace, "default")
        ws.monthly_budget_cny = Decimal("0.27") + Decimal(str(q["total_limit_cny"]))
        await db.commit()
    b = await fail_at(batch_env, "B", "video")
    assert b["status"] == "partial_failed"
    current = await eb.quote_experiment(*ids(batch_env))
    print("AUDIT budget", b["settled_cny"], b["released_cny"], current["workspace_remaining_cny"])
    assert current["workspace_remaining_cny"] == b["released_cny"]
    assert (await eb.resume_batch(*ids(batch_env), b["id"]))["status"] == "completed"


async def test_original_branch_edit_is_preserved(batch_env):
    q = await eb.quote_experiment(*ids(batch_env))
    v = q["variants"]["B"]
    shot = batch_env["shots"]["shot1"]
    await store.command(batch_env["project_id"], v["branch_id"], sg.Command(
        revision=v["branch_revision"], request_id="edit-1", action="edit", shot_id=shot, visual="保留用户手动更改"))
    try:
        b = await submit(batch_env, q=q)
    except store.Conflict:
        return
    async with batch_env["sf"]() as db:
        branch = await db.get(SceneBranch, v["branch_id"])
        latest = (await db.execute(select(SceneRevision).filter_by(branch_id=branch.id, revision=branch.head))).scalar_one()
        print("AUDIT edit", v["branch_revision"], branch.head, b["status"], latest.snapshot["shots"][shot]["visual"])
        assert latest.snapshot["shots"][shot]["visual"] == "保留用户手动更改"


async def test_child_order_provenance(batch_env):
    b = await submit(batch_env)
    assert b["status"] == "completed"
    async with batch_env["sf"]() as db:
        orders = (await db.execute(select(SceneOrder))).scalars().all()
        children = {o.id for o in orders if (o.quote or {}).get("parent_hold")}
        print("AUDIT orders", len(orders), "children", len(children))
        assert action(b, "video", "B")["order_id"] in children


async def test_take_budget_accounts_for_batch(batch_env, monkeypatch):
    b = await submit(batch_env)
    assert b["status"] == "completed"
    cap = round(0.27 + b["settled_cny"], 2)
    monkeypatch.setattr(get_settings(), "project_budget_cny", cap)
    review = dict(final_version=1, enriched_clips=[
        dict(duration_sec=4, scene_summary="蓝杯", narration_segment="杯子", versions=[])])
    q = await take_budget.quote(batch_env["project_id"], review, 0, "regenerate", "", 1, 0)
    print("AUDIT 4c cap, spent, remaining, quote, affordable", cap, q["spent_cny"], q["project_remaining_cny"],
          q["total_cny"], q["affordable"])
    assert q["project_remaining_cny"] == 0 and not q["affordable"]


async def test_studio_disabled_blocks_creation(batch_env, monkeypatch):
    q = await eb.quote_experiment(*ids(batch_env))
    monkeypatch.setattr(get_settings(), "scene_studio_workspaces", "")
    with pytest.raises(LookupError):
        b = await submit(batch_env, q=q)
        print("AUDIT studio off", b["status"], b["settled_cny"])


async def test_demo_protects_existing_files(batch_env):
    sentinel = batch_env["out_dir"] / "CUPSAFE" / "f1.png"
    sentinel.parent.mkdir()
    sentinel.write_bytes(b"existing local content")
    try:
        await demo.seed("CUPSAFE")
    except SystemExit:
        pass
    print("AUDIT old f1.png", sentinel.stat().st_size, sentinel.read_bytes()[:10])
    assert sentinel.read_bytes() == b"existing local content"


async def test_demo_rejects_missing_media(batch_env):
    Path(batch_env["r_final_path"]).unlink()
    with pytest.raises(SystemExit):
        result = await demo.seed(batch_env["project_id"])
        print("AUDIT missing R", result["ok"], result["reused"])


async def test_renewal_needs_reconfirmation_for_increased_rate(batch_env, monkeypatch):
    b = await fail_at(batch_env, "B", "video")
    assert b["status"] == "partial_failed"
    cfg = get_settings()
    monkeypatch.setattr(cfg, "kling30_usd_per_sec", cfg.kling30_usd_per_sec * 2)
    q = await eb.quote_experiment(*ids(batch_env))
    new_price = next(a["limit_cny"] for a in q["actions"] if a["kind"] == "video")
    prior = action(b, "video", "B")["limit_cny"]
    assert new_price > prior
    try:
        updated = await eb.resume_batch(*ids(batch_env), b["id"])
    except store.Conflict:
        return
    video = action(updated, "video", "B")
    print("AUDIT resume after rate increase", prior, new_price, updated["status"], video["settled_cny"])
    assert video["state"] != "done"


async def test_negative_tts_rate_rejected(batch_env, monkeypatch):
    monkeypatch.setattr(get_settings(), "tts_cost_cny_per_char", -0.1)
    try:
        q = await eb.quote_experiment(*ids(batch_env))
    except ValueError:
        return
    v = next(a for a in q["actions"] if a["kind"] == "voice")
    print("AUDIT negative rate", v["limit_cny"], q["total_limit_cny"], q["can_confirm"])
    assert not q["can_confirm"]


async def test_history_excludes_unrelated_output(batch_env):
    q = await eb.quote_experiment(*ids(batch_env))
    async with batch_env["sf"]() as db:
        parent = (await db.execute(select(SceneOrder).filter_by(branch_id=batch_env["branch_r"]))).scalar_one()
        db.add(SceneOrder(
            id="OTHER", workspace_id=parent.workspace_id, project_id=parent.project_id,
            branch_id=parent.branch_id, revision=parent.revision, request_id="other-output",
            request_hash="c" * 64, status="completed", quote={**parent.quote, "total_cny": 1.23},
            outcome={"settled_cny": 1.23, "unverified_cny": 0,
                     "final": {"asset_id": "NOTTHEBASELINE", "sha256": "f" * 64}}, actions=[],
        ))
        await db.commit()
    after = await eb.quote_experiment(*ids(batch_env))
    print("AUDIT R history before/after unrelated render",
          q["known_history_subtotal_cny"], after["known_history_subtotal_cny"])
    assert q["known_history_subtotal_cny"] == after["known_history_subtotal_cny"]


async def test_dry_index_keeps_multiple_texts_for_same_shot(batch_env):
    async with batch_env["sf"]() as db:
        parent = (await db.execute(select(SceneOrder).filter_by(branch_id=batch_env["branch_r"]))).scalar_one()
        dry = parent.outcome["dry_voices"]
        # Both MP3s are real files. Simulate the same shot using a different line of R in another revision.
        alt = {**dry[1], "shot_id": dry[0]["shot_id"]}
        other = SceneOrder(
            id="OTHER", workspace_id=parent.workspace_id, project_id=parent.project_id,
            branch_id=parent.branch_id, revision=parent.revision, request_id="alternate-voice",
            request_hash="d" * 64, status="completed", quote=parent.quote,
            outcome={"dry_voices": [alt]}, actions=[], created_at=parent.created_at,
        )
        assets = {a.id: a for a in await store._assets(db, parent.project_id)}
        cache = eb._dry_voice_index([parent, other], assets)
        expected = {d["asset_id"] for d in (dry[0], alt)}
        actual = {v["asset_id"] for v in cache.values() if v["shot_id"] == alt["shot_id"]}
        print("AUDIT same shot voice keys", len(expected), len(actual))
        assert actual == expected


async def test_missing_first_frame_blocks_resume(batch_env):
    b = await fail_at(batch_env, "B", "video")
    assert b["status"] == "partial_failed"
    (batch_env["out_dir"] / batch_env["project_id"] / "f1.png").unlink()
    denied = await batch_env["client"].post(batch_env["base"] + "/quote", json={})
    assert denied.status_code in (409, 422)
    try:
        result = await eb.resume_batch(*ids(batch_env), b["id"])
    except (ValueError, store.Conflict):
        return
    video = action(result, "video", "B")
    print("AUDIT missing first frame quote, resume, charged",
          denied.status_code, result["status"], video["settled_cny"])
    assert video["state"] != "done"


async def test_timeout_after_submit_does_not_release_amount(batch_env):
    b = await fail_at(batch_env, "B", "video", TimeoutError, "after_submit_no_receipt")
    v = action(b, "video", "B")
    print("AUDIT timeout with task id", v["task_id"], v["state"], v["unverified_cny"], v["released_cny"])
    assert v["state"] == "unknown" and v["unverified_cny"] == v["limit_cny"]
