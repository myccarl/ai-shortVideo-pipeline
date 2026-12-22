"""Only isolated fixtures: HTTP / SQLite, plus a temporary PostgreSQL schema."""
import asyncio
import importlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from api import web_api
from config.settings import get_settings
from db.models import ConversationState, SceneBranch, SceneRevision, WebAsset, WebProject
from services.accounts.context import Principal
from services.generation import graph, scene_store
from tests.test_web_api import web_env  # noqa: F401

BASE = "/api/v1/web/projects/P/branches"


@pytest_asyncio.fixture
async def env(web_env, monkeypatch):
    monkeypatch.setattr(get_settings(), "scene_graph_workspaces", "default, other")
    monkeypatch.setattr(scene_store, "extract_last_frame", lambda src, dest: Path(dest).write_bytes(Path(src).read_bytes()))
    root = web_env["output_dir"]
    clips = []
    async with web_env["session_factory"]() as db:
        for pid in ("P", "Q"):
            db.add(WebProject(id=pid, conversation_id=pid, status="completed"))
        await db.flush()
        for key in ("a", "b", "c", "cut", "pic"):
            path = root / key
            path.write_bytes(key.encode())
            db.add(WebAsset(id=key, project_id="P", rel_path=key, kind="image" if key == "pic" else "video"))
        for i, key in enumerate(("a", "b", "c")):
            clip = {"scene_summary": key, "clip_no": i+1, "scene_id": "S", "location": "home",
                    "current_version": 1, "duration_sec": 4}
            take = {"n": 1, "path": str(root / key), "script": graph.script_version(clip)}
            if i:
                take.update(first_frame_source="chain", chained_from=1)
            clip.update(versions=[take], frame_options=[{"n": 1, "path": str(root / "pic")}] if i == 2 else [])
            clips.append(clip)
        review = {"enriched_clips": clips, "composed_from": {"1": 1, "2": 1, "3": 1}, "final_version": "cut"}
        db.add(ConversationState(conversation_id="P", payload={
            "completed_review": review, "last_video_path": str(root / "cut")}))
        await db.commit()
    return web_env


async def post(client, url=BASE, status=200, **kwargs):
    body = {"request_id": uuid4().hex, **kwargs}
    response = await client.post(url, json=body)
    assert response.status_code == status, response.text[:300]
    return response.json()


@pytest.mark.asyncio
async def test_read_only_import_replay_and_undo(env):
    client = env["client"]
    assert (await client.get(BASE)).json() == {"branches": [], "has_snapshot": True}
    async with env["session_factory"]() as db:
        original = (await db.get(ConversationState, "P")).payload
        assert not (await db.execute(select(SceneBranch))).scalars().all()
    start = await post(client)
    assert start == await post(client)
    assert start["ready"] and start["charged_cny"] == 0
    assert str(env["output_dir"]) not in json.dumps(start)
    assert len((await client.get(BASE)).json()["branches"]) == 1
    url = BASE + "/" + start["branch_id"]
    a, b, c = start["scenes"]
    req = dict(revision=1, action="merge", scene_id=a["id"], source_id=b["id"], request_id="merge")
    merged = await post(client, url + "/commands", **req)
    assert merged["revision"] == 2 and len(merged["scenes"]) == 2
    assert merged == await post(client, url + "/commands", **req)
    await post(client, url + "/commands", status=409, **{**req, "confirm": True})
    await post(client, url + "/commands", status=409, revision=1, action="undo")
    reordered = await post(client, url + "/commands", revision=2, action="reorder", order=[c["id"], a["id"]])
    assert "final" in reordered["planned"]
    undo = await post(client, url + "/commands", revision=3, action="undo")
    assert undo["estimate_cny"] == 0 and undo["scenes"] == merged["scenes"]
    undo = await post(client, url + "/commands", revision=4, action="undo")
    assert undo["scenes"] == start["scenes"] and undo["revision"] == 5
    await post(client, url + "/commands", status=422, revision=5, action="undo")
    assert (await client.get(url + "/graph?revision=2")).json()["scenes"] == merged["scenes"]
    async with env["session_factory"]() as db:
        assert (await db.get(ConversationState, "P")).payload == original
        assert len((await db.execute(select(SceneRevision))).scalars().all()) == 5


@pytest.mark.asyncio
async def test_branch_isolation_and_material_loss(env):
    client = env["client"]
    start = await post(client)
    parent = start["branch_id"]
    request = dict(request_id="fork", parent_id=parent, revision=1, name="分支 B")
    fork = await post(client, **request)
    assert fork == await post(client, **request)
    await post(client, status=409, **{**request, "name": "other"})
    assert start["shots"] == fork["shots"] and start["results"] == fork["results"]
    url = BASE + "/" + fork["branch_id"]
    k = start["scenes"][0]["members"][0]
    edited = await post(client, url + "/commands", revision=1, action="edit", shot_id=k, visual="新画面")
    assert len(edited["planned"]) == 4
    assert (await client.get(BASE + "/" + parent + "/graph")).json() == start
    await post(client, url + "/commands", status=422, action="split", scene_id="fake", revision=2)
    last = start["scenes"][-1]["members"][0]
    independent = await post(client, url + "/commands", action="frame", revision=2, shot_id=last, frame_id="pic")
    assert independent["shots"][last]["source"] == {"frame": "pic"}
    (env["output_dir"] / "pic").unlink()
    (env["output_dir"] / "a").write_bytes(b"changed")
    unavailable = (await client.get(url + "/graph")).json()
    assert {e["code"] for e in unavailable["errors"]} == {"missing_video", "missing_frame"}
    assert not unavailable["ready"] and unavailable["estimate_cny"] is None
    await post(client, BASE + "/" + parent + "/commands", status=422, revision=1,
               action="frame", shot_id=last, frame_id="pic")
    assert (await client.get(BASE + "/" + parent + "/graph")).json()["head"] == 1


@pytest.mark.asyncio
async def test_scope_missing_review_and_disabled(env, monkeypatch):
    client = env["client"]
    other = BASE.replace("/P/", "/Q/")
    assert not (await client.get(other)).json()["has_snapshot"]
    assert "逐镜快照" in (await post(client, other, status=409))["detail"]
    start = await post(client)
    bid = start["branch_id"]
    await post(client, other, parent_id=bid, revision=1, status=404)
    await post(client, status=404, parent_id=bid, revision=88)
    await post(client, status=422, parent_id=bid)
    await post(client, status=422, workspace_id="default")
    monkeypatch.setattr(get_settings(), "scene_graph_workspaces", "")
    assert (await client.get(BASE)).status_code == 404
    await post(client, status=404)
    monkeypatch.setattr(get_settings(), "scene_graph_workspaces", "other")

    async def outsider(*args, **kwargs):
        return Principal("other")

    monkeypatch.setattr(web_api, "_check_web_token", outsider)
    assert (await client.get(BASE + "/" + bid + "/graph")).status_code == 404
    await post(client, BASE + "/" + bid + "/commands", revision=1, action="undo", status=404)


@pytest.mark.asyncio
async def test_mismatch_blocks_writes(env):
    client = env["client"]
    bid = (await post(client))["branch_id"]
    async with env["session_factory"]() as db:
        row = await db.get(SceneRevision, (bid, 1))
        row.projection = {}
        await db.commit()
    assert (await client.get(f"{BASE}/{bid}/graph")).status_code == 409
    await post(client, f"{BASE}/{bid}/commands", revision=1, action="undo", status=409)


@pytest.mark.pg
@pytest.mark.asyncio
async def test_migration_is_additive_and_reversible():
    url = os.getenv("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        pytest.skip("needs PostgreSQL")
    engine = create_async_engine(url, connect_args={"timeout": 3})
    try:
        try:
            conn = await engine.connect()
        except (OSError, asyncio.TimeoutError):
            pytest.skip("PostgreSQL unavailable")
        try:
            async with conn.begin() as txn:
                schema = "scene_test_" + uuid4().hex
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
                await conn.run_sync(WebProject.__table__.create)
                await conn.execute(WebProject.__table__.insert().values(id="OLD", conversation_id="unchanged"))

                def check(db):
                    migration = importlib.import_module("db.migrations.versions.025_scene_graph")
                    with Operations.context(MigrationContext.configure(db)):
                        for step in (migration.upgrade, migration.downgrade, migration.upgrade):
                            step()
                            tables = set(inspect(db).get_table_names(schema=schema))
                            expected = set() if step == migration.downgrade else {"scene_branches", "scene_revisions"}
                            assert tables == {"web_projects"} | expected
                            assert db.scalar(select(WebProject.conversation_id)) == "unchanged"
                            for name in expected:
                                assert db.scalar(text(f"select count(*) from {name}")) == 0
                        orders = importlib.import_module("db.migrations.versions.026_scene_orders")
                        tables = set(inspect(db).get_table_names(schema=schema))
                        for step in (orders.upgrade, orders.downgrade, orders.upgrade):
                            step()
                            expected = set() if step == orders.downgrade else {"scene_orders"}
                            assert set(inspect(db).get_table_names(schema=schema)) == tables | expected
                            assert db.scalar(select(WebProject.conversation_id)) == "unchanged"
                            if expected:
                                assert db.scalar(text("select count(*) from scene_orders")) == 0
                        studio = importlib.import_module("db.migrations.versions.027_scene_studio")
                        db.execute(text("""insert into scene_branches
                            (id,project_id,workspace_id,name,creation_key,head)
                            values ('base','OLD','default','Old branch','baseline',1)"""))
                        for step in (studio.upgrade, studio.downgrade, studio.upgrade):
                            step()
                            active = step == studio.upgrade
                            assert ("scene_branch_events" in inspect(db).get_table_names(schema=schema)) == active
                            assert db.scalar(text("select name from scene_branches")) == "Old branch"
                            if active:
                                assert db.scalar(text("select chosen from scene_branches"))
                                assert not db.scalar(text("select archived from scene_branches"))
                        compare = importlib.import_module("db.migrations.versions.028_scene_comparisons")
                        for step in (compare.upgrade, compare.downgrade, compare.upgrade):
                            step()
                            active = step == compare.upgrade
                            assert ("scene_comparisons" in inspect(db).get_table_names(schema=schema)) == active
                            assert db.scalar(text("select name from scene_branches")) == "Old branch"
                            if active:
                                assert db.scalar(text("select count(*) from scene_comparisons")) == 0

                await conn.run_sync(check)
                await txn.rollback()
        finally:
            await conn.close()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_frozen_whole_render_survives_storage_split_and_undo(env):
    """Supply an already archived fixture via the internal writer, never via a client path."""
    from services.generation import scene_graph as sg

    client = env["client"]
    start = await post(client)
    bid = start["branch_id"]
    url = f"{BASE}/{bid}"
    a, b, c = start["scenes"]
    merged = await post(client, url + "/commands", action="merge", revision=1,
                        scene_id=a["id"], source_id=b["id"])
    async with env["session_factory"]() as db:
        from copy import deepcopy
        branch = await db.get(SceneBranch, bid)
        doc = deepcopy((await db.get(SceneRevision, (bid, 2))).snapshot)
        s = doc["scenes"][0]
        (env["output_dir"] / "whole").write_bytes(b"offline result fixture")
        asset = WebAsset(id="R", project_id="P", rel_path="whole", kind="video")
        db.add(asset)
        s["whole"] = sg.whole_version(doc, s, scene_store._media(asset, tail=True), render_id="version",
                                       input_hash="frozen", source_revision=2, model="fake",
                                       parameters={"audio": "off"}, latest={})
        req = scene_store.CreateBranch(request_id="fixture")
        saved = await scene_store._append(db, branch, req, doc, "fixture", 2)
    assert (await client.get(url + "/graph")).json() == saved
    assert len(saved["results"][a["id"]]["assets"]) == 1
    assert saved["direct"]["shot:" + c["members"][0]] == ["chain"]
    split = await post(client, url + "/commands", revision=3, action="split",
                       scene_id=a["id"], shot_id=b["members"][0])
    assert split["shots"] == merged["shots"]
    restored = await post(client, url + "/commands", revision=4, action="undo")
    assert restored["results"] == saved["results"]
    (env["output_dir"] / "whole").unlink()
    missing = (await client.get(url + "/graph")).json()
    assert missing["errors"] == [{"scene_id": a["id"], "code": "missing_video", "asset_id": "R"}]


@pytest.mark.asyncio
async def test_missing_video_cannot_be_selected_or_linked(env):
    client = env["client"]
    start = await post(client)
    a, b, c = start["scenes"]
    url = BASE + "/" + start["branch_id"]
    key = c["members"][0]
    await post(client, url + "/commands", action="frame", shot_id=key, frame_id="pic", revision=1)
    (env["output_dir"] / "b").write_bytes(b"")
    await post(client, url + "/commands", status=422, action="link", source_id=b["id"], scene_id=c["id"], revision=2)
    (env["output_dir"] / "c").unlink()
    await post(client, url + "/commands", status=422, action="select", shot_id=key, version=1, revision=2)
    assert (await client.get(url + "/graph")).json()["revision"] == 2


@pytest.mark.asyncio
async def test_import_respects_existing_script_frame_and_composition(env):
    client = env["client"]
    async with env["session_factory"]() as db:
        row = await db.get(ConversationState, "P")
        payload = json.loads(json.dumps(row.payload))
        review = payload["completed_review"]
        clip = review["enriched_clips"][2]
        clip["versions"][0].update(first_frame_source="picked", visual={"frame_pick": 1})
        review["composed_from"]["3"] = 42
        clip["scene_summary"] = "changed"
        row.payload = payload
        await db.commit()
    start = await post(client)
    k = start["scenes"][2]["members"][0]
    assert start["shots"][k]["source"] == {"frame": "pic"}
    assert start["direct"] == {"shot:" + k: ["script"], "final": ["final"]}
    assert start["errors"] == []
    await post(client, parent_id=start["branch_id"], revision=1, request_id="baseline", status=422)
