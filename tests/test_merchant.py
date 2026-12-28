"""A01–A04 with real personal sessions, temporary libraries and SQLite."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import func, select

from api import merchant_api
from config.settings import get_settings
from db.models import (
    ApprovalAudit, AssetGrant, CommercialOrder, ExperimentPublication, ExperimentReport,
    MerchantRequest, SceneComparison, SceneOrder, SelectionEvent, UsageCharge, WebProject,
)
from services.accounts.context import Principal, SYSTEM, reset_current, set_current
from services.ecom import library
from services.generation import materials, subjects
from services.merchant import intake
from tests.test_ecom_web import _png
from tests.test_web_api import web_env  # noqa: F401
from tests.test_workspaces import env, _customer, PW, W  # noqa: F401


pytestmark = pytest.mark.asyncio
SHOP = W + "/merchant"
ORDERS = W + "/commercial/orders"
PROFILE = dict(brand_id="", name="同名门店", industry="咖啡", audience="附近上班族", tone="自然", cta="visit",
               forbidden="不出现顾客", asset_scope="仅限当次订单")
FIELDS = dict(product="桂花拿铁", channel="抖音", seconds=15, rounds=0, due_date="2038-12-31",
              approver_code="SHOP-01", contact_ref="C-02", goal="到店", fee_mode="free",
              request_text="只展示实际杯型", price_cny="19.90", budget_cny="0.00")
TERMS = dict(kind="manual", source_id="FILE-1", owner="门店自有", evidence_ref="DOC-1",
             expires_on="2099-01-01", production=True)


class Shop:
    def __init__(self, client, workspace, actor, headers):
        self.client, self.headers = client, headers
        self.scope = dict(workspace_id=workspace, actor_id=actor)
        self.principal = Principal(workspace, user_id=actor)

    async def get(self, url, code=200):
        response = await self.client.get(url, headers=self.headers)
        assert response.status_code == code, response.text
        if code == 200:
            assert "no-store" in response.headers.get("cache-control", "")
        return response.json()

    async def send(self, path, revision, *, code=None, key=None, patch=False, **payload):
        content = {**self.scope, "request_id": key or uuid4().hex, "expected_revision": revision, **payload}
        response = await self.client.request("PATCH" if patch else "POST", path, headers=self.headers, json=content)
        assert response.status_code == (code or (200 if patch or path.endswith("/revoke") else 201)), response.text
        return response.json()

    async def start(self):
        await self.send(SHOP, 0, patch=True, profile=PROFILE)
        return await self.send(ORDERS, 1, fields=FIELDS)


async def _shop(client, username):
    ws, headers = await _customer(client, "内部-" + username, username)
    actor = (await client.get(W + "/auth/me", headers=headers)).json()["me"]["user_id"]
    return Shop(client, ws, actor, headers)


@pytest_asyncio.fixture
async def shop(env, monkeypatch):
    env["app"].include_router(merchant_api.router)
    store = await _shop(env["client"], "maker")
    monkeypatch.setattr(get_settings(), "merchant_workspaces", store.principal.workspace_id)
    yield store
    async with env["session_factory"]() as db:
        for model in (WebProject, UsageCharge, SceneOrder, SelectionEvent, ApprovalAudit,
                      SceneComparison, ExperimentPublication, ExperimentReport):
            assert not (await db.execute(select(func.count()).select_from(model))).scalar_one(), model


def _library(store):
    token = set_current(store.principal)
    try:
        image = [("photo.png", _png())]
        p = library.create_product({"title": "桂花拿铁"}, image)
        brand = library.create_kit({"name": "招牌"})
        place = materials.create("place", "门店", "", image)
        prop = materials.create("prop", "杯子", "", image)
        return [item["id"] for item in (p, brand, place, prop)]
    finally:
        reset_current(token)


async def test_same_names_and_bytes_do_not_link_shops_or_allow_stale_user_writes(shop, monkeypatch):
    other = await _shop(shop.client, "second")
    monkeypatch.setattr(get_settings(), "merchant_workspaces", ", ".join(
        [shop.principal.workspace_id, other.principal.workspace_id]))
    first, second = _library(shop), _library(other)
    a, b = await shop.start(), await other.start()
    sources = (await shop.get(SHOP))["sources"]
    assert {s["id"] for s in sources} == set(first)
    assert {s["kind"] for s in sources} == {"product", "brand", "scene", "prop"}
    other_sources = (await other.get(SHOP))["sources"]
    assert {s["id"] for s in other_sources} == set(second)
    assert {s["digest"] for s in sources} == {s["digest"] for s in other_sources}
    assert (await other.get(ORDERS))["orders"] == [b]
    assert (await shop.get(ORDERS))["orders"] == [a]
    path = ORDERS + "/" + a["id"]
    await other.get(path, 404)
    await other.send(path, 1, patch=True, fields=FIELDS, code=404)
    await other.send(ORDERS, 1, fields=FIELDS, **shop.scope, code=404)
    await other.send(ORDERS, 1, fields={**FIELDS, "assignee_id": shop.principal.user_id}, code=404)
    await other.send(ORDERS, 1, fields={**FIELDS, "product_id": first[0]}, code=404)
    await other.send(SHOP, 1, profile={**PROFILE, "brand_id": first[1]}, patch=True, code=404)
    for source in sources:
        await other.send(f"{ORDERS}/{b['id']}/grants", 1, code=404, grant={
            **TERMS, "source_id": source["id"], "source_digest": source["digest"], "kind": source["kind"]})
    await other.send(path + "/grants", 1, grant=TERMS, code=404)
    assert (await other.get(ORDERS))["orders"] == [b]
    with pytest.raises(HTTPException) as exc:
        await intake.read(SYSTEM)
    assert exc.value.status_code == 401
    assert (await shop.client.get(SHOP)).status_code == 401


async def test_draft_handoff_preserves_profile_and_exact_replay(shop, env):
    assert (await shop.get(SHOP))["revision"] == 0
    saved = await shop.send(SHOP, 0, patch=True, profile=PROFILE, key="init-0001")
    assert saved["revision"] == 1
    body = dict(fields={"product": "桂花拿铁"}, key="draft-001")
    created = await shop.send(ORDERS, 1, **body)
    assert created["status"] == "materials" and "指定确认人" in created["missing"]
    assert created["fields"]["price_cny"] == ""
    await shop.send(SHOP, 1, patch=True, profile={**PROFILE, "name": "新名称"})
    await shop.send(ORDERS, 1, fields=FIELDS, code=409)
    await shop.send(ORDERS, 1, fields=FIELDS, key="draft-001", code=409)
    replay = await shop.send(ORDERS, 1, **body)
    assert replay == {**created, "profile_changed": True}
    assert (await shop.get(SHOP + "/requests/draft-001"))["order_id"] == created["id"]
    path = ORDERS + "/" + created["id"]
    assert await shop.get(path) == replay
    user = {"username": "other-maker", "password": PW}
    added = await shop.client.post(W + "/admin/users", json={**user, "workspace_id": shop.principal.workspace_id})
    actor = added.json()["id"]
    login = (await shop.client.post(W + "/auth/login", json=user)).json()
    assert login["me"]["merchant_enabled"]
    colleague = Shop(shop.client, shop.principal.workspace_id, actor, {"Authorization": "Bearer " + login["token"]})
    assert not (await colleague.get(SHOP + "/requests/draft-001"))["found"]
    await colleague.send(path, 1, patch=True, fields=FIELDS, actor_id=shop.principal.user_id, code=404)
    reassigned = await shop.send(path, 1, patch=True, fields={**FIELDS, "assignee_id": actor})
    assert reassigned["fields"]["assignee_id"] == actor
    assert actor in reassigned["history"][1]["event"]
    edited = await colleague.send(path, 2, patch=True, fields={**FIELDS, "price_cny": "16.90"})
    assert edited["profile"] == PROFILE and edited["profile_revision"] == 1
    assert edited["history"][-1]["actor_id"] == actor
    await shop.send(path, 1, patch=True, fields=FIELDS, code=409)
    await shop.send(path, 3, patch=True, fields=FIELDS, key="draft-001", code=409)
    async with env["session_factory"]() as db:
        assert (await db.execute(select(func.count()).select_from(CommercialOrder))).scalar_one() == 1
        assert (await db.execute(select(func.count()).select_from(MerchantRequest))).scalar_one() == 5
    await shop.client.patch(f"{W}/admin/users/{actor}", json={"disabled": True})
    await colleague.get(path, 401)
    assert "有效经办人" in (await shop.get(path))["missing"]


async def test_independent_uses_partial_withdrawal_replay_and_switch_off(shop, monkeypatch):
    order = await shop.start()
    path = ORDERS + "/" + order["id"]
    grant = dict(**TERMS, reviewers=["boss"], services=["vendor-A"], showcase=True)
    active = await shop.send(path + "/grants", 1, grant=grant, key="grant-001")
    assert not active["missing"] and active["status"] == "production"
    assert (await shop.get(ORDERS))["counts"] == dict(materials=0, production=1, feedback=0, delivery=0)
    gid = active["grants"][0]["id"]

    async def allowed(use, target=""):
        return await intake.permitted(shop.principal, order["id"], gid, use, target)

    assert await allowed("production") and await allowed("showcase")
    assert await allowed("service", "vendor-A") and not await allowed("service", "vendor-B")
    assert await allowed("review", "boss") and not await allowed("review", "guest")
    assert not await allowed("review") and not await allowed("training")
    revoke = f"{path}/grants/{gid}/revoke"
    result = await shop.send(revoke, 2, purposes=["service", "showcase"], reason="门店撤回")
    assert not await allowed("service", "vendor-A") and not await allowed("showcase")
    assert await allowed("review", "boss") and await allowed("production")
    change = result["grants"][0]["withdrawals"][0]
    assert change["reason"] == "门店撤回" and change["actor_id"] == shop.principal.user_id
    assert change["affected_reviews"] == [] and change["pending_files"] == ["FILE-1"]
    await shop.send(revoke, 3, purposes=["service"], reason="重复", code=409)
    replay = await shop.send(path + "/grants", 1, grant=grant, key="grant-001")
    assert replay["grants"][0]["effective"] == ["production", "review"]
    monkeypatch.setattr(get_settings(), "merchant_workspaces", "")
    assert (await shop.get(SHOP))["readonly"] and not await allowed("production")
    assert (await shop.client.get(W + "/auth/me", headers=shop.headers)).json()["me"]["merchant_readonly"]
    await shop.send(ORDERS, 1, fields=FIELDS, code=404)
    await shop.send(path + "/grants", 3, grant=grant, code=404)
    await shop.send(SHOP, 1, profile=PROFILE, patch=True, code=404)
    off = await shop.send(revoke, 3, purposes=["review", "production"], reason="停止使用")
    assert off["status"] == "materials"
    monkeypatch.setattr(get_settings(), "merchant_workspaces", shop.principal.workspace_id)
    assert not await allowed("production") and not await allowed("review", "boss")


async def test_default_closed_no_implicit_admin_or_wildcard(shop, monkeypatch):
    monkeypatch.setattr(get_settings(), "merchant_workspaces", "*,default")
    await shop.get(SHOP, 404)
    await shop.get(ORDERS, 404)
    await shop.send(SHOP, 0, profile=PROFILE, patch=True, code=404)
    me = (await shop.client.get(W + "/auth/me", headers=shop.headers)).json()["me"]
    assert not me.get("merchant_enabled") and not me.get("merchant_readonly")
    assert (await shop.client.get(W + "/projects", headers=shop.headers)).status_code == 200
    assert (await shop.client.get(W + "/ecom/products", headers=shop.headers)).status_code == 200


async def test_library_snapshots_and_restoring_an_older_image_does_not_revive_revoked_terms(shop):
    product, brand, scene, prop = _library(shop)
    sources = {s["id"]: s for s in (await shop.get(SHOP))["sources"]}
    assert all(set(s) == {"id", "kind", "name", "digest"} for s in sources.values())
    digest = sources[product]["digest"]
    await shop.send(SHOP, 0, patch=True, profile={**PROFILE, "brand_id": brand},
                    source_digest=sources[brand]["digest"])
    order = await shop.send(ORDERS, 1, fields={**FIELDS, "product_id": product}, source_digest=digest)
    path = ORDERS + "/" + order["id"]
    for i, source in enumerate([product, brand, scene, prop], 1):
        terms = dict(**TERMS)
        terms.update(kind=sources[source]["kind"], source_id=source, source_digest=sources[source]["digest"])
        order = await shop.send(path + "/grants", i, grant=terms)
    assert order["status"] == "production"
    token = set_current(shop.principal)
    try:
        assert digest == subjects._reference(product)[2]
        library.update_product(product, {"price": "25.00"})
        assert await shop.get(path) == order
        library.update_product(product, {}, [("new.png", _png((20, 40, 90)))])
        changed = await shop.get(path)
        assert changed["source_changed"] and changed["fields"]["price_cny"] == "19.90"
        assert not changed["grants"][0]["effective"] and changed["status"] == "materials"
        grant = {**TERMS, "kind": "product", "source_id": product, "source_digest": digest}
        await shop.send(path + "/grants", 5, grant=grant, code=409)
        new_digest = subjects._reference(product)[2]
        await shop.send(path + "/grants", 5, grant={**grant, "source_digest": new_digest}, code=409)
        gid = order["grants"][0]["id"]
        await shop.send(f"{path}/grants/{gid}/revoke", 5, purposes=["production"], reason="换图")
        await shop.send(path + "/grants", 6, grant={**grant, "source_digest": new_digest})
        rebound = await shop.send(path, 7, patch=True, fields=order["fields"], source_digest=new_digest)
        assert not rebound["source_changed"] and rebound["status"] == "production"
        library.update_product(product, {}, [("original.png", _png())])
        assert (await shop.get(path))["status"] == "materials"
        assert not await intake.permitted(shop.principal, order["id"], gid, "production")
        library.update_kit(brand, {"slogan": "新口号"})
        assert (await shop.get(SHOP))["source_changed"]
        materials.delete(prop)
        assert not (await shop.get(path))["grants"][3]["effective"]
    finally:
        reset_current(token)


async def test_pending_evidence_expiry_and_invalid_permissions(shop, monkeypatch):
    order = await shop.start()
    path = ORDERS + "/" + order["id"]
    for key, val in (("owner", ""), ("expires_on", "2001-12-02"), ("expires_on", "2028-02-31"),
                     ("source_id", "../other"), ("evidence_ref", ""), ("reviewers", ["*"]),
                     ("services", ["service", "service"]), ("production", 1), ("training", True)):
        await shop.send(path + "/grants", 1, grant={**TERMS, key: val}, code=422)
    pending = await shop.send(path + "/grants", 1, grant={"kind": "manual", "source_id": "FILE-1"})
    assert pending["missing"] and not pending["grants"][0]["effective"]
    granted = await shop.send(path + "/grants", 2, grant=TERMS)
    assert not granted["missing"]
    assert granted["grants"][1]["effective"] == ["production"]

    class Future(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2099, 1, 1, 16, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(intake, "datetime", Future)
    expired = await shop.get(path)
    assert expired["grants"][1]["effective"] == []
    assert expired["grants"][1]["blocked_reason"] == "已过保留期限"
    assert expired["status"] == "materials"


async def test_exact_intake_fields_and_zero_invalid_writes(shop, env):
    await shop.send(SHOP, 0, patch=True, profile=PROFILE)
    for invalid in ({"budget_cny": "0.001"}, {"budget_cny": "1e3"}, {"price_cny": -1},
                    {"budget_cny": 0.01}, {"budget_cny": "100000000.00"}, {"seconds": True},
                    {"timezone": "wrong/timezone"}, {"promo_start": "2030-11-11", "promo_end": "2028-02-01"},
                    {"contact_ref": "13800000000"}, {"approver_code": "x@example.com"}, {"real_spend": True}):
        await shop.send(ORDERS, 1, fields={**FIELDS, **invalid}, code=422)
    async with env["session_factory"]() as db:
        for model in (CommercialOrder, AssetGrant):
            assert (await db.execute(select(func.count()).select_from(model))).scalar_one() == 0


async def test_recovery_and_revocation_are_scoped_to_tenant_actor_order_and_grant(shop, monkeypatch):
    other = await _shop(shop.client, "alternate")
    monkeypatch.setattr(get_settings(), "merchant_workspaces", ",".join(
        [shop.principal.workspace_id, other.principal.workspace_id]))
    a, b = await shop.start(), await other.start()
    another = await shop.send(ORDERS, 1, fields=FIELDS)
    path = ORDERS + "/" + a["id"]
    g = await shop.send(path + "/grants", 1, grant=TERMS, key="lookup-01")
    gid = g["grants"][0]["id"]
    receipt = await shop.get(SHOP + "/requests/lookup-01")
    assert receipt == {**shop.scope, "request_id": "lookup-01", "found": True,
                       "order_id": a["id"], "revision": 2}
    assert not (await other.get(SHOP + "/requests/lookup-01"))["found"]
    for store, oid in [(other, a["id"]), (other, b["id"]), (shop, another["id"])]:
        await store.send(f"{ORDERS}/{oid}/grants/{gid}/revoke", 1, purposes=["production"], reason="撤回", code=404)
        with pytest.raises(HTTPException) as exc:
            await intake.permitted(store.principal, oid, gid, "production")
        assert exc.value.status_code == 404
    assert (await shop.get(path)) == g
    assert await intake.permitted(shop.principal, a["id"], gid, "production")
    # After an account transfer, old tokens, stale forms and background actor scopes are invalid.
    moved = await shop.client.patch(W + "/admin/users/" + shop.principal.user_id,
                                    json={"workspace_id": other.principal.workspace_id})
    assert moved.status_code == 200
    await shop.get(path, 401)
    with pytest.raises(HTTPException) as exc:
        await intake.permitted(shop.principal, a["id"], gid, "production")
    assert exc.value.status_code == 404
    assert not (await other.get(SHOP + "/requests/lookup-01"))["found"]
