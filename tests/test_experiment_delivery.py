import hashlib
import json

import pytest

from db.models import SceneBranch, WebAsset
from services.accounts import context
from services.generation import experiment_delivery as delivery, experiments
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_review6b_independent import ids, submit
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def deliver(env):
    assert (await submit(env))["status"] == "completed"
    exp = await experiments.get_experiment(*ids(env))
    return {v["label"]: (await delivery.delivery(*ids(env), v["id"]))[0] for v in exp["variants"]}


def registration(manifest, **changes):
    label = manifest["label"]
    fields = dict(label=label, request_id="register-" + label, delivery_code=manifest["code"],
                  platform="douyin", account="demo-6b", item_id="ITEM" + str("RABC".index(label)),
                  published_at="2026-10-01T10:00:00+08:00", traffic_type="organic", channel="推荐",
                  title="同名蓝杯", cover="第一帧", rights_confirmed=True, platform_declared=True)
    return delivery.Registration(**{**fields, **changes})


async def test_independent_delivery_download_and_asset_change(batch_env):
    env = batch_env
    await submit(env)
    client = env["client"]
    exp = await experiments.get_experiment(*ids(env))
    codes = set()
    for variant in exp["variants"]:
        url = f"{env['base']}/variants/{variant['id']}/delivery"
        response = await client.get(url)
        assert response.status_code == 200, response.text
        m = response.json()
        assert m["simulated"] and m["order_id"] and m["duration_sec"]
        assert not any(k in json.dumps(m) for k in ("rel_path", "token", "://", "output_dir"))
        video = await client.get(url + "?download=true")
        assert hashlib.sha256(video.content).hexdigest() == m["sha256"]
        codes.add(m["code"])
    assert len(codes) == 4 and not (await delivery.list_publications(*ids(env)))["publications"]
    pending = await delivery.register(*ids(env), registration(m, item_id=None, request_id="pending"))
    async with env["sf"]() as db:
        asset = await db.get(WebAsset, m["asset_id"])
        (env["out_dir"] / asset.rel_path).write_bytes(b"stale")
    assert (await client.get(url + "?download=true")).status_code == 409
    with pytest.raises(delivery.Conflict):
        await delivery.register(*ids(env), registration(m))
    with pytest.raises(delivery.Conflict, match="哈希"):
        await delivery.register(*ids(env), registration(
            m, request_id="late-bind", publication_id=pending["id"], version=1, reason="补录"))
    assert (await delivery.list_publications(*ids(env)))["publications"] == [pending]


async def test_manual_bindings_freeze_versions_and_preserve_reposts(batch_env):
    env = batch_env
    m = await deliver(env)
    req = registration(m["B"], item_id=None)
    first = await delivery.register(*ids(env), req)
    assert first["status"] == "pending"
    assert await delivery.register(*ids(env), req) == first
    with pytest.raises(delivery.Conflict):
        await delivery.register(*ids(env), req.model_copy(update={"title": "changed"}))
    work = "00012345678901234567890"
    bound = await delivery.register(*ids(env), registration(
        m["B"], publication_id=first["id"], version=1, item_id=work, reason="补录", request_id="bind"
    ))
    assert bound["item_id"] == work and bound["status"] == "bound"
    for i, changes in enumerate([dict(account="alternate"), dict(platform="bilibili")]):
        await delivery.register(*ids(env), registration(m["B"], request_id=f"other-{i}", item_id=work, **changes))
    with pytest.raises(delivery.Conflict):
        await delivery.register(*ids(env), registration(m["A"], item_id=work))
    replacement = await delivery.register(*ids(env), registration(
        m["B"], request_id="repost", item_id="new-id", primary=False, repost_of=first["id"]
    ))
    assert replacement["id"] != first["id"]
    await delivery.register(*ids(env), delivery.Withdrawal(
        publication_id=first["id"], version=2, request_id="delete", status="deleted", reason="下架"
    ))
    async with env["sf"]() as db:
        branch = await db.get(SceneBranch, m["B"]["branch_id"])
        branch.head, branch.archived, branch.name = 1, True, "renamed"
        await db.commit()
    result = await delivery.list_publications(*ids(env))
    assert len(result["history"]) == 6
    assert all(row["manifest"] == m["B"] for row in result["publications"])
    assert result["history"][-1]["before"] == bound


async def test_wrong_workspace_or_unconfirmed_rights_cannot_register(batch_env):
    env = batch_env
    manifests = await deliver(env)
    req = registration(manifests["A"], rights_confirmed=False)
    with pytest.raises(ValueError):
        await delivery.register(*ids(env), req)
    token = context.set_current(context.Principal("elsewhere"))
    try:
        with pytest.raises(LookupError):
            await delivery.delivery(*ids(env), manifests["A"]["variant_id"])
        with pytest.raises(LookupError):
            await delivery.list_publications(*ids(env))
    finally:
        context.reset_current(token)


async def test_simulation_cannot_enter_live_registration_after_switch(batch_env, monkeypatch):
    key = ids(batch_env)
    manifests = await deliver(batch_env)
    row = await delivery.register(*key, registration(manifests["B"], item_id=None))
    monkeypatch.delenv("WEB_FAKE_PIPELINE")
    with pytest.raises(delivery.Conflict, match="模拟"):
        await delivery.register(*key, registration(manifests["A"]))
    with pytest.raises(delivery.Conflict, match="模拟"):
        await delivery.register(*key, registration(
            manifests["B"], request_id="bind", publication_id=row["id"], version=1, reason="补录"))
    assert (await delivery.list_publications(*key))["publications"] == [row]
    result = await delivery.register(*key, delivery.Withdrawal(
        publication_id=row["id"], version=1, request_id="withdraw", status="withdrawn", reason="清理模拟登记"))
    assert result["status"] == "withdrawn"
