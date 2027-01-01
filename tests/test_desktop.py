"""The desktop app shell: who may call it, where keys go, and spending in one local file."""
from __future__ import annotations

import sys

import httpx
import pytest

import db.connection as db_connection
import integrations.llm_client as llm
from config.settings import get_settings
from desktop import key_check, server
from desktop import keys as K
from desktop.local_db import use_sqlite
from desktop.server import create_app
from services.accounts import usage

HOST = "127.0.0.1:47615"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(K, "_mac_keychain", lambda: None)
    if sys.platform != "win32":  # the encryption itself is part of Windows
        monkeypatch.setattr(K, "_dpapi", lambda _name, raw: raw[::-1])
    for field in K.NAMES.values():
        monkeypatch.setattr(get_settings(), field.lower(), "")
    monkeypatch.setattr(llm, "_deepseek", None)
    monkeypatch.setattr(llm, "_glm", None)
    monkeypatch.setattr(db_connection, "get_session_factory", None)
    monkeypatch.delenv("WEB_ACCESS_TOKEN", raising=False)
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<title>page</title>")
    (web / "assets" / "a.js").write_text("1")
    async def answer(name, key):
        return {"bad": "wrong", "offline": "unknown"}.get(key, "ok")
    monkeypatch.setattr(server, "check", answer)
    engine = use_sqlite(tmp_path / "studio.db")
    yield create_app(web, tmp_path, 47615)
    engine.dispose()


def client(app, host=HOST):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"http://{host}")


@pytest.mark.asyncio
@pytest.mark.parametrize("flag, expected", [
    ("false", False), ("0", False), ("", False), ("unknown", False),
    ("1", True), (" True ", True), ("YES", True), ("on", True),
])
async def test_desktop_and_product_page_report_the_actual_pipeline(app, monkeypatch, flag, expected):
    from services.generation.fakes import is_fake_pipeline_enabled

    monkeypatch.setenv("WEB_FAKE_PIPELINE", flag)
    async with client(app) as c:
        settings = (await c.get("/api/v1/desktop/settings")).json()
        options = (await c.get("/api/v1/web/ecom/options")).json()
    assert settings["fake_mode"] is options["fake_mode"] is is_fake_pipeline_enabled() is expected


@pytest.mark.asyncio
async def test_desktop_disables_offer_cards_before_billing(app, monkeypatch):
    import api.ecom_api as ecom

    async def unexpected(*args, **kwargs):
        pytest.fail("desktop must not reserve or draft a price card")

    monkeypatch.setattr(ecom, "_reserve_or_402", unexpected)
    monkeypatch.setattr(ecom.offer_card, "draft_points", unexpected)
    monkeypatch.setattr(ecom.offer_card, "unavailable_reason", lambda: "")
    async with client(app) as c:
        base = "/api/v1/web/ecom"
        options = (await c.get(base + "/options")).json()
        assert "桌面" in options["offer_card"]["unavailable"]
        for endpoint, body in [
            ("/jobs", {"title": "test", "offer_card": {}}),
            ("/offer-points", {"title": "test"}),
            ("/jobs/web-1/offer-card", {"offer_card": {}}),
        ]:
            resp = await c.post(base + endpoint, json=body)
            assert resp.status_code == 400
            assert resp.json()["detail"] == options["offer_card"]["unavailable"]


@pytest.mark.asyncio
async def test_only_the_apps_own_window_may_use_it(app):
    ping = "/api/v1/desktop/ping"
    async with client(app) as c:
        assert (await c.get(ping)).status_code == 200
        assert (await c.get(ping, headers={"Origin": f"http://{HOST}"})).status_code == 200
        for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Host": "evil.example:47615"},
                        {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                        {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}):
            assert (await c.get(ping, headers=headers)).status_code == 403, headers
        # a link to the page itself may be followed
        opened = await c.get("/ecom", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
        assert opened.status_code == 200 and "page" in opened.text


@pytest.mark.asyncio
async def test_pages_scripts_and_missing_features(app):
    async with client(app) as c:
        assert (await c.get("/assets/a.js")).headers["content-type"].startswith("text/javascript")
        assert (await c.get("/ecom/web-1")).text == "<title>page</title>"
        gone = await c.get("/api/v1/web/projects")
        assert gone.status_code == 404 and "试验版" in gone.json()["detail"]
        assert (await c.get("/api/v1/web/ecom/jobs")).status_code == 200


@pytest.mark.asyncio
async def test_keys_are_encrypted_used_at_once_and_never_sent_back(app, tmp_path):
    secret = "test-key-1234567890"
    async with client(app) as c:
        put = await c.put("/api/v1/desktop/keys", json={"keys": {"kling": f" {secret} ", "glm": "test-glm"}})
        assert put.json()["keys"] == {"deepseek": False, "glm": True, "kling": True, "voice": False}
        shown = await c.get("/api/v1/desktop/settings")
        assert secret not in shown.text + put.text
        assert secret.encode() not in (tmp_path / "keys.dat").read_bytes()
        assert get_settings().kling_api_key == secret
        # one key can go without touching the others
        await c.put("/api/v1/desktop/keys", json={"keys": {"kling": ""}})
        assert get_settings().kling_api_key == "" and get_settings().glm_api_key == "test-glm"
        assert (await c.put("/api/v1/desktop/keys", json={"keys": {"glm": "two words"}})).status_code == 400
        assert (await c.put("/api/v1/desktop/keys", json={"keys": {"other": "x"}})).status_code == 400
    assert K.KeyStore(tmp_path / "keys.dat").load() == {"glm": "test-glm"}


@pytest.mark.asyncio
async def test_a_refused_key_is_not_saved_and_no_network_does_not_block(app):
    async with client(app) as c:
        await c.put("/api/v1/desktop/keys", json={"keys": {"glm": "good"}})
        res = (await c.put("/api/v1/desktop/keys", json={"keys": {"glm": "bad", "kling": "offline"}})).json()
    assert res["wrong"] == ["glm"] and res["unchecked"] == ["kling"] and res["keys"]["glm"]
    assert get_settings().glm_api_key == "good" and get_settings().kling_api_key == "offline"


@pytest.mark.asyncio
@pytest.mark.parametrize("name, status, body, verdict", [
    ("deepseek", 200, {"data": []}, "ok"), ("glm", 401, {}, "wrong"), ("glm", 500, {}, "unknown"),
    ("kling", 401, {"code": 1002}, "wrong"), ("kling", 400, {"code": 1201}, "ok"),
    ("kling", 429, {"code": 1102}, "unknown"), ("deepseek", None, {}, "unknown"),
])
async def test_what_each_answer_means(monkeypatch, name, status, body, verdict):
    def handler(request):
        assert request.method == "GET" and request.headers["authorization"] == "Bearer k"
        if status is None:
            raise httpx.ConnectError("offline")
        return httpx.Response(status, json=body)
    real = httpx.AsyncClient
    monkeypatch.setattr(key_check.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    assert await key_check.check(name, "k") == verdict


def test_a_key_file_from_another_computer_counts_as_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(K, "_mac_keychain", lambda: None)
    def refuse(*_a):
        raise OSError("not this user")
    monkeypatch.setattr(K, "_dpapi", refuse)
    (tmp_path / "keys.dat").write_bytes(b"AAAA")
    assert K.KeyStore(tmp_path / "keys.dat").load() == {}


@pytest.mark.asyncio
async def test_spending_is_kept_in_the_local_file(app, tmp_path):
    await usage.reserve("ecom", "web-1", 20, title="tea")
    await usage.settle("ecom", "web-1", 5.24)
    async with client(app) as c:
        assert (await c.get("/api/v1/web/auth/me")).json()["usage"]["spent_cny"] == 5.24
    engine = use_sqlite(tmp_path / "studio.db")  # as after a restart
    assert (await usage.summary())["spent_cny"] == 5.24
    engine.dispose()
