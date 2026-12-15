"""Round W2: every take is kept as a version; the clip under review can switch back for free;
edit requests show up as user messages in the project conversation."""
from __future__ import annotations

import httpx
import pytest

from tests.test_web_api import web_env  # noqa: F401 - pytest fixture


@pytest.mark.asyncio
async def test_regenerate_keeps_versions_and_select_switches_back(web_env):
    client: httpx.AsyncClient = web_env["client"]
    pid = (await client.post("/api/v1/web/projects", json={"theme": "版本测试", "mode": "vertical"})).json()["id"]
    assert (await client.post(f"/api/v1/web/projects/{pid}/plans/1/select")).status_code == 200
    assert (await client.post(f"/api/v1/web/projects/{pid}/generate")).status_code == 202

    d = (await client.get(f"/api/v1/web/projects/{pid}")).json()
    shot0 = d["shots"][0]
    assert [v["n"] for v in shot0["versions"]] == [1] and shot0["versions"][0]["note"] == "初版"
    assert shot0["current_version"] == 1 and shot0["versions"][0]["url"].startswith("/api/v1/web/assets/")

    r = await client.post(f"/api/v1/web/projects/{pid}/clips/0/review", json={"action": "regenerate", "note": "光线暗一点"})
    assert r.status_code == 202
    d = (await client.get(f"/api/v1/web/projects/{pid}")).json()
    shot0 = d["shots"][0]
    assert [v["n"] for v in shot0["versions"]] == [1, 2]
    assert shot0["versions"][1]["note"] == "光线暗一点" and shot0["current_version"] == 2
    assert shot0["versions"][0]["url"] != shot0["versions"][1]["url"]

    sel = await client.post(f"/api/v1/web/projects/{pid}/clips/0/versions/1/select")
    assert sel.status_code == 200, sel.text
    assert sel.json()["shots"][0]["current_version"] == 1
    assert (await client.post(f"/api/v1/web/projects/{pid}/clips/0/versions/9/select")).status_code == 400
    assert (await client.post(f"/api/v1/web/projects/{pid}/clips/1/versions/1/select")).status_code == 400

    users = [e for e in sel.json()["events"] if e["type"] == "user"]
    assert users and users[-1]["payload"]["text"] == "@镜头1 光线暗一点"

    # continuing locks the chosen take and moves on
    assert (await client.post(f"/api/v1/web/projects/{pid}/clips/0/review", json={"action": "continue"})).status_code == 202
    d = (await client.get(f"/api/v1/web/projects/{pid}")).json()
    assert d["shots"][0]["status"] == "locked" and d["shots"][0]["current_version"] == 1
    assert d["current_review_index"] == 1
