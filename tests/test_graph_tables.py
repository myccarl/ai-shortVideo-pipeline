"""Shadow graph tests use only web_env fakes and an isolated migration schema."""
import asyncio
import importlib
import json
import logging
import os
import uuid
from unittest.mock import AsyncMock

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import delete, inspect, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from api import web_api
from config.settings import get_settings
from db.models import GraphEdge, GraphNode, GraphVersion, WebProject
from scripts import graph_backfill
from services.accounts.context import Principal
from services.ecom import library
from services.generation import graph, graph_store as gs
from services.generation.state import ConversationStateStore
from tests.test_ecom_web import _png
from tests.test_web_api import web_env  # noqa: F401

BASE = "/api/v1/web/projects"
TABLES = (GraphNode, GraphVersion, GraphEdge)


def sample():
    return {
        "subjects": [{"id": "p_x", "version": "blue", "title": "杯"}],
        "enriched_clips": [
            {"clip_no": 1, "current_version": 2, "frame_pick": 2, "frame_options": [
                {"n": 1, "score": 0.4}, {"n": 2, "score": 0.7, "artifact": True}],
             "versions": [{"n": 1}, {"n": 2, "inputs": {"first_frame": "picked:#2"}}]},
            {"clip_no": 2, "current_version": 1, "subject_refs": ["p_x"], "versions": [
                {"n": 1, "first_frame_source": "chain", "chained_from": 1, "subject_versions": {"p_x": "red"}},
                {"n": 2, "first_frame_source": "fresh", "inputs": {"model": "fake"}},
            ]},
        ],
        "composed_from": {"1": 1, "2": 1}, "final_version": "cut",
    }


def test_projection_all_takes_and_missing_inputs():
    snap = gs.project(sample(), {"p_x": "blue"})
    assert snap.nodes == {"subject:p_x": "blue", "shot:0": "2", "shot:1": "1", "frame:0": "#2", "final": "cut"}
    assert snap.versions["shot:0", "1"]["upstream"] == {}
    assert snap.versions["shot:0", "2"]["upstream"] == {"frame:0": "#2"}
    assert snap.versions["shot:1", "1"]["upstream"] == {"shot:0": "1", "subject:p_x": "red"}
    assert snap.versions["shot:1", "2"]["inputs"]["model"] == "fake"
    assert snap.versions["final", "cut"]["upstream"] == {"shot:0": "1", "shot:1": "1"}
    assert snap.versions["frame:0", "#2"]["score"] == 0.7
    assert snap.versions["frame:0", "#2"]["picked"]
    assert not snap.versions["frame:0", "#1"]["picked"]
    assert {e[2] for e in snap.edges} == {"chain", "subject", "final", "derive"}


async def rows(env):
    await gs.drain()
    async with env["session_factory"]() as db:
        return [(await db.execute(select(cls.__table__).order_by(cls.id))).mappings().all() for cls in TABLES]


async def new(env, pid="P1", review=None):
    async with env["session_factory"]() as db:
        db.add(WebProject(id=pid, conversation_id="web:" + pid))
        await db.commit()
    await env["store"].save("web:" + pid, completed_review=review or sample())
    await gs.drain()


@pytest.mark.asyncio
async def test_idempotent_history_and_drift(web_env):
    review = sample()
    root = str(web_env["output_dir"])
    review["enriched_clips"][1]["versions"][1].update(
        path=root + "/job/file.mp4", note="本地 " + root + "/private", inputs={"nested": [root + "/foo"]})
    await new(web_env, review=review)
    before = await rows(web_env)
    assert list(map(len, before)) == [5, 8, 5]
    assert any(v["file_ref"] == "job/file.mp4" for v in before[1])
    assert root not in str(before)
    for _ in range(2):
        await gs.sync("P1", review, {"p_x": "blue"})
        assert await rows(web_env) == before
    assert not await gs.check("P1")
    review["enriched_clips"][1]["current_version"] = 2
    review.update(final_version="new", composed_from={"1": 2, "2": 2})
    await web_env["store"].save("web:P1", completed_review=review)
    assert not await gs.check("P1")
    assert len((await rows(web_env))[1]) == 9
    assert not any(e.kind == "chain" for e in (await gs.load("P1")).edges)
    async with web_env["session_factory"]() as db:
        await db.execute(delete(GraphEdge).where(GraphEdge.kind == "final"))
        await db.commit()
    assert await gs.check("P1")
    await web_env["store"].pop_keys("web:P1", "completed_review")
    assert not await gs.check("P1")
    assert not (await gs.load("P1")).nodes
    assert len((await rows(web_env))[1]) == 9


@pytest.mark.asyncio
async def test_live_three_shots_match_at_every_step(web_env, monkeypatch):
    monkeypatch.setattr(get_settings(), "first_frame_strategy", "chain")
    c = web_env["client"]
    product = library.create_product({"title": "咖啡杯"}, [("cup.png", _png())])["id"]
    created = await c.post(BASE, json={"theme": "手冲咖啡", "product_ids": [product]})
    pid = created.json()["id"]
    url = f"{BASE}/{pid}"

    async def verify():
        assert await gs.check(pid) == []
        report = await c.get(url + "/graph-check")
        assert report.status_code == 200 and report.json()["ok"], report.text
        assert str(web_env["output_dir"]) not in report.text
        detail = (await c.get(url)).json()
        stale = graph.stale(await gs.load(pid))
        for shot in detail["shots"]:
            reasons = stale.get(f"shot:{shot['index']}", [])
            assert any(r.kind == "chain" for r in reasons) == shot["chain_stale"]
            assert [r.subject_id for r in reasons if r.kind == "subject"] == shot["subject_stale"]
        assert ("final" in stale) == detail["final_stale"]
        return detail

    async def step(path, **body):
        response = await c.post(url + path, json=body)
        assert response.is_success, response.text
        return await verify()

    assert len((await step("/plans/2/select"))["shots"]) == 3
    assert (await c.patch(url + "/shots/0", json={"visual_prompt": "蓝杯特写"})).is_success
    await verify()
    await step("/clips/0/frames", n=2)
    await step("/clips/0/frames/pick", n=2)
    await step("/generate")
    for i in range(3):
        detail = await step(f"/clips/{i}/review", action="continue")
    assert detail["status"] == "completed"
    retake = await step("/clips/0/reshoot", note="暖一点")
    assert not retake["shots"][0]["frame_pick_stale"]
    assert retake["shots"][0]["versions"][1]["inputs"]["first_frame"] == "picked:#2"
    selected = await step("/clips/0/versions/2/select")
    assert selected["shots"][1]["chain_stale"] and selected["final_stale"]
    library.update_product(product, {}, [("cup.png", _png((30, 190, 90)))])
    assert all(s["subject_stale"] == [product] for s in (await verify())["shots"])
    await step("/products/refresh")
    plan = (await c.get(url + "/refresh-plan")).json()
    assert len(plan["items"]) == 4
    refreshed = await step("/refresh", plan_id=plan["plan_id"])
    assert [s["current_version"] for s in refreshed["shots"]] == [3, 2, 2]
    assert not graph.stale(await gs.load(pid))
    data = await rows(web_env)
    assert any(v["label"] == "#2" and v["picked"] for v in data[1])
    for table in data:
        for record in table:
            assert str(web_env["output_dir"]) not in json.dumps(dict(record), default=str)


@pytest.mark.asyncio
async def test_failure_fallback_and_switch(web_env, monkeypatch, caplog):
    c = web_env["client"]
    spy = AsyncMock(side_effect=RuntimeError("broken"))
    monkeypatch.setattr(gs, "sync", spy)
    caplog.set_level(logging.WARNING, logger=gs.__name__)
    pid = (await c.post(BASE, json={"theme": "继续生成"})).json()["id"]
    url = BASE + "/" + pid
    for path in ("/plans/1/select", "/generate"):
        assert (await c.post(url + path)).is_success
    for i in range(2):
        assert (await c.post(f"{url}/clips/{i}/review", json={"action": "continue"})).is_success
    await gs.drain()
    assert spy.await_count and "graph sync failed" in caplog.text
    assert (await c.get(url)).json()["status"] == "completed"
    assert (await web_env["store"].get("web:" + pid)).payload["completed_review"]["composed_from"]
    spy.reset_mock()
    await web_env["store"].save("other", completed_review=sample())
    await web_env["store"].save("web:" + pid, theme="no hook")
    offline = ConversationStateStore(session_factory=lambda: None)
    await offline.save("web:offline", completed_review=sample())
    await offline.pop_keys("web:offline", "completed_review")
    monkeypatch.setattr(get_settings(), "graph_dual_write", False)
    await new(web_env)
    await web_env["store"].pop_keys("web:P1", "completed_review")
    assert await rows(web_env) == [[], [], []]
    spy.assert_not_called()


@pytest.mark.asyncio
async def test_admin_workspace_and_delete_cascade(web_env, monkeypatch):
    await new(web_env)
    url = BASE + "/P1/graph-check"
    c = web_env["client"]
    assert (await c.get(url)).json()["counts"] == {"nodes": 5, "versions": 8, "edges": 5}
    with monkeypatch.context() as patch:
        patch.setattr(web_api, "_check_web_token", AsyncMock(return_value=Principal("default", user_id="user")))
        assert (await c.get(url)).status_code == 403
        patch.setattr(web_api, "_check_web_token", AsyncMock(return_value=Principal("other", is_admin=True)))
        assert (await c.get(url)).status_code == 404
    async with web_env["session_factory"]() as db:
        await db.execute(delete(WebProject).where(WebProject.id == "P1"))
        await db.commit()
    assert await rows(web_env) == [[], [], []]


@pytest.mark.asyncio
async def test_backfill_default_is_read_only(web_env, monkeypatch, capsys):
    monkeypatch.setattr(get_settings(), "graph_dual_write", False)
    await new(web_env)
    await new(web_env, pid="P2", review={"final_stale": True})
    assert await graph_backfill.run() == 0
    assert await rows(web_env) == [[], [], []]
    assert "dry-run projects=2 differences=2" in capsys.readouterr().out
    assert await graph_backfill.run(project_id="P1", apply=True) == 0
    assert not await gs.check("P1") and await gs.check("P2")
    assert await graph_backfill.run(apply=True) == 0
    before = await rows(web_env)
    assert await graph_backfill.run(apply=True) == 0
    assert await rows(web_env) == before
    assert all(not diff for diff in await asyncio.gather(gs.check("P1"), gs.check("P2")))
    assert graph.stale(await gs.load("P2")) == {"final": [graph.Reason("final")]}


def test_single_migration_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert script.get_heads() == ["039"]
    assert script.get_revision("039").down_revision == "038"
    assert script.get_revision("038").down_revision == "037"
    assert script.get_revision("037").down_revision == "036"
    assert script.get_revision("036").down_revision == "035"
    assert script.get_revision("035").down_revision == "034"
    assert script.get_revision("034").down_revision == "033"
    assert script.get_revision("033").down_revision == "032"
    assert script.get_revision("032").down_revision == "031"
    assert script.get_revision("031").down_revision == "030"
    assert script.get_revision("030").down_revision == "029"
    assert script.get_revision("029").down_revision == "028"
    assert script.get_revision("028").down_revision == "027"
    assert script.get_revision("027").down_revision == "026"
    assert script.get_revision("026").down_revision == "025"
    assert script.get_revision("025").down_revision == "024"
    assert script.get_revision("024").down_revision == "023"
    assert script.get_revision("023").down_revision == "022"
    assert script.get_revision("022").down_revision == "021"
    assert script.get_revision("021").down_revision == "020"
    assert script.get_revision("020").down_revision == "019"
    assert script.get_revision("019").down_revision == "018"


@pytest.mark.pg
@pytest.mark.asyncio
async def test_migration_round_trip_in_temporary_schema():
    url = os.getenv("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        pytest.skip("needs PostgreSQL")
    engine = create_async_engine(url, connect_args={"timeout": 3})
    try:
        try:
            conn = await engine.connect()
        except (OSError, TimeoutError):
            pytest.skip("PostgreSQL unavailable")
        async with conn.begin() as tx:
            schema = "test_graph_" + uuid.uuid4().hex
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(WebProject.__table__.create)

            def migrate(db):
                revision = importlib.import_module("db.migrations.versions.019_project_graph")
                with Operations.context(MigrationContext.configure(db)):
                    revision.upgrade()
                    assert set(inspect(db).get_table_names(schema=schema)) == {
                        "web_projects", "graph_nodes", "graph_versions", "graph_edges"}
                    frames = importlib.import_module("db.migrations.versions.021_frame_review")
                    frames.upgrade()
                    assert {"frame_batches", "frame_evaluations"} <= set(inspect(db).get_table_names(schema=schema))
                    selections = importlib.import_module("db.migrations.versions.022_selection_events")
                    for _ in range(2):
                        selections.upgrade()
                        takes = importlib.import_module("db.migrations.versions.023_take_batches")
                        takes.upgrade()
                        assert "take_batches" in inspect(db).get_table_names(schema=schema)
                        approval = importlib.import_module("db.migrations.versions.024_controlled_approval")
                        approval.upgrade()
                        assert {"approval_policies", "approval_audit"} <= set(inspect(db).get_table_names(schema=schema))
                        approval.downgrade()
                        takes.downgrade()
                        assert "selection_events" in inspect(db).get_table_names(schema=schema)
                        selections.downgrade()
                    frames.downgrade()
                    frames.upgrade()
                    frames.downgrade()
                    revision.downgrade()
                    assert inspect(db).get_table_names(schema=schema) == ["web_projects"]

            await conn.run_sync(migrate)
            await tx.rollback()
    finally:
        if "conn" in locals():
            await conn.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_delayed_writer_keeps_prior_cut_but_never_restores_old_selection(web_env):
    old = sample()
    current = {**old, "final_version": "new-cut", "composed_from": {"1": 2, "2": 1}}
    await new(web_env, review=current)
    await gs.sync("P1", committed=old)
    assert await gs.check("P1") == []
    assert (await gs.load("P1")).nodes["final"] == "new-cut"
    assert {"cut", "new-cut"} <= {v["label"] for v in (await rows(web_env))[1]}
