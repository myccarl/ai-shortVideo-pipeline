"""Frame picker contract with isolated workspaces, fixtures and no vendor calls."""
import asyncio
from collections import Counter
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from config.settings import get_settings
from db.models import CostRecord
from layers.L3_visual import image_to_video as i2v
from layers.L3_visual.image_to_video import generate_first_frame_options
from layers.L3_visual.providers.base import ImageResult, ProviderSpecError
from services.accounts import usage
import api.account_api as account_api
from tests.test_workspaces import _customer
from services.ecom import library
from services.generation import frame_review as fr
from tests.test_ecom_web import _png
from tests.test_product_subjects import create, pipeline_spy as pipeline_spy, product
from tests.test_web_api import web_env as web_env

pytestmark = pytest.mark.asyncio


async def setup(env):
    c = env["client"]
    pid = product()
    url = await create(c, pid)
    assert (await c.post(url + "/plans/1/select")).is_success
    return c, pid, url, url + "/clips/0/frames"


async def shot(c, url):
    return (await c.get(url)).json()["shots"][0]


async def test_four_pick_and_replay(web_env, pipeline_spy):
    c, _, url, frames = await setup(web_env)
    reserve = AsyncMock(wraps=usage.reserve)
    pipeline_spy.setattr(usage, "reserve", reserve)
    body = {"n": 4, "request_id": "four"}
    r = (await c.post(frames, json=body)).json()
    batch = url + "/frame-batches/" + r["batch_id"]
    assert (await c.post(frames, json=body)).json()["replayed"]
    assert (await c.post(frames, json={**body, "n": 2})).status_code == 409
    for _ in range(2):
        data = await shot(c, url)
        detail = await c.get(batch)
        assert detail.json()["status"] == "done" and "path" not in detail.text
        assert data["frame_ranking"] == {"order": [3, 1], "recommended": 3, "tied": []}
        assert not data["frame_pick"]
    assert reserve.await_count == 1
    options = data["frame_options"]
    assert len({o["candidate_id"] for o in options}) == 4
    a, b, d, e = [o["evaluation"] for o in options]
    assert b["total"] > d["total"] > a["total"] and b["status"] == e["status"] == "blocked"
    assert d["total"] == 82.5 and "商品不符" in b["reasons"][0] and e["artifact"]
    before = (await c.get(url)).json()["cost"]["estimated_total_cny"]
    for n in (3, 0, 1):
        assert (await c.post(frames + "/pick", json={"n": n})).is_success
        assert (await shot(c, url))["frame_pick"] == n
    assert (await c.post(frames + "/pick", json={"n": 2, "candidate_id": options[0]["candidate_id"]})).status_code == 404
    assert (await c.get(url)).json()["cost"]["estimated_total_cny"] < before
    web_env["app"].include_router(account_api.router)
    _, auth = await _customer(c, "隔离工作区", "framebuyer")
    for path in (batch, url, options[0]["url"]):
        assert (await c.get(path, headers=auth)).status_code == 404
    for stale in ({"frame_picks": [3, 0]}, {"estimated_total_cny": before}):
        assert (await c.post(url + "/generate", json=stale)).status_code == 409
    assert (await c.post(url + "/generate", json={"frame_picks": [1, 0]})).status_code == 202
    inputs = (await shot(c, url))["versions"][0]["inputs"]
    assert inputs["frame_recommended"] == 3 and inputs["frame_match"] is False
    assert inputs["first_frame"] == "picked:#1" and inputs["frame_candidate_id"] == options[0]["candidate_id"]


async def test_partial_all_failed_and_cached_tie(web_env, pipeline_spy):
    c, _, url, frames = await setup(web_env)
    generator = i2v.generate_first_frame_options
    release = AsyncMock(wraps=usage.release)
    pipeline_spy.setattr(usage, "release", release)

    async def generate(*args, **kwargs):
        records = await generator(*args, **kwargs)
        for r in records:
            Path(r["path"]).write_bytes(_png())
        return [r for r in records if r["n"] not in (2, 4, 5, 6)]

    pipeline_spy.setattr(i2v, "generate_first_frame_options", generate)
    for n, status, missing in [(4, "partial", [2, 4]), (2, "failed", [5, 6]), (1, "done", [])]:
        assert (await c.post(frames, json={"n": n})).is_success
        data = await shot(c, url)
        batch = data["frame_batch"]
        assert batch["status"] == status and batch["failed"] == missing
        assert data["frame_ranking"]["recommended"] is None
    release.assert_awaited_once()
    assert [o["n"] for o in data["frame_options"]] == [1, 3, 7]
    assert data["frame_ranking"]["tied"] == [1, 3, 7]
    assert [o["evaluation"]["source"] for o in data["frame_options"]] == ["simulated", "cache", "cache"]
    await c.post(frames, json={"n": 1, "note": "微距"})
    assert (await shot(c, url))["frame_options"][-1]["evaluation"]["source"] == "simulated"


@pytest.mark.parametrize(("charges", "total"), [
    ([0.3264, 0], 0.3264), ([0], 0), ([None], None), ([0.3264, None], None),
])
async def test_frame_provider_charges(web_env, pipeline_spy, charges, total):
    c, _, url, frames = await setup(web_env)
    pipeline_spy.setattr(get_settings(), "image_cost_cny", 0.37)
    pipeline_spy.setattr(get_settings(), "visual_image_provider", "hopbase")
    costs = iter(charges)

    async def generate(**kwargs):
        path = kwargs["output_path"]
        Path(path).write_bytes(_png())
        return ImageResult(url=path, cost_cny=next(costs))

    pipeline_spy.setattr(i2v, "generate_first_frame_options", generate_first_frame_options)
    pipeline_spy.setattr(i2v, "generate_image", generate)
    pipeline_spy.setattr(fr, "inspect", AsyncMock(return_value=(False, 80, 80, [80], None, [], 0)))
    assert (await c.post(frames, json={"n": len(charges)})).is_success
    data = await shot(c, url)
    options = data["frame_options"]
    assert [o["actual_cny"] for o in options] == charges
    assert [o["estimated_cny"] for o in options] == [0.37] * len(charges)
    assert [o["cost_cny"] for o in options] == [0.37 if charge is None else charge for charge in charges]
    assert data["frame_batch"]["image_estimate_cny"] == 0.37 * len(charges)
    assert data["frame_batch"]["image_actual_cny"] == total
    async with web_env["session_factory"]() as db:
        rows = (await db.execute(select(CostRecord).filter_by(kind="frame", provider="hopbase"))).scalars().all()
        assert all(row.quoted_cny == Decimal("0.37") for row in rows)
        assert Counter((row.actual_cny, row.verified) for row in rows) == Counter(
            (Decimal(str(charge)) if charge is not None else None, charge is not None) for charge in charges
        )


async def test_frame_spec_error_reaches_project_and_batch_without_charge(web_env, pipeline_spy):
    c, _, url, frames = await setup(web_env)
    reason = "当前后端只支持文生图，不能使用参考图"
    generate = AsyncMock(side_effect=ProviderSpecError(reason))
    release = AsyncMock(wraps=usage.release)
    settle = AsyncMock(wraps=usage.settle)
    # Run the real candidate loop, not the web fixture's prebuilt batch.
    pipeline_spy.setattr(i2v, "generate_first_frame_options", generate_first_frame_options)
    pipeline_spy.setattr(i2v, "generate_image", generate)
    pipeline_spy.setattr(usage, "release", release)
    pipeline_spy.setattr(usage, "settle", settle)

    response = await c.post(frames, json={"n": 4, "request_id": "unsupported"})
    assert response.status_code == 202
    batch_id = response.json()["batch_id"]
    project = (await c.get(url)).json()
    assert project["error"] == reason
    batch = project["shots"][0]["frame_batch"]
    assert batch["status"] == "failed" and batch["spec_error"] == reason
    assert batch["failed"] == [1, 2, 3, 4]
    assert not project["shots"][0]["frame_options"]
    generate.assert_awaited_once()
    release.assert_awaited_once_with("frame_options", batch_id)
    settle.assert_not_awaited()


async def test_price_content_edit_and_late_result(web_env, pipeline_spy):
    c, pid, url, frames = await setup(web_env)
    await c.post(frames, json={"n": 1})
    await c.post(frames + "/pick", json={"n": 1})
    library.update_product(pid, {"price": "88"})
    assert (await shot(c, url))["frame_ranking"]["recommended"] == 1
    evaluate = fr.evaluate

    async def late(*args):
        library.update_product(pid, {}, [("cup.png", _png((30, 210, 170)))])
        return await evaluate(*args)

    pipeline_spy.setattr(fr, "evaluate", late)
    await c.post(frames, json={"n": 1})
    data = await shot(c, url)
    assert data["frame_batch"]["status"] == "stale"
    assert data["frame_pick"] == 1 and data["frame_pick_stale"]
    assert all(o["stale"] for o in data["frame_options"]) and not data["frame_ranking"]["order"]
    assert (await c.post(frames + "/pick", json={"n": 2})).status_code == 409
    assert (await c.post(url + "/generate")).status_code == 409
    assert (await c.post(frames, json={"n": 1})).status_code == 409
    assert (await c.post(url + "/products/refresh")).is_success
    await c.post(frames, json={"n": 1})
    assert (await shot(c, url))["frame_ranking"]["order"] == [3]
    edited = await c.patch(url + "/shots/0", json={"visual_prompt": "杯子特写"})
    assert "image_paths" not in edited.text and not edited.json()["shot"]["frame_ranking"]["order"]


async def test_real_adapters_separate_roles_and_require_all_checks(tmp_path, monkeypatch):
    photo = str(tmp_path / "photo.png")
    Path(photo).write_bytes(_png())
    item = dict(id="1", title="杯", version="a", image_paths=[photo])
    frame = {"path": photo, "n": 1}
    monkeypatch.setattr(fr.text_artifact_guard, "call_glm4v", lambda *_: '{"has_artifacts":false,"confidence":1}')
    monkeypatch.setattr(fr.llm_client, "call_glm4v", lambda *_: '{"match":90,"quality":80}')
    check = AsyncMock(side_effect=[(10, ""), (6, ""), (None, "private"), (9, "")])
    monkeypatch.setattr(fr.visual, "score_consistency", check)
    face = Mock(return_value=0.9)
    monkeypatch.setattr(fr.validators, "face_similarity", face)
    result = await fr.evaluate(frame, "杯", [item, dict(item, id="2", title="壶")], None)
    face.assert_not_called()
    assert result["total"] == 83 and result["status"] == "blocked" and "壶" in result["reasons"][0]
    assert result["actual_cny"] is None and result["calls"] == 4
    assert result["estimated_cny"] == get_settings().frame_review_call_cost_cny * 4
    invalid = await fr.evaluate(frame, "", [item], None)
    assert invalid["status"] == "manual" and invalid["total"] is None and "private" not in str(invalid)
    good = await fr.evaluate(frame, "", [item], photo)
    assert good["character"] == 90 and good["status"] == "eligible"
    face.assert_called_once_with(photo, photo, strict=True)
    monkeypatch.setattr(fr.llm_client, "call_glm4v", lambda *_: '{"match":false,"quality":101}')
    monkeypatch.setattr(fr.text_artifact_guard, "call_glm4v", lambda *_: "")
    bad = await fr.evaluate(frame, "", [], None)
    assert bad["artifact"] is None and bad["total"] is None and not bad["valid"]

    async def timeout(*_):
        raise asyncio.TimeoutError()

    monkeypatch.setattr(fr.visual, "score_consistency", timeout)
    result = await fr.evaluate(frame, "", [item], None)
    assert "商品核对超时" in result["reasons"] and result["status"] == "manual"


async def test_budget_and_off_switch(web_env, pipeline_spy):
    c, _, url, frames = await setup(web_env)
    assert (await c.post(frames, json={"n": 1, "estimated_cost_cny": 0})).status_code == 409
    pipeline_spy.setattr(get_settings(), "project_budget_cny", .01)
    assert (await c.post(frames, json={"n": 1})).status_code == 402
    pipeline_spy.setattr(get_settings(), "project_budget_cny", 0)
    pipeline_spy.setattr(get_settings(), "frame_review_enabled", False)
    assert (await c.post(frames, json={"n": 1})).is_success
    data = await shot(c, url)
    assert not data["frame_ranking"] and data["frame_options"][0]["evaluation"] is None
    assert (await c.post(frames + "/pick", json={"n": 1})).is_success


async def test_fingerprint_scope_role_settings_and_frozen_bytes(web_env, pipeline_spy):
    c, pid, url, frames = await setup(web_env)
    await c.post(frames, json={"n": 1})
    base = (await shot(c, url))["frame_batch"]["base_hash"]
    project_id = url.split("/")[-1]
    review = (await web_env["store"].get("web:" + project_id)).payload["prepared_storyboard"]
    clip = review["enriched_clips"][0]
    assert fr.fingerprint(project_id, 0, review, clip) == base
    assert fr.fingerprint("other", 0, review, clip) != base
    assert fr.fingerprint(project_id, 1, review, clip) != base
    assert fr.fingerprint(project_id, 0, review, dict(clip, shot_params={"size": "detail"})) != base
    ref = Path(review["subjects"][0]["image_paths"][0])
    assert fr.fingerprint(project_id, 0, dict(review, character_ref_path=str(ref)), clip) != base
    ref.write_bytes(_png((30, 55, 80)))
    assert not (await shot(c, url))["frame_ranking"]["order"]
    pipeline_spy.setattr(get_settings(), "kling_image_version", "test-other")
    assert fr.fingerprint(project_id, 0, review, clip) != base


async def test_image_generator_defers_scoring_and_preserves_gaps(tmp_path, monkeypatch):
    style = Mock(aspect_ratio="9:16")
    style.enrich_image_prompt.side_effect = lambda text: text

    async def generate(**kwargs):
        if kwargs["output_path"].endswith("v2.png"):
            raise RuntimeError("offline")
        Path(kwargs["output_path"]).write_bytes(_png())

    monkeypatch.setattr(i2v, "generate_image", generate)
    detector = Mock()
    monkeypatch.setattr(fr.validators, "composite_score", detector)
    monkeypatch.setattr(i2v, "inspect_text_artifacts", detector)
    records = await i2v.generate_first_frame_options(
        "杯", n=4, style=style, output_dir=str(tmp_path), clip_no=1, review_externally=True,
    )
    assert [r["n"] for r in records] == [1, 3, 4]
    detector.assert_not_called()


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("partial", [False, True])
async def test_spec_error_stops_candidates_without_losing_successes(tmp_path, monkeypatch, automatic, partial):
    style = Mock(aspect_ratio="9:16")
    style.enrich_image_prompt.side_effect = lambda text: text
    error = ProviderSpecError("Unsupported reference image")
    target = tmp_path / "first.png"

    async def make(**kwargs):
        if partial and generate.await_count == 1:
            Path(kwargs["output_path"]).write_bytes(_png())
            return
        raise error

    generate = AsyncMock(side_effect=make)
    monkeypatch.setattr(i2v, "generate_image", generate)
    monkeypatch.setattr(i2v, "inspect_text_artifacts", Mock(return_value=Mock(has_artifacts=False)))
    monkeypatch.setattr(fr.validators, "composite_score", Mock(return_value=Mock(composite_score=0.9)))
    if automatic:
        work = i2v._first_frame_from_candidates(
            4, prompt="cup", target_path=str(target), style=style, character_ref_path="ref.png",
            storyboard_id=None, clip_no=1, blocking=True,
        )
    else:
        work = i2v.generate_first_frame_options(
            "cup", n=4, style=style, output_dir=str(tmp_path), clip_no=1, character_ref_path="ref.png",
        )
    if not partial:
        with pytest.raises(ProviderSpecError) as caught:
            await work
        assert caught.value is error
        generate.assert_awaited_once()
        assert not target.exists()
    else:
        records = await work
        assert generate.await_count == 2
        assert len(records) == 1 and Path(records[0]["path"]).is_file()
        if automatic:
            assert records[0]["picked"] and target.is_file()
        else:
            assert records[0]["n"] == 1
