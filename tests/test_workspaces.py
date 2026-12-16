"""Workspaces, password accounts, data isolation and monthly limits (phase 3)."""
from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio

import api.account_api as account_api
import api.ecom_api as ecom_api
from services.accounts import passwords, store, usage
from services.accounts.context import Principal, reset_current, set_current
from services.ecom import web_jobs
from tests.test_ecom_web import _b64, _png
from tests.test_web_api import web_env  # noqa: F401 - fixture

W = "/api/v1/web"
PW = "secret-pass-1"


@pytest_asyncio.fixture
async def env(web_env, monkeypatch):  # noqa: F811
    """The web workbench app plus the account and e-commerce routes, on SQLite."""
    web_env["app"].include_router(account_api.router)
    web_env["app"].include_router(ecom_api.router)
    monkeypatch.setattr(web_jobs, "_TASKS", {})
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    store.reset_throttle()
    yield web_env
    from pipeline.ecommerce_video import fakes

    fakes.uninstall()
    web_jobs._FAKES_INSTALLED = False


async def _customer(client, name: str, username: str, budget: float | None = None) -> tuple[str, dict]:
    """Create a workspace with one member (as the local administrator); return (ws id, auth header)."""
    r = await client.post(f"{W}/admin/workspaces", json={"name": name, "monthly_budget_cny": budget})
    assert r.status_code == 201, r.text
    ws = r.json()["id"]
    r = await client.post(f"{W}/admin/users", json={"username": username, "password": PW, "workspace_id": ws})
    assert r.status_code == 201, r.text
    r = await client.post(f"{W}/auth/login", json={"username": username, "password": PW})
    assert r.status_code == 200, r.text
    return ws, {"Authorization": f"Bearer {r.json()['token']}"}


def test_password_hashing_and_rules():
    h = passwords.hash_password("abc12345")
    assert h.startswith("scrypt$") and "abc12345" not in h
    assert passwords.verify_password("abc12345", h)
    assert not passwords.verify_password("abc12346", h)
    assert not passwords.verify_password("abc12345", "garbage")
    assert passwords.check_strength("short1") and passwords.check_strength("12345678")
    assert passwords.check_strength("abcdefgh") and passwords.check_strength("abc12345") is None


@pytest.mark.asyncio
async def test_login_me_logout_and_throttle(env):
    client = env["client"]
    ws, auth = await _customer(client, "满杯奶茶", "alice")
    me = (await client.get(f"{W}/auth/me", headers=auth)).json()
    assert me["me"]["username"] == "alice" and me["me"]["workspace"] == {"id": ws, "name": "满杯奶茶"}
    assert me["me"]["is_admin"] is False and me["me"]["via_token"] is False
    assert me["usage"]["budget_cny"] is None

    # local access without a token is the system administrator in the default workspace
    me = (await client.get(f"{W}/auth/me")).json()["me"]
    assert me["via_token"] and me["is_admin"] and me["workspace"]["id"] == "default"

    assert (await client.post(f"{W}/auth/logout", headers=auth)).status_code == 204
    assert (await client.get(f"{W}/auth/me", headers=auth)).status_code == 401
    assert (await client.get(f"{W}/auth/me", headers={"Authorization": "Bearer ws1_bogus"})).status_code == 401

    for _ in range(store.MAX_FAILS_PER_USER):
        r = await client.post(f"{W}/auth/login", json={"username": "alice", "password": "wrong-pass-1"})
        assert r.status_code == 401 and r.json()["detail"] == "账号或密码不对"
    r = await client.post(f"{W}/auth/login", json={"username": "alice", "password": PW})
    assert r.status_code == 429
    # unknown accounts get the same answer as wrong passwords
    r = await client.post(f"{W}/auth/login", json={"username": "nobody", "password": PW})
    assert r.status_code == 401 and r.json()["detail"] == "账号或密码不对"


@pytest.mark.asyncio
async def test_admin_routes_need_an_administrator(env):
    client = env["client"]
    _ws, auth = await _customer(client, "客户甲", "alice")
    assert (await client.get(f"{W}/admin/workspaces", headers=auth)).status_code == 403
    assert (await client.post(f"{W}/admin/users", headers=auth, json={
        "username": "mallory", "password": PW, "workspace_id": "default", "is_admin": True,
    })).status_code == 403
    listing = (await client.get(f"{W}/admin/workspaces")).json()["workspaces"]
    assert listing[0]["is_default"] and {w["name"] for w in listing} == {"默认工作区", "客户甲"}
    bad = await client.post(f"{W}/admin/users", json={"username": "x", "password": "short", "workspace_id": "default"})
    assert bad.status_code == 400


@pytest.mark.asyncio
async def test_disabling_signs_out_and_password_change(env):
    client = env["client"]
    ws, auth = await _customer(client, "客户甲", "alice")
    users = (await client.get(f"{W}/admin/users", params={"workspace_id": ws})).json()["users"]
    uid = users[0]["id"]

    # a second browser, then a password change keeps only the current one
    r = await client.post(f"{W}/auth/login", json={"username": "alice", "password": PW})
    other = {"Authorization": f"Bearer {r.json()['token']}"}
    r = await client.post(f"{W}/auth/password", headers=auth, json={"old_password": "nope", "new_password": "new-pass-2"})
    assert r.status_code == 400
    r = await client.post(f"{W}/auth/password", headers=auth, json={"old_password": PW, "new_password": "new-pass-2"})
    assert r.status_code == 204
    assert (await client.get(f"{W}/auth/me", headers=auth)).status_code == 200
    assert (await client.get(f"{W}/auth/me", headers=other)).status_code == 401

    assert (await client.patch(f"{W}/admin/users/{uid}", json={"disabled": True})).status_code == 200
    assert (await client.get(f"{W}/auth/me", headers=auth)).status_code == 401
    r = await client.post(f"{W}/auth/login", json={"username": "alice", "password": "new-pass-2"})
    assert r.status_code == 401 and "停用" in r.json()["detail"]

    await client.patch(f"{W}/admin/users/{uid}", json={"disabled": False})
    assert (await client.patch(f"{W}/admin/workspaces/{ws}", json={"disabled": True})).status_code == 200
    r = await client.post(f"{W}/auth/login", json={"username": "alice", "password": "new-pass-2"})
    assert r.status_code == 401
    assert (await client.patch(f"{W}/admin/workspaces/default", json={"disabled": True})).status_code == 400


@pytest.mark.asyncio
async def test_customers_cannot_see_each_others_data(env):
    client = env["client"]
    _a, alice = await _customer(client, "客户甲", "alice")
    _b, bob = await _customer(client, "客户乙", "bob")

    # characters
    r = await client.post(f"{W}/characters", headers=alice, json={"display_name": "小满", "visual_tags": "girl"})
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    bob_chars = (await client.get(f"{W}/characters", headers=bob)).json()["characters"]
    assert key not in [c["key"] for c in bob_chars]
    assert all(c["builtin"] for c in bob_chars)  # bob still has the shared examples
    assert (await client.get(f"{W}/characters/{key}", headers=bob)).status_code == 404
    assert (await client.patch(f"{W}/characters/{key}", headers=bob, json={"description": "x"})).status_code == 404
    bob_opts = (await client.get(f"{W}/options", headers=bob)).json()["characters"]
    assert key not in [o["value"] for o in bob_opts]
    assert key in [o["value"] for o in (await client.get(f"{W}/options", headers=alice)).json()["characters"]]
    # the same name is fine in another workspace
    assert (await client.post(f"{W}/characters", headers=bob, json={"display_name": "小满", "visual_tags": "girl"})).status_code == 201
    r = await client.post(f"{W}/projects", headers=bob, json={"theme": "测试", "character": key})
    assert r.status_code == 400

    # projects
    r = await client.post(f"{W}/projects", headers=alice, json={"theme": "冬天爬山"})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    assert pid in [p["id"] for p in (await client.get(f"{W}/projects", headers=alice)).json()["items"]]
    assert pid not in [p["id"] for p in (await client.get(f"{W}/projects", headers=bob)).json()["items"]]
    assert pid not in [p["id"] for p in (await client.get(f"{W}/projects")).json()["items"]]
    assert (await client.get(f"{W}/projects/{pid}", headers=bob)).status_code == 404
    assert (await client.post(f"{W}/projects/{pid}/generate", headers=bob)).status_code == 404

    # products and brand kits
    r = await client.post(f"{W}/ecom/products", headers=alice, json={
        "title": "便携榨汁杯", "details": "无线充电", "images": [{"filename": "a.png", "data_base64": _b64(_png())}],
    })
    assert r.status_code == 201, r.text
    prod = r.json()["id"]
    assert (await client.get(f"{W}/ecom/products", headers=bob)).json()["products"] == []
    assert (await client.get(f"{W}/ecom/products/{prod}", headers=bob)).status_code == 404
    r = await client.post(f"{W}/ecom/jobs", headers=bob, json={"title": "x", "details": "y", "product_id": prod})
    assert r.status_code == 400
    kit = (await client.post(f"{W}/ecom/brand-kits", headers=alice, json={"name": "满杯"})).json()
    assert kit["is_default"] is True
    bob_kit = (await client.post(f"{W}/ecom/brand-kits", headers=bob, json={"name": "乙"})).json()
    assert bob_kit["is_default"] is True  # each workspace has its own default
    assert [k["id"] for k in (await client.get(f"{W}/ecom/brand-kits", headers=bob)).json()["brand_kits"]] == [bob_kit["id"]]
    assert (await client.patch(f"{W}/ecom/brand-kits/{kit['id']}", headers=bob, json={"name": "偷"})).status_code == 404

    # e-commerce jobs
    r = await client.post(f"{W}/ecom/jobs", headers=alice, json={
        "title": "便携榨汁杯", "details": "无线充电", "product_id": prod, "budget_cny": 5,
    })
    assert r.status_code == 201, r.text
    job = r.json()["job_id"]
    await asyncio.wait_for(web_jobs._TASKS[job], timeout=120)
    assert job in [j["job_id"] for j in (await client.get(f"{W}/ecom/jobs", headers=alice)).json()["jobs"]]
    assert job not in [j["job_id"] for j in (await client.get(f"{W}/ecom/jobs", headers=bob)).json()["jobs"]]
    for path in ("", "/video", "/cover"):
        assert (await client.get(f"{W}/ecom/jobs/{job}{path}", headers=bob)).status_code == 404
    assert (await client.post(f"{W}/ecom/jobs/{job}/brand", headers=bob, json={"brand_kit_id": None})).status_code == 404


@pytest.mark.asyncio
async def test_monthly_limit_blocks_paid_runs_and_settles_real_cost(env):
    client = env["client"]
    ws, alice = await _customer(client, "客户甲", "alice", budget=10)
    body = {"title": "便携榨汁杯", "details": "无线充电", "images": [{"filename": "a.png", "data_base64": _b64(_png())}]}

    r = await client.post(f"{W}/ecom/jobs", headers=alice, json={**body, "budget_cny": 15})
    assert r.status_code == 402 and "本月额度不够" in r.json()["detail"]
    assert (await client.get(f"{W}/ecom/jobs", headers=alice)).json()["jobs"] == []

    r = await client.post(f"{W}/ecom/jobs", headers=alice, json={**body, "budget_cny": 8})
    assert r.status_code == 201, r.text
    job = r.json()["job_id"]
    # while it runs the whole budget is held
    held = (await client.get(f"{W}/usage", headers=alice)).json()["usage"]
    assert held["spent_cny"] == 8 and held["remaining_cny"] == 2
    await asyncio.wait_for(web_jobs._TASKS[job], timeout=120)

    spent = web_jobs.spent_cny(job)
    assert 0 < spent <= 8
    data = (await client.get(f"{W}/usage", headers=alice)).json()
    assert data["usage"]["spent_cny"] == round(spent, 2)
    assert data["charges"][0]["kind"] == "ecom" and data["charges"][0]["status"] == "settled"
    admin_view = {w["id"]: w for w in (await client.get(f"{W}/admin/workspaces")).json()["workspaces"]}
    assert admin_view[ws]["spent_cny"] == round(spent, 2) and admin_view[ws]["monthly_budget_cny"] == 10

    # raising the limit lets the next run through; "no limit" (null) too
    assert (await client.patch(f"{W}/admin/workspaces/{ws}", json={"monthly_budget_cny": None})).json()[
        "monthly_budget_cny"
    ] is None
    me = (await client.get(f"{W}/auth/me", headers=alice)).json()
    assert me["usage"]["budget_cny"] is None and me["usage"]["remaining_cny"] is None


@pytest.mark.asyncio
async def test_reserve_settle_release_accounting(env):
    ws = (await store.create_workspace("记账测试", 5))["id"]
    token = set_current(Principal(workspace_id=ws, workspace_name="记账测试", user_id="u_x"))
    try:
        await usage.reserve("project", "P1", 3)
        await usage.reserve("project", "P1", 1.5)  # a regenerated shot adds to the open hold
        assert (await usage.summary())["spent_cny"] == 4.5
        with pytest.raises(usage.QuotaExceeded):
            await usage.reserve("ecom", "J1", 1)
        await usage.settle("project", "P1", 2)
        assert (await usage.summary())["spent_cny"] == 2
        await usage.reserve("ecom", "J1", 3)
        await usage.release("ecom", "J1")
        await usage.release("ecom", "J1")  # twice is harmless; settled charges stay
        assert (await usage.summary())["spent_cny"] == 2
        # a resumed job: more held, then settled to the cumulative real cost
        await usage.reserve("ecom", "J2", 2)
        await usage.settle("ecom", "J2", 1)
        await usage.reserve("ecom", "J2", 1)
        await usage.settle("ecom", "J2", 1.75)
        assert (await usage.summary())["spent_cny"] == 3.75
    finally:
        reset_current(token)


@pytest.mark.asyncio
async def test_last_admin_cannot_lock_everyone_out(env, monkeypatch):
    client = env["client"]
    r = await client.post(f"{W}/admin/users", json={
        "username": "boss", "password": PW, "workspace_id": "default", "is_admin": True,
    })
    uid = r.json()["id"]
    login = await client.post(f"{W}/auth/login", json={"username": "boss", "password": PW})
    boss = {"Authorization": f"Bearer {login.json()['token']}"}
    assert (await client.get(f"{W}/admin/workspaces", headers=boss)).status_code == 200
    assert (await client.patch(f"{W}/admin/users/{uid}", headers=boss, json={"disabled": True})).status_code == 400
    # without a shared access token the only administrator account cannot be demoted
    r = await client.patch(f"{W}/admin/users/{uid}", json={"is_admin": False})
    assert r.status_code == 400 and "最后一个管理员" in r.json()["detail"]
