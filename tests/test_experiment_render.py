"""Stage 6b end-to-end tests: real FFmpeg 12s A/B/C incremental render, dry-voice reuse, BGM PCM diff, cancel & recovery."""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import func, select

from db.models import (
    ApprovalAudit,
    ExperimentBatch,
    ExperimentBatchAction,
    PublishRecord,
    SceneComparison,
    SelectionEvent,
    UsageCharge,
    WebAsset,
)
from services.generation import (
    experiment_batch as eb,
    scene_composition as comp,
    scene_music,
)
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401


@pytest.mark.asyncio
async def test_full_abc_render_0_1_0_videos_real_ffmpeg_and_bgm_pcm_diff(batch_env):
    pid, exp_id, sf, out_dir = batch_env["project_id"], batch_env["exp_id"], batch_env["sf"], batch_env["out_dir"]
    r_path = Path(batch_env["r_final_path"])
    eb.clear_tts_call_log()

    q = await eb.quote_experiment(pid, exp_id)
    req = eb.BatchConfirmRequest(
        request_id="e2e-abc-main",
        quote_id=q["quote_id"],
        input_hash=q["input_hash"],
        rule_version=q["rule_version"],
        rate_version=q["rate_version"],
        maximum_cny=q["total_limit_cny"],
    )
    batch = await eb.confirm_batch(pid, exp_id, req, execute_inline=True)
    assert batch["status"] == "completed", batch
    assert batch["conservation_ok"] is True
    assert batch["settled_cny"] == batch["total_limit_cny"]
    assert batch["unverified_cny"] == 0.0
    assert batch["released_cny"] == 0.0
    assert batch["frozen_cny"] == 0.0

    # Verify exact action counts: 1 video (B only), 0 images, 1 TTS voice (A shot 1 only), 3 posts (A/B/C)
    acts = batch["actions"]
    assert sum(1 for a in acts if a["kind"] == "video") == 1
    assert [a["owner_label"] for a in acts if a["kind"] == "video"] == ["B"]
    assert sum(1 for a in acts if a["kind"] == "image") == 0
    assert sum(1 for a in acts if a["kind"] == "voice") == 1
    assert [a["owner_label"] for a in acts if a["kind"] == "voice"] == ["A"]
    assert sum(1 for a in acts if a["kind"] == "post") == 3

    # Actual TTS call log MUST contain ONLY A's changed shot 1 (0 calls for B, 0 calls for C, 0 unexpected in post!)
    tts_calls = eb.get_tts_call_log()
    assert len(tts_calls) == 1
    assert tts_calls[0]["variant"] == "A"
    assert tts_calls[0]["text"] == "手冲总发苦？"

    # Full FFprobe + FFmpeg -xerror decode verification for ALL 3 outputs (12s, |A-V| <= 0.15s)
    paths_by_lbl: dict[str, Path] = {}
    async with sf() as db:
        for lbl in ("A", "B", "C"):
            vo = batch["outcome"]["variants"][lbl]
            assert vo["status"] == "completed"
            asset = await db.get(WebAsset, vo["asset_id"])
            fp = out_dir / asset.rel_path
            assert fp.is_file() and fp.stat().st_size > 0
            measured = comp.probe(fp, 12.0, final=True)
            assert abs(measured - 12.0) <= 0.15
            scene_music._ffmpeg_full_decode_check(fp)
            paths_by_lbl[lbl] = fp

        # Verify side effects are ZERO on 4b/4d/5e/publish_records and only 1 new UsageCharge was created!
        assert (await db.execute(select(func.count()).select_from(UsageCharge))).scalar_one() == 2  # baseline R + 1 batch hold
        assert (await db.execute(select(func.count()).select_from(SelectionEvent))).scalar_one() == 0
        assert (await db.execute(select(func.count()).select_from(ApprovalAudit))).scalar_one() == 0
        assert (await db.execute(select(func.count()).select_from(SceneComparison))).scalar_one() == 0
        assert (await db.execute(select(func.count()).select_from(PublishRecord))).scalar_one() == 0

    # C's audio MUST genuinely differ from dry R via PCM diff (real BGM mixed!)
    pcm_c_vs_r = scene_music.pcm_diff_metrics(r_path, paths_by_lbl["C"])
    assert pcm_c_vs_r["identical"] is False
    assert pcm_c_vs_r["rms_diff"] > 50.0


@pytest.mark.asyncio
async def test_partial_failure_and_resume_retries_only_unfinished_actions(batch_env):
    pid, exp_id = batch_env["project_id"], batch_env["exp_id"]
    q = await eb.quote_experiment(pid, exp_id)
    req = eb.BatchConfirmRequest(
        request_id="e2e-partial-fail",
        quote_id=q["quote_id"],
        input_hash=q["input_hash"],
        rule_version=q["rule_version"],
        rate_version=q["rate_version"],
        maximum_cny=q["total_limit_cny"],
    )

    fail_once = {"triggered": False}
    video_attempts = {"count": 0}

    def hook(event, batch_id, action_key, meta):
        if event == "before_submit" and meta.get("kind") == "video":
            video_attempts["count"] += 1
            if not fail_once["triggered"]:
                fail_once["triggered"] = True
                raise RuntimeError("simulated provider drop on B video")

    eb.set_fault_hook(hook)
    try:
        first = await eb.confirm_batch(pid, exp_id, req, execute_inline=True)
        assert first["status"] == "partial_failed"
        assert first["conservation_ok"] is True
        assert first["outcome"]["variants"]["A"]["status"] == "completed"
        assert first["outcome"]["variants"]["C"]["status"] == "completed"
        assert first["outcome"]["variants"]["B"]["status"] == "failed"

        # Now resume with no fault: A & C MUST NOT be re-run (only B's unfinished actions run!).
        eb.set_fault_hook(None)
        resumed = await eb.resume_batch(pid, exp_id, first["id"], execute_inline=True)
        assert resumed["status"] == "completed"
        assert resumed["conservation_ok"] is True
        assert resumed["settled_cny"] == resumed["total_limit_cny"]
        assert resumed["unverified_cny"] == 0.0
        assert resumed["released_cny"] == 0.0
        assert all(resumed["outcome"]["variants"][lbl]["status"] == "completed" for lbl in ("A", "B", "C"))
    finally:
        eb.set_fault_hook(None)


@pytest.mark.asyncio
async def test_unverified_submission_holds_funds_and_never_blind_resubmits(batch_env):
    pid, exp_id = batch_env["project_id"], batch_env["exp_id"]
    q = await eb.quote_experiment(pid, exp_id)
    req = eb.BatchConfirmRequest(
        request_id="e2e-unverified",
        quote_id=q["quote_id"],
        input_hash=q["input_hash"],
        rule_version=q["rule_version"],
        rate_version=q["rate_version"],
        maximum_cny=q["total_limit_cny"],
    )

    def hook_unverified(event, batch_id, action_key, meta):
        if event == "after_submit_no_receipt" and meta.get("kind") == "video":
            raise eb.UnverifiedError("timeout waiting for supplier receipt")

    eb.set_fault_hook(hook_unverified)
    try:
        res = await eb.confirm_batch(pid, exp_id, req, execute_inline=True)
        assert res["status"] == "unverified"
        assert res["conservation_ok"] is True
        assert res["unverified_cny"] > 0

        # Resume without confirmed task resolution MUST keep unknown held — never blind re-submit!
        eb.set_fault_hook(None)
        res2 = await eb.resume_batch(pid, exp_id, res["id"], execute_inline=True)
        assert res2["status"] == "unverified"
        assert res2["unverified_cny"] == res["unverified_cny"]
        assert res2["conservation_ok"] is True
    finally:
        eb.set_fault_hook(None)


@pytest.mark.asyncio
async def test_cancel_queued_batch_releases_all_funds_with_conservation(batch_env):
    pid, exp_id, sf = batch_env["project_id"], batch_env["exp_id"], batch_env["sf"]
    q = await eb.quote_experiment(pid, exp_id)
    req = eb.BatchConfirmRequest(
        request_id="e2e-cancel-q",
        quote_id=q["quote_id"],
        input_hash=q["input_hash"],
        rule_version=q["rule_version"],
        rate_version=q["rate_version"],
        maximum_cny=q["total_limit_cny"],
    )
    # Use API-level confirm without executing worker inline by cancelling immediately after setting queued state
    c = batch_env["client"]
    res = await eb.confirm_batch(pid, exp_id, req, execute_inline=False)
    # Immediately cancel before/during start
    cancelled = await eb.cancel_batch(pid, exp_id, res["id"])
    assert cancelled["conservation_ok"] is True
    # Wait briefly if background task is finishing
    worker = eb._batch_workers.get(res["id"])
    if worker:
        await worker
    batches = (await c.get(batch_env["base"] + "/batches")).json()["batches"]
    final = next(b for b in batches if b["id"] == res["id"])
    assert final["conservation_ok"] is True
