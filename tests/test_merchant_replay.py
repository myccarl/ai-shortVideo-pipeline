"""A lost receipt must never be mistaken for the current work order."""
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from db.models import AssetGrant, CommercialOrder, MerchantRequest
from services.accounts.context import reset_current, set_current
from services.ecom import library
from services.merchant import catalog, intake
from tests.test_ecom_web import _png
from tests.test_merchant import FIELDS, ORDERS, PROFILE, SHOP, TERMS, _library
from tests.test_merchant import env, shop, web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _assert_receipt(shop, replay, path, key, revision):
    current = await shop.get(path)
    receipt = {"request_id": key, "order_id": current.get("id", ""), "revision": revision}
    assert replay == {**current, "receipt": receipt}
    assert await shop.get(SHOP + "/requests/" + key) == {**shop.scope, **receipt, "found": True}


async def test_replay_after_revoke_and_reapproval_uses_current_grants_and_original_receipt(shop, env):
    order = await shop.start()
    path = ORDERS + "/" + order["id"]
    key = "permit-one"
    approved = await shop.send(path + "/grants", 1, grant=TERMS, key=key)
    assert approved["status"] == "production"
    assert await shop.send(path + "/grants", 1, grant=TERMS, key=key) == approved

    grant_id = approved["grants"][0]["id"]
    revoke = f"{path}/grants/{grant_id}/revoke"
    withdrawal = dict(purposes=["production"], reason="暂缓制作", key="withdraw-one")
    await shop.send(revoke, 2, **withdrawal)
    replay = await shop.send(path + "/grants", 1, grant=TERMS, key=key)
    assert replay["status"] == "materials" and replay["missing"] == ["素材制作许可"]
    assert replay["grants"][0]["effective"] == []
    await _assert_receipt(shop, replay, path, key, 2)

    # A later approval is a new record. Neither old command can alter it.
    await shop.send(path + "/grants", 3, grant={**TERMS, "evidence_ref": "DOC-2"})
    replay = await shop.send(revoke, 2, **withdrawal)
    assert replay["status"] == "production" and not replay["missing"]
    assert [g["effective"] for g in replay["grants"]] == [[], ["production"]]
    await _assert_receipt(shop, replay, path, "withdraw-one", 3)
    replay = await shop.send(path + "/grants", 1, grant=TERMS, key=key)
    await _assert_receipt(shop, replay, path, key, 2)
    assert await intake.permitted(shop.principal, order["id"], grant_id, "production") is False
    await shop.send(path + "/grants", 1, grant={**TERMS, "showcase": True}, key=key, code=409)
    async with env["session_factory"]() as db:
        for model, count in ((AssetGrant, 2), (CommercialOrder, 1), (MerchantRequest, 5)):
            assert (await db.execute(select(func.count()).select_from(model))).scalar_one() == count


async def test_replay_after_intervening_edit_cannot_overwrite_latest_fields(shop):
    order = await shop.start()
    path = ORDERS + "/" + order["id"]
    edit = dict(fields={**FIELDS, "price_cny": "13.00"}, patch=True, key="edit-price")
    await shop.send(path, 1, **edit)
    latest = await shop.send(path, 2, patch=True, fields={**FIELDS, "price_cny": "15.00"})
    replay = await shop.send(path, 1, **edit)
    assert replay["fields"]["price_cny"] == "15.00"
    assert replay["history"] == latest["history"]
    await _assert_receipt(shop, replay, path, "edit-price", 2)
    await shop.send(path, 1, patch=True, fields=FIELDS, key="new-stale", code=409)
    assert await shop.get(path) == latest


async def test_replay_of_profile_uses_current_profile_without_changing_order_snapshot(shop):
    save = dict(profile=PROFILE, patch=True, key="profile-one")
    original = await shop.send(SHOP, 0, **save)
    assert await shop.send(SHOP, 0, **save) == original
    order = await shop.send(ORDERS, 1, fields=FIELDS, key="order-one")
    await shop.send(SHOP, 1, patch=True, profile={**PROFILE, "name": "新店名"})
    replay = await shop.send(SHOP, 0, **save)
    await _assert_receipt(shop, replay, SHOP, "profile-one", 1)
    assert replay["profile"]["name"] == "新店名"
    current = await shop.get(ORDERS + "/" + order["id"])
    assert current["profile"] == PROFILE and current["profile_changed"]
    assert await shop.send(ORDERS, 1, fields=FIELDS, key="order-one") == current


async def test_replay_same_revision_rechecks_expiry(shop, monkeypatch):
    order = await shop.start()
    path = ORDERS + "/" + order["id"]
    cmd = dict(grant=TERMS, key="expires-01")
    active = await shop.send(path + "/grants", 1, **cmd)

    class Future(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2099, 1, 1, 16, 0, tzinfo=timezone.utc)  # Midnight in Shanghai.

    monkeypatch.setattr(intake, "datetime", Future)
    replay = await shop.send(path + "/grants", 1, **cmd)
    assert replay["status"] == "materials" and replay["missing"] == ["素材制作许可"]
    assert replay["revision"] == active["revision"] == 2
    assert replay["grants"][0]["effective"] == []
    assert replay == await shop.get(path)


@pytest.mark.parametrize("replace", [True, False], ids=["replaced", "deleted"])
async def test_replay_refreshes_other_bound_files_changed_during_lock_wait(shop, monkeypatch, replace):
    product, *_ = _library(shop)
    source = next(s for s in (await shop.get(SHOP))["sources"] if s["id"] == product)
    token = set_current(shop.principal)
    try:
        photo = library.product_image_path(product, 0)
    finally:
        reset_current(token)

    await shop.send(SHOP, 0, patch=True, profile=PROFILE)
    order = await shop.send(ORDERS, 1, fields={**FIELDS, "product_id": product}, source_digest=source["digest"])
    path = ORDERS + "/" + order["id"]
    await shop.send(path + "/grants", 1, grant={
        **TERMS, "kind": "product", "source_id": product, "source_digest": source["digest"],
    })
    cmd = dict(grant=TERMS, key="manual-01")
    approved = await shop.send(path + "/grants", 2, **cmd)
    assert approved["status"] == "production"
    read = catalog.sources
    changed = False

    def replace_after_read(workspace_id, only=None):
        nonlocal changed
        result = read(workspace_id, only)
        if not changed and only is None:
            changed = True
            if replace:
                photo.write_bytes(_png((150, 70, 15)))
            else:
                photo.unlink()
        return result

    # The command itself is for a manual record, not the product that changed.
    monkeypatch.setattr(catalog, "sources", replace_after_read)
    replay = await shop.send(path + "/grants", 2, **cmd)
    assert changed
    assert replay["source_changed"] and replay["status"] == "materials"
    assert replay["revision"] == approved["revision"] == 3
    assert [g["effective"] for g in replay["grants"]] == [[], ["production"]]
    assert replay == await shop.get(path)
