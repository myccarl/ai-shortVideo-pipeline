"""Exercise the real HopBase adapter in the workbench with offline image and video responses."""
from collections import Counter
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from config.settings import get_settings
from db.models import CostRecord
from layers.L3_visual import image_to_video as i2v
from layers.L3_visual import validators
from layers.L3_visual.image_to_video import generate_clip as real_loop
from layers.L3_visual.image_to_video import generate_first_frame_options as real_options
from layers.L3_visual.text_to_image import generate_image as real_image
from tests.test_hopbase_provider import endpoint as endpoint  # noqa: PLC0414
from tests.test_product_subjects import create
from tests.test_product_subjects import pipeline_spy as pipeline_spy  # noqa: PLC0414
from tests.test_take_budget import confirm, receipt
from tests.test_web_api import web_env as web_env  # noqa: PLC0414

pytestmark = pytest.mark.asyncio


async def text_project(env):
    client = env["client"]
    url = await create(client)
    assert (await client.post(url + "/plans/1/select")).is_success
    return client, url


def use_hopbase(patch, candidates=1):
    cfg = get_settings()
    patch.setattr(cfg, "visual_image_provider", "hopbase")
    patch.setattr(cfg, "hopbase_api_key", "test-key")
    patch.setattr(cfg, "image_cost_cny", 0.37)
    patch.setattr(cfg, "clip_consistency_enabled", False)
    patch.setattr(cfg, "tts_cost_cny_per_char", 0)
    patch.setattr(cfg, "first_frame_candidates", candidates)
    patch.setattr(cfg, "video_candidates", 1)
    patch.setattr(i2v, "generate_clip", real_loop)
    patch.setattr(i2v, "generate_image", real_image)
    patch.setattr(i2v, "inspect_text_artifacts", lambda *_: SimpleNamespace(has_artifacts=False))
    patch.setattr(i2v, "_inspect_video_text_artifacts", lambda *_: None)
    patch.setattr(validators, "composite_score", lambda *_: SimpleNamespace(composite_score=0.9))


@pytest.mark.parametrize(("charges", "frame_cost"), [
    ([0], 0), ([0.3264], 0.3264), ([None], 0.37), ([0, 0.3264, None], 0.6964),
])
async def test_auto_frame_charge(web_env, pipeline_spy, endpoint, charges, frame_cost):
    client, url = await text_project(web_env)
    use_hopbase(pipeline_spy, len(charges))
    png = endpoint.return_value.json()
    endpoint.side_effect = [
        httpx.Response(200, json=png if charge is None else {**png, "usage": {"cost": charge}})
        for charge in charges
    ]
    assert (await client.post(url + "/generate")).is_success
    data = (await client.get(url)).json()
    assert data["status"] == "reviewing" and endpoint.call_count == len(charges)
    async with web_env["session_factory"]() as db:
        video = (await db.execute(select(CostRecord).filter_by(kind="clip"))).scalar_one()
        query = select(CostRecord).filter_by(kind="frame", provider="hopbase")
        frames = (await db.execute(query)).scalars().all()
    assert data["cost"]["spent_cny"] == round(float(video.quoted_cny) + frame_cost, 2)
    assert all(row.quoted_cny == Decimal("0.37") for row in frames)
    assert Counter((row.actual_cny, row.verified) for row in frames) == Counter(
        (Decimal(str(amount)) if amount is not None else None, amount is not None) for amount in charges
    )


@pytest.mark.parametrize("error", [TimeoutError, httpx.ReadTimeout, httpx.WriteTimeout])
async def test_uncertain_image_submission(web_env, pipeline_spy, endpoint, error):
    client, url = await text_project(web_env)
    assert (await client.post(url + "/generate")).is_success
    use_hopbase(pipeline_spy)
    endpoint.side_effect = error("after submit")
    clip = url + "/clips/0"
    quote, body = await confirm(client, clip)
    batch = await receipt(client, url, await client.post(clip + "/review", json=body))
    endpoint.assert_called_once()
    assert batch["receipts"][0]["state"] == "unknown"
    assert batch["billing_status"] == "unverified"
    assert batch["settled_cny"] == quote["rates"]["image"]


async def test_failed_video_keeps_paid_frame(web_env, pipeline_spy, endpoint):
    client, url = await text_project(web_env)
    use_hopbase(pipeline_spy)
    endpoint.return_value = httpx.Response(200, json={**endpoint.return_value.json(), "usage": {"cost": 0.3264}})

    async def fail(**kwargs):
        raise RuntimeError("video not submitted")

    pipeline_spy.setattr(i2v, "image_to_video", fail)
    assert (await client.post(url + "/generate")).is_success
    data = (await client.get(url)).json()
    assert data["status"] == "failed"
    assert data["cost"]["spent_cny"] == 0.33
    async with web_env["session_factory"]() as db:
        row = (await db.execute(select(CostRecord))).scalar_one()
    assert row.kind == "frame" and row.actual_cny == Decimal("0.3264")


@pytest.mark.parametrize("automatic", [True, False])
async def test_timeout_stops_remaining_image_candidates(web_env, pipeline_spy, endpoint, automatic):
    client, url = await text_project(web_env)
    use_hopbase(pipeline_spy, 3)
    endpoint.side_effect = httpx.ReadTimeout("after submit")
    if automatic:
        await client.post(url + "/generate")
    else:
        pipeline_spy.setattr(i2v, "generate_first_frame_options", real_options)
        await client.post(url + "/clips/0/frames", json={"n": 3})
    endpoint.assert_called_once()
