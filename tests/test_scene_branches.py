from uuid import uuid4

import pytest
from config.settings import get_settings
from services.accounts import context, usage
from services.generation import (
    scene_budget as budget,
    scene_render as render,
    scene_studio as studio_api,
    scene_store as store,
)
from tests.scene_jobs import PID, ROOT, job, sample_media, quotes, reserve, order
from tests.scene_studio_support import studio, request, preview, apply, fork
from tests.test_web_api import web_env

pytestmark = pytest.mark.asyncio


async def test_audit_archive_restore_and_choose(studio):
    a = await fork(studio)
    c = a["client"]
    for i, (op, v) in enumerate(
        [("switch", 0), ("rename", 0), ("archive", 1), ("restore", 2), ("choose", 3)]
    ):
        body = dict(action=op, revision=1, meta_version=v, request_id=str(i))
        if op == "rename":
            body["name"] = "备选"
        for _ in range(2):
            result = await request(c, a["url"] + "/lifecycle", **body)
        if op == "archive":
            assert result["archived"]
            await request(
                c,
                a["url"] + "/commands",
                409,
                action="rename",
                revision=1,
                request_id="edit",
                scene_id=a["sid"],
                name="新",
            )
            with pytest.raises(store.Conflict):
                await quotes(a)
    idx = (await c.get(ROOT + "/studio")).json()
    assert len(idx["history"]) == 5
    assert [b["name"] for b in idx["branches"] if b["chosen"]] == ["备选"]
    for version in (0, 4):
        await request(
            c,
            a["url"] + "/lifecycle",
            409,
            revision=1,
            action="archive",
            request_id=uuid4().hex,
            meta_version=version,
        )
    assert (await c.get(a["url"] + "/studio")).json()["revision"] == 1


async def test_isolation_and_disabled(studio, monkeypatch):
    s = studio
    monkeypatch.setattr(get_settings(), "scene_studio_workspaces", "")
    assert (await s["client"].get(ROOT + "/studio")).status_code == 404
    assert (await s["client"].get(s["url"] + "/studio")).status_code == 404
    monkeypatch.setattr(get_settings(), "scene_studio_workspaces", "other")
    monkeypatch.setattr(get_settings(), "scene_graph_workspaces", "other")
    token = context.set_current(context.Principal("other"))
    try:
        with pytest.raises(LookupError):
            await studio_api.view(PID, s["bid"])
        with pytest.raises(LookupError):
            await studio_api.index(PID)
    finally:
        context.reset_current(token)


async def test_busy_origin_does_not_follow_switch(studio):
    s = studio
    a, b = await fork(s), await fork(s, "B")
    row, ticket = await reserve(a, "whole_scene")
    c = s["client"]
    await request(
        c, b["url"] + "/lifecycle", action="switch", request_id="switch", meta_version=0, revision=1
    )
    await request(
        c, a["url"] + "/lifecycle", 409, action="archive", request_id="hold", meta_version=0, revision=1
    )
    await request(
        c,
        a["url"] + "/commands",
        409,
        action="edit",
        request_id="edit",
        revision=1,
        shot_id=a["b"],
        visual="改写",
    )
    await preview(a, 1, 409, action="variant", target=a["sid"], mode="per_shot")
    await apply(b, 1, action="variant", target=b["sid"], mode="per_shot")
    await render.run(row, ticket)
    assert (await budget.get(PID, row.id))["status"] == "completed"
    assert (await c.get(b["url"] + "/renders")).json()["orders"] == []
    assert (await store.read(PID, a["bid"]))["revision"] == 1


async def test_freeze_explicit_take_undo_and_restore(studio):
    a, b = await fork(studio), await fork(studio, "B")
    orig = await store.read(PID, b["bid"])
    result = await order(a["client"], a["bid"], (await quotes(a))["per_shot"])
    selected = await request(
        a["client"], a["url"] + "/select", order_id=result["order_id"], revision=1, request_id="accept"
    )
    funds = await usage.summary()
    assert orig == await store.read(PID, b["bid"])
    args = dict(action="freeze", source=a["bid"], target=a["a"], version=2)
    await preview(b, 1, 422, **args, source_revision=1)
    frozen = await apply(b, 1, **args, source_revision=2)
    take = frozen["shots"][a["a"]]["takes"]["2"]
    assert take["frozen_from"]["sha256"] == selected["shots"][a["a"]]["takes"]["2"]["media"]["sha256"]
    assert "shot:" + a["b"] in frozen["planned"]
    back = await apply(b, 2, action="version", version=1, target=b["a"])
    assert not back["planned"]
    undone = await request(b["client"], b["url"] + "/commands", action="undo", revision=3, request_id="undo")
    assert undone["revision"] == 4 and undone["planned"] == frozen["planned"]
    assert selected == await store.read(PID, a["bid"])
    assert funds == await usage.summary()


async def test_stale_tab_and_duplicate_request(studio):
    s = studio
    req, info = await preview(s, action="variant", mode="per_shot", target=s["sid"])
    await apply(s, action="variant", mode="whole_scene", target=s["sid"])
    await request(s["client"], s["url"] + "/studio", 409, **req, preview_hash=info["preview_hash"])
    await request(
        s["client"],
        s["url"] + "/commands",
        409,
        action="link",
        source_id=s["sid"],
        scene_id=s["end"],
        revision=3,
        request_id="bypass",
    )
    assert (await usage.summary())["spent_cny"] == 0


async def test_explicit_choice_is_read_only_and_frozen(studio):
    a = await fork(studio)
    c = a["client"]
    normal = (await c.get(ROOT)).json()
    assert normal["studio_selection"] is None
    q = (await budget.preview(PID, a["bid"], None, budget.Options(revision=1)))["compose"]
    out = await order(c, a["bid"], q)
    await request(c, a["url"] + "/select", revision=1, order_id=out["order_id"], request_id="final")
    await request(c, a["url"] + "/lifecycle", action="choose", revision=2, request_id="pin", meta_version=0)
    projected = (await c.get(ROOT)).json()
    assert projected["studio_selection"]["asset_id"] == out["result"]["final"]["asset_id"]
    assert normal["final_video"] == projected["final_video"]
    await request(
        c,
        a["url"] + "/commands",
        action="edit",
        revision=2,
        request_id="edit",
        shot_id=a["a"],
        visual="调整镜头",
    )
    assert (await c.get(ROOT)).json()["studio_selection"] == projected["studio_selection"]
    await request(c, a["url"] + "/lifecycle", action="choose", revision=3, request_id="pin2", meta_version=1)
    current = (await c.get(ROOT)).json()["studio_selection"]
    assert current["revision"] == 3 and current["asset_id"] is None
