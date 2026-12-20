"""Regression cases for PR 47. Fake providers, real web routes, graph writes and postproduction."""
import asyncio
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from config.settings import get_settings
from db.models import CostRecord
from layers.L3_visual import image_to_video as i2v
from layers.L3_visual.image_to_video import generate_clip as generate_with_retries
from layers.L3_visual.providers.base import VideoAttempt, VideoResult
from services.accounts import usage
from services.ecom import library
from services.generation import cost_ledger, graph_store, orchestrator
from tests.test_ecom_web import _png
from tests.test_stale_engine import completed
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


class Cut:
    def __init__(self, env, url):
        self.client = env["client"]
        self.store = env["store"]
        self.root = env["output_dir"]
        self.url = url
        self.id = url.split("/")[-1]
        self.cid = "web:" + self.id

    async def review(self):
        return (await self.store.get(self.cid)).payload["completed_review"]

    async def edit(self, index, **body):
        response = await self.client.patch(f"{self.url}/shots/{index}/script", json=body)
        assert response.status_code == 200, response.text
        assert str(self.root) not in response.text
        data = response.json()
        assert data["shot"] == data["project"]["shots"][index]
        return data

    async def plan(self):
        return (await self.client.get(self.url + "/refresh-plan")).json()["items"]

    async def refresh(self):
        plan = (await self.client.get(self.url + "/refresh-plan")).json()
        response = await self.client.post(self.url + "/refresh", json={"plan_id": plan["plan_id"]})
        assert response.status_code == 202, response.text
        assert (await self.client.get(self.url + "/graph-check")).json()["ok"]
        return (await self.client.get(self.url)).json()


@pytest.fixture
def pipeline_patch(web_env):
    # Undo spies before web_env uninstalls its fake providers, including on assertion failures.
    with pytest.MonkeyPatch.context() as patch:
        yield patch


@pytest_asyncio.fixture
async def cut(web_env, monkeypatch):
    url, product = await completed(web_env, monkeypatch)
    project = Cut(web_env, url)
    project.product = product
    return project


async def test_restore_author_text_prompts_pick_and_independent_changes(web_env, monkeypatch):
    c = web_env["client"]
    monkeypatch.setattr(get_settings(), "first_frame_strategy", "chain")
    pid = library.create_product({"title": "杯子"}, [("cup.png", _png())])["id"]
    base = "/api/v1/web/projects"
    created = await c.post(base, json={"theme": "咖啡", "product_ids": [pid]})
    cut = Cut(web_env, base + "/" + created.json()["id"])
    await c.post(cut.url + "/plans/2/select")
    await c.post(cut.url + "/clips/0/frames", json={"n": 2})
    await c.post(cut.url + "/clips/0/frames/pick", json={"n": 2})
    await c.post(cut.url + "/generate")
    for i in range(3):
        await c.post(f"{cut.url}/clips/{i}/review", json={"action": "continue"})
    original = (await c.get(cut.url)).json()["shots"][0]
    assert original["frame_pick"] == 2 and original["scene_summary"] != original["kling_prompt"]
    for field in ("scene_summary", "kling_prompt"):
        changed = await cut.edit(0, visual_prompt="落日下的咖啡店")
        assert changed["changed"] and not changed["project"]["final_stale"]
        assert changed["shot"]["script_stale"] and not changed["shot"]["frame_pick"]
        assert [x.get("index") for x in await cut.plan()] == [0, 1, 2, None]
        restored = (await cut.edit(0, visual_prompt=original[field]))["shot"]
        for key in ("scene_summary", "image_prompt", "kling_prompt", "frame_pick", "first_frame_url"):
            assert restored[key] == original[key]
        assert not await cut.plan()
    assert not (await cut.edit(0, visual_prompt=original["scene_summary"]))["changed"]
    await cut.edit(0, visual_prompt="新场景")
    library.update_product(pid, {}, [("cup.png", _png((30, 120, 110)))])
    back = (await cut.edit(0, visual_prompt=original["scene_summary"]))["shot"]
    assert not back["frame_pick"] and not back["script_stale"]
    assert (await cut.plan())[0]["reasons"] == ["subject"]


async def test_revert_after_reshoot_and_version_switch(cut):
    initial = (await cut.review())["enriched_clips"][2]
    await cut.edit(2, visual_prompt="新描述")
    second = (await cut.refresh())["shots"][2]
    await cut.edit(2, visual_prompt="临时改动")
    restored = (await cut.edit(2, visual_prompt="新描述"))["shot"]
    assert restored["kling_prompt"] == second["kling_prompt"]
    assert not await cut.plan()
    await cut.client.post(cut.url + "/clips/2/versions/1/select")
    assert (await cut.plan())[0]["reasons"] == ["script"]
    back = (await cut.edit(2, visual_prompt=initial["scene_summary"]))["shot"]
    assert back["image_prompt"] == initial["image_prompt"]
    assert [x["kind"] for x in await cut.plan()] == ["recompose"]


@pytest.mark.parametrize("stale", [False, True])
async def test_old_cut_tracks_first_narration_edit_and_undo(cut, stale):
    review = await cut.review()
    for key in ("composed_from", "composed_voice", "composed_captions", "final_version"):
        review.pop(key)
    for clip in review["enriched_clips"]:
        for take in clip["versions"]:
            del take["script"], take["visual"]
    review["final_stale"] = stale
    await cut.store.save(cut.cid, completed_review=review)
    assert (await cut.edit(1, narration="改过的旁白"))["project"]["final_stale"]
    items = await cut.plan()
    assert len(items) == 1 and items[0]["reasons"][-2:] == ["voice", "captions"]
    assert await graph_store.check(cut.id) == []
    await cut.edit(1, narration=review["enriched_clips"][1]["narration_segment"])
    assert bool(await cut.plan()) == stale
    assert "composed_from" not in await cut.review()


async def test_two_simultaneous_edits_cannot_overwrite_each_other(cut, monkeypatch):
    saving, resume = asyncio.Event(), asyncio.Event()
    save = cut.store.save

    async def pause(*args, **kw):
        saving.set()
        await resume.wait()
        return await save(*args, **kw)

    monkeypatch.setattr(cut.store, "save", pause)
    first = asyncio.create_task(cut.edit(0, narration="第一镜"))
    try:
        await asyncio.wait_for(saving.wait(), 3)
        response = await asyncio.wait_for(
            cut.client.patch(cut.url + "/shots/1/script", json={"narration": "第二镜"}), 3)
        assert response.status_code == 409
    finally:
        resume.set()
        await first
    after = await cut.edit(1, narration="第二镜")
    assert [s["narration_segment"] for s in after["project"]["shots"]][:2] == ["第一镜", "第二镜"]


@pytest.mark.parametrize("upstream", [False, True])
async def test_combined_product_script_and_chain_use_only_authored_prompts(cut, pipeline_patch, upstream):
    spy = AsyncMock(wraps=i2v.generate_clip)
    pipeline_patch.setattr(i2v, "generate_clip", spy)
    if upstream:
        await cut.edit(0, visual_prompt="转动镜头")
    await cut.edit(1, visual_prompt="蓝色咖啡杯")
    library.update_product(cut.product, {}, [("cup.png", _png((30, 120, 110)))])
    assert (await cut.plan())[int(upstream)]["reasons"] == ["script", "subject"] + (["chain"] if upstream else [])
    result = await cut.refresh()
    assert [call.kwargs["clip_no"] for call in spy.await_args_list] == ([1, 2, 3] if upstream else [2, 3])
    for key in ("image_prompt", "kling_prompt"):
        sent = spy.await_args_list[int(upstream)].kwargs[key]
        assert "蓝色咖啡杯" in sent and "user revision" not in sent
        assert "user revision" not in result["shots"][1][key]
    assert not await cut.plan()


async def test_clear_narration_never_uses_old_captioned_file(cut, pipeline_patch):
    old = Path((await cut.store.get(cut.cid)).payload["last_video_path"])
    contents = old.read_bytes()
    burn = AsyncMock()
    pipeline_patch.setattr(orchestrator.captions_mod, "burn_captions_from_word_timestamps", burn)
    mix = AsyncMock(wraps=orchestrator.mixer_mod.mix_simple)
    pipeline_patch.setattr(orchestrator.mixer_mod, "mix_simple", mix)
    compress = AsyncMock(wraps=orchestrator.editor_mod.compress)
    pipeline_patch.setattr(orchestrator.editor_mod, "compress", compress)
    for i in range(3):
        await cut.edit(i, narration="")
    await cut.edit(2, visual_prompt="变换画面")
    result = await cut.refresh()
    assert result["shots"][2]["current_version"] == 2
    assert not result["error"] and not await cut.plan()
    assert mix.await_args.kwargs["voiceover_path"] is None
    burn.assert_not_called()
    assert Path(compress.await_args.kwargs["input_path"]).name != "captioned.mp4"
    new = Path((await cut.store.get(cut.cid)).payload["last_video_path"])
    assert new != old and old.read_bytes() == contents != new.read_bytes()


@pytest.mark.parametrize("failure", ["voice", "captions", "mix"])
async def test_failed_composition_preserves_old_cut_and_pending_work(cut, pipeline_patch, failure):
    old = Path((await cut.store.get(cut.cid)).payload["last_video_path"])
    original = old.read_bytes()
    await cut.edit(0, narration="一条新旁白")
    pending = await cut.plan()
    with pipeline_patch.context() as patch:
        target = {
            "voice": (orchestrator.voiceover_mod, "synthesize_with_fallback"),
            "captions": (orchestrator.captions_mod, "burn_captions_from_word_timestamps"),
            "mix": (orchestrator.mixer_mod, "mix_simple"),
        }[failure]
        patch.setattr(*target, AsyncMock(side_effect=RuntimeError("provider down")))
        release, settle = AsyncMock(), AsyncMock()
        patch.setattr(usage, "release", release)
        patch.setattr(usage, "settle", settle)
        result = await cut.refresh()
        assert result["error"] and result["final_stale"] and await cut.plan() == pending
        assert old.read_bytes() == original
        assert (await cut.store.get(cut.cid)).payload["last_video_path"] == str(old)
        release.assert_awaited_once()
        settle.assert_not_called()
    assert not (await cut.refresh())["error"] and not await cut.plan()


async def test_first_cut_degraded_and_disabled_captions(web_env, monkeypatch):
    c = web_env["client"]
    base = "/api/v1/web/projects"
    cut = Cut(web_env, base + "/" + (await c.post(base, json={"theme": "首版失败"})).json()["id"])
    await c.post(cut.url + "/plans/1/select")
    await c.post(cut.url + "/generate")
    monkeypatch.setattr(get_settings(), "enable_burn_captions", False)
    with monkeypatch.context() as patch:
        patch.setattr(orchestrator.voiceover_mod, "synthesize_with_fallback", AsyncMock(side_effect=TimeoutError))
        for i in range(2):
            await c.post(f"{cut.url}/clips/{i}/review", json={"action": "continue"})
    assert (await cut.plan())[0]["reasons"] == ["voice"]
    assert not (await cut.refresh())["error"] and not await cut.plan()


async def test_artifact_retry_breaks_chain_and_counts_both_videos(cut, web_env, pipeline_patch):
    # Keep the real retry loop. web_env substitutes the image/video providers only.
    reports = iter([SimpleNamespace(reason="artifact"), None])
    pipeline_patch.setattr(i2v, "_inspect_video_text_artifacts", lambda path: next(reports))
    pipeline_patch.setattr(i2v, "inspect_text_artifacts", lambda path: SimpleNamespace(has_artifacts=False))
    backend = i2v.image_to_video
    seen = []

    async def measured(**kw):
        seen.append(Path(kw["image_path"]).name)
        out = await backend(**kw)
        out.cost_cny = 2.40
        out.cost_is_estimate = False
        return out

    pipeline_patch.setattr(i2v, "image_to_video", measured)
    pipeline_patch.setattr(i2v, "generate_clip", generate_with_retries)
    await cut.edit(2, visual_prompt="拉远镜头")
    price = (await cut.plan())[0]["cost_cny"]
    result = await cut.refresh()
    assert seen == ["tail_02.png", "clip_03_first_frame.png"]
    take = result["shots"][2]["versions"][-1]
    assert take["inputs"]["first_frame"] == take["first_frame_source"] == "fresh"
    assert take["chained_from"] is None and result["shots"][2]["first_frame_url"]
    async with web_env["session_factory"]() as db:
        row = (await db.execute(select(CostRecord).where(CostRecord.verified))).scalar_one()
        assert row.quoted_cny == Decimal(str(2 * price))
        assert row.actual_cny == Decimal("4.80")
    await cut.edit(1, visual_prompt="第二镜变动")
    assert [x.get("index") for x in await cut.plan()] == [1, None]
    back = await cut.client.post(cut.url + "/clips/2/versions/1/select")
    assert not back.json()["shots"][2]["first_frame_url"]
    assert "chain" in (await cut.plan())[1]["reasons"]


async def test_partial_usage_excluded_from_calibration(monkeypatch):
    record = AsyncMock()
    monkeypatch.setattr(cost_ledger, "record", record)
    result = VideoResult(url="", video_attempts=[
        VideoAttempt("kling", "m", 5, 2.4), VideoAttempt("kling", "m", 5, None)])
    await cost_ledger.record_video("web:example", result, "kling", 5)
    record.assert_awaited_once()
    assert record.await_args.kwargs["actual_cny"] is None


async def test_manual_recompose_failure_releases_only_its_hold(cut, monkeypatch):
    await cut.edit(1, narration="清晨的咖啡")
    with monkeypatch.context() as patch:
        patch.setattr(orchestrator.voiceover_mod, "synthesize_with_fallback", AsyncMock(side_effect=TimeoutError))
        reserve, release = AsyncMock(), AsyncMock()
        patch.setattr(usage, "reserve", reserve)
        patch.setattr(usage, "release", release)
        response = await cut.client.post(cut.url + "/recompose")
        assert response.status_code == 202
        kind, ref, amount = reserve.await_args.args
        assert kind == "recompose" and ref.startswith(cut.id + ":") and amount > 0
        release.assert_awaited_once_with(kind, ref)
        assert await cut.plan()


async def test_retry_respects_budget_and_preserves_original_tail(tmp_path, monkeypatch):
    from layers.L2_creative.style_engine import get_template

    tail = tmp_path / "tail.png"
    tail.write_bytes(b"fixture")
    video = AsyncMock(return_value=VideoResult(url="", provider="kling", cost_cny=2.4, cost_is_estimate=False))
    image = AsyncMock()
    monkeypatch.setattr(i2v, "image_to_video", video)
    monkeypatch.setattr(i2v, "generate_image", image)
    monkeypatch.setattr(i2v, "_inspect_video_text_artifacts", lambda path: SimpleNamespace(reason="artifact"))
    result = await generate_with_retries(
        image_prompt="coffee", kling_prompt="pan", output_path=str(tmp_path / "out.mp4"),
        style=get_template("hot_news_commentary"), first_frame_path=str(tail), retry_budget_cny=0,
    )
    video.assert_awaited_once()
    image.assert_not_called()
    assert result.first_frame_source == "chain" and len(result.video_attempts) == 1


async def test_quick_product_action_is_metadata_but_manual_feedback_is_a_prompt():
    clip = {"image_prompt": "cup", "kling_prompt": "tilt"}
    orchestrator.GenerationOrchestrator._add_revision(clip, "换成商品的新图")
    assert clip == {"image_prompt": "cup", "kling_prompt": "tilt"}
    orchestrator.GenerationOrchestrator._add_revision(clip, "暖色调")
    assert all(v.endswith("user revision: 暖色调") for v in clip.values())
