"""Order selection, permission history and withdrawal have separate lifetimes."""
import pytest

from services.accounts.context import set_current, reset_current
from services.ecom import library
from services.merchant import intake
from tests.test_merchant import (
    FIELDS, ORDERS, PROFILE, SHOP, TERMS, _library, _png, _shop,
    env, get_settings, shop, web_env,  # noqa: F401
)

pytestmark = pytest.mark.asyncio


async def _products(shop):
    a = _library(shop)[0]
    token = set_current(shop.principal)
    try:
        # Same name and image as A. Changing the library ID is still a new selection.
        b = library.create_product({"title": "桂花拿铁"}, [("photo.png", _png())])["id"]
    finally:
        reset_current(token)
    sources = {s["id"]: s for s in (await shop.get(SHOP))["sources"]}
    assert a != b and sources[a]["digest"] == sources[b]["digest"]
    return sources[a], sources[b]


def _bind(item):
    return {"fields": {**FIELDS, "product_id": item["id"]}, "source_digest": item["digest"]}


def _permit(item):
    return {**TERMS, "source_id": item["id"], "kind": item["kind"], "source_digest": item["digest"]}


@pytest.mark.parametrize("revoke_first", [False, True])
async def test_product_replacement_retires_old_binding_without_restoring_it(shop, revoke_first):
    a, b = await _products(shop)
    await shop.send(SHOP, 0, patch=True, profile=PROFILE)
    order = await shop.send(ORDERS, 1, **_bind(a))
    path = ORDERS + "/" + order["id"]
    active = await shop.send(path + "/grants", 1, grant={**_permit(a), "showcase": True})
    assert active["status"] == "production"
    old = active["grants"][0]["id"]
    withdraw = f"{path}/grants/{old}/revoke"
    if revoke_first:
        undone = await shop.send(withdraw, 2, purposes=["production"], reason="撤回旧商品")
        assert undone["status"] == "materials"
    changed = await shop.send(path, 3 if revoke_first else 2, patch=True, **_bind(b))
    assert changed["missing"] == ["素材制作许可"] and not changed["source_changed"]
    assert not await intake.permitted(shop.principal, order["id"], old, "showcase")
    if not revoke_first:
        await shop.send(withdraw, 3, purposes=["production"], reason="撤回旧商品")
    ready = await shop.send(path + "/grants", 4, grant=_permit(b))
    assert ready["status"] == "production" and not ready["missing"]
    assert (await shop.get(ORDERS))["counts"]["production"] == 1
    prior, current = ready["grants"]
    assert not prior["selected"] and not prior["effective"] and prior["revoked"] == ["production"]
    assert prior["showcase"] and prior["withdrawals"][0]["reason"] == "撤回旧商品"
    assert current["selected"] and not current["removable"]
    assert (await shop.get(path)) == ready
    await shop.send(f"{path}/grants/{current['id']}/detach", 5, code=409)
    returned = await shop.send(path, 5, patch=True, **_bind(a))
    assert returned["missing"] == ["素材制作许可"]
    assert all(not g["selected"] and not g["effective"] for g in returned["grants"])
    fresh = await shop.send(path + "/grants", 6, grant=_permit(a))
    assert fresh["status"] == "production"
    assert [g["selected"] for g in fresh["grants"]] == [False, False, True]
    assert not await intake.permitted(shop.principal, order["id"], old, "production")
    assert not await intake.permitted(shop.principal, order["id"], old, "showcase")


async def test_deselecting_product_does_not_drop_other_sources_or_make_empty_order_ready(shop):
    a, _ = await _products(shop)
    await shop.send(SHOP, 0, patch=True, profile=PROFILE)
    order = await shop.send(ORDERS, 1, **_bind(a))
    path = ORDERS + "/" + order["id"]
    await shop.send(path + "/grants", 1, grant=_permit(a))
    empty = await shop.send(path, 2, patch=True, fields=FIELDS)
    assert empty["status"] == "materials" and not empty["grants"][0]["effective"]
    ready = await shop.send(path + "/grants", 3, grant=TERMS)
    assert ready["status"] == "production"
    await shop.send(path, 4, patch=True, **_bind(a))
    restored = await shop.send(path + "/grants", 5, grant=_permit(a))
    assert restored["status"] == "production"
    manual = restored["grants"][1]
    assert manual["removable"] and manual["selected"]
    blocked = await shop.send(f"{path}/grants/{manual['id']}/revoke", 6, purposes=["production"], reason="撤回")
    assert blocked["missing"] == ["素材制作许可"] and blocked["grants"][1]["selected"]
    edited = await shop.send(path, 7, patch=True, **_bind(a))
    assert edited["status"] == "materials"
    unblocked = await shop.send(f"{path}/grants/{manual['id']}/detach", 8, code=200)
    assert not unblocked["missing"] and unblocked["status"] == "production"
    assert unblocked["fields"] == edited["fields"]


async def test_manual_detach_keeps_evidence_is_scoped_revisioned_and_idempotent(shop, monkeypatch):
    order = await shop.start()
    path = ORDERS + "/" + order["id"]
    one = await shop.send(path + "/grants", 1, grant=TERMS)
    two = await shop.send(path + "/grants", 2, grant={"kind": "manual", "source_id": "WRONG"})
    gid = two["grants"][-1]["id"]
    endpoint = f"{path}/grants/{gid}/detach"
    assert two["status"] == "materials"
    other = await _shop(shop.client, "another")
    monkeypatch.setattr(get_settings(), "merchant_workspaces", ",".join(
        [shop.principal.workspace_id, other.principal.workspace_id]))
    await other.send(endpoint, 3, code=404)
    other_order = await shop.send(ORDERS, 1, fields=FIELDS)
    await shop.send(f"{ORDERS}/{other_order['id']}/grants/{gid}/detach", 1, code=404)
    await shop.send(endpoint, 2, code=409)
    await shop.send(path, 3, fields={**two["fields"], "selected": []}, patch=True, code=422)
    ready = await shop.send(endpoint, 3, key="detach-001", code=200)
    assert ready == await shop.send(endpoint, 3, key="detach-001", code=200)
    assert ready["status"] == "production" and ready["revision"] == 4
    assert ready["grants"][0] == one["grants"][0]
    assert not ready["grants"][-1]["selected"] and ready["grants"][-1]["withdrawals"] == []
    assert ready["history"][-1]["event"] == "移出本次制作 " + gid
    assert (await shop.get(SHOP + "/requests/detach-001"))["revision"] == 4
    await shop.send(endpoint, 4, code=409)
    first = f"{path}/grants/{one['grants'][0]['id']}"
    await shop.send(first + "/detach", 3, key="detach-001", code=409)
    await shop.send(path, 4, patch=True, fields=ready["fields"])
    assert (await shop.get(path))["status"] == "production"
    monkeypatch.setattr(get_settings(), "merchant_workspaces", "")
    await shop.send(first + "/detach", 5, code=404)
    assert (await shop.send(first + "/revoke", 5, purposes=["production"], reason="终止"))["status"] == "materials"


async def test_brand_stays_required_and_replacing_duplicate_evidence_cannot_reactivate_old_grant(shop):
    _, brand, scene, _ = _library(shop)
    items = {s["id"]: s for s in (await shop.get(SHOP))["sources"]}
    await shop.send(SHOP, 0, patch=True, profile={**PROFILE, "brand_id": brand},
                    source_digest=items[brand]["digest"])
    order = await shop.send(ORDERS, 1, fields=FIELDS)
    path = ORDERS + "/" + order["id"]
    b = await shop.send(path + "/grants", 1, grant=_permit(items[brand]))
    assert not b["grants"][0]["removable"]
    await shop.send(f"{path}/grants/{b['grants'][0]['id']}/detach", 2, code=409)
    s = await shop.send(path + "/grants", 2, grant={**_permit(items[scene]), "services": ["vendor"]})
    old = s["grants"][-1]["id"]
    await shop.send(path + "/grants", 3, grant=_permit(items[scene]), code=409)
    retired = await shop.send(f"{path}/grants/{old}/detach", 3, code=200)
    assert retired["status"] == "production" and not retired["grants"][-1]["effective"]
    assert not await intake.permitted(shop.principal, order["id"], old, "service", "vendor")
    new = await shop.send(path + "/grants", 4, grant=_permit(items[scene]))
    assert new["grants"][-1]["selected"] and not new["grants"][-2]["selected"]
    revised = await shop.send(f"{path}/grants/{old}/revoke", 5, purposes=["service"], reason="停止外送")
    assert revised["grants"][-1]["effective"] == ["production"]
    assert await intake.permitted(shop.principal, order["id"], new["grants"][-1]["id"], "production")
