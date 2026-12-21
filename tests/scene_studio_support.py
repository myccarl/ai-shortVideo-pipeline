from uuid import uuid4
import pytest_asyncio
from config.settings import get_settings
from tests.scene_jobs import ROOT


@pytest_asyncio.fixture
async def studio(job, monkeypatch):
    monkeypatch.setattr(get_settings(), "scene_studio_workspaces", "default")
    a, b = job["doc"]["scenes"]
    return dict(
        **job,
        url=ROOT + "/branches/" + job["bid"],
        a=a["members"][0],
        b=a["members"][1],
        c=b["members"][0],
        end=b["id"],
    )


async def request(client, path, status=200, **kwargs):
    response = await client.post(path, json=kwargs)
    assert response.status_code == status, response.text[:380]
    return response.json()


async def preview(s, revision=2, status=200, **kw):
    req = dict(request_id=uuid4().hex, revision=revision, **kw)
    info = await request(s["client"], s["url"] + "/studio/preview", status, **req)
    return req, info


async def apply(s, revision=2, **kw):
    req, info = await preview(s, revision, **kw)
    return await request(s["client"], s["url"] + "/studio", **req, preview_hash=info["preview_hash"])


async def fork(s, name="A", revision=2):
    result = await request(
        s["client"],
        ROOT + "/branches",
        request_id=uuid4().hex,
        parent_id=s["bid"],
        revision=revision,
        name=name,
    )
    bid = result["branch_id"]
    return dict(**{**s, "bid": bid, "url": ROOT + "/branches/" + bid, "doc": result})
