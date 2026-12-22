"""Stage 6a PostgreSQL migration and concurrent creation atomicity tests."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import os
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, inspect, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from config.settings import get_settings
from db import connection
from db.models import (
    Base,
    ConversationState,
    Experiment,
    ExperimentVariant,
    SceneBranch,
    SceneOrder,
    WebAsset,
    WebProject,
    Workspace,
)
from services.accounts import context
from services.generation import experiments, graph, scene_store


@pytest.mark.pg
@pytest.mark.asyncio
async def test_experiment_migration_029_up_down_up():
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
                schema = "exp_mig_" + uuid4().hex
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
                await conn.run_sync(WebProject.__table__.create)
                await conn.run_sync(SceneBranch.__table__.create)
                await conn.execute(WebProject.__table__.insert().values(id="OLD", conversation_id="keep-me"))
                await conn.execute(
                    SceneBranch.__table__.insert().values(
                        id="B0",
                        workspace_id="default",
                        project_id="OLD",
                        creation_key="baseline",
                        name="Old baseline",
                        head=1,
                    )
                )

                def check(db):
                    mig = importlib.import_module("db.migrations.versions.029_publish_experiments")
                    with Operations.context(MigrationContext.configure(db)):
                        for step in (mig.upgrade, mig.downgrade, mig.upgrade):
                            step()
                            tables = set(inspect(db).get_table_names(schema=schema))
                            active = step == mig.upgrade
                            assert ("experiments" in tables) == active
                            assert ("experiment_variants" in tables) == active
                            assert db.scalar(select(WebProject.conversation_id)) == "keep-me"
                            assert db.scalar(select(SceneBranch.name)) == "Old baseline"
                            if active:
                                assert db.scalar(text("select count(*) from experiments")) == 0
                                assert db.scalar(text("select count(*) from experiment_variants")) == 0

                await conn.run_sync(check)
                await txn.rollback()
        finally:
            await conn.close()
    finally:
        await engine.dispose()


@pytest.mark.pg
@pytest.mark.asyncio
async def test_concurrent_experiment_create_produces_single_experiment_and_three_branches(monkeypatch, tmp_path):
    url = os.getenv("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        pytest.skip("needs PostgreSQL")
    engine = create_async_engine(url, connect_args={"timeout": 3})
    try:
        try:
            async with engine.connect() as test_conn:
                await test_conn.execute(text("SELECT 1"))
        except (OSError, asyncio.TimeoutError):
            pytest.skip("PostgreSQL unavailable")

        schema = "exp_conc_" + uuid4().hex
        async with engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        scoped_engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
        try:
            async with scoped_engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            sf = async_sessionmaker(scoped_engine, expire_on_commit=False)

            cfg = get_settings()
            monkeypatch.setattr(cfg, "output_dir", tmp_path)
            monkeypatch.setattr(cfg, "scene_graph_workspaces", "default")
            monkeypatch.setattr(cfg, "scene_studio_workspaces", "default")
            monkeypatch.setattr(cfg, "experiment_workspaces", "default")
            monkeypatch.setattr(connection, "get_session_factory", lambda: sf)
            monkeypatch.setattr(
                scene_store, "extract_last_frame", lambda src, dest: open(dest, "wb").write(b"tail")
            )

            pdir = tmp_path / "CP"
            pdir.mkdir()
            (pdir / "s1.mp4").write_bytes(b"s1")
            (pdir / "cut.mp4").write_bytes(b"cut")
            cut_sha = hashlib.sha256(b"cut").hexdigest()

            async with sf() as db:
                db.add(Workspace(id="default", name="WS", monthly_budget_cny=100.0, disabled=False))
                db.add(WebProject(id="CP", conversation_id="CP", workspace_id="default", status="completed"))
                await db.flush()
                db.add(WebAsset(id="CS1", project_id="CP", rel_path="CP/s1.mp4", kind="video"))
                db.add(WebAsset(id="CCUT", project_id="CP", rel_path="CP/cut.mp4", kind="video"))
                clip = {
                    "clip_no": 1,
                    "scene_id": "S1",
                    "location": "bar",
                    "scene_summary": "杯身特写",
                    "narration_segment": "蓝色手冲杯",
                    "duration_sec": 4,
                    "current_version": 1,
                    "frame_options": [],
                    "versions": [{"n": 1, "path": str(pdir / "s1.mp4"), "script": graph.script_version({"scene_summary": "杯身特写"})}],
                }
                db.add(
                    ConversationState(
                        conversation_id="CP",
                        payload={
                            "completed_review": {
                                "enriched_clips": [clip],
                                "composed_from": {"1": 1},
                                "final_version": "cut",
                                "voice_key": "zh-mock",
                            },
                            "last_video_path": str(pdir / "cut.mp4"),
                        },
                    )
                )
                await db.commit()

            token = context.set_current(context.Principal("default", user_id="tester"))
            try:
                base = await scene_store.create("CP", scene_store.CreateBranch(request_id="base"))
                shot_id = base["scenes"][0]["members"][0]
                async with sf() as db:
                    db.add(
                        SceneOrder(
                            id="CORD",
                            workspace_id="default",
                            project_id="CP",
                            branch_id=base["branch_id"],
                            revision=1,
                            request_id="r-cord",
                            request_hash="a" * 64,
                            status="completed",
                            quote={"mode": "compose", "offline": True, "transition": "cut"},
                            actions=[{"kind": "post", "state": "done", "media": {"asset_id": "CCUT", "sha256": cut_sha}}],
                            outcome={"settled_cny": 0.26},
                        )
                    )
                    await db.commit()

                p_req = experiments.PreviewRequest(
                    name="并发测试",
                    parent_branch_id=base["branch_id"],
                    parent_revision=1,
                    account="acct",
                    variants=[
                        {"label": "A", "factor": "hook", "shot_id": shot_id, "narration": "手冲总发苦？"},
                        {"label": "B", "factor": "opening_shot", "shot_id": shot_id, "visual": "俯拍杯身"},
                        {"label": "C", "factor": "bgm", "bgm": {"filename": "chill_warm_pad.mp3"}},
                    ],
                )
                pv = await experiments.preview("CP", p_req)
                c_req = experiments.CreateExperimentRequest(
                    **p_req.model_dump(),
                    request_id="concurrent-click-1",
                    preview_hash=pv["preview_hash"],
                )
                res1, res2 = await asyncio.gather(
                    experiments.create("CP", c_req),
                    experiments.create("CP", c_req),
                )
                assert res1["id"] == res2["id"]
                async with sf() as db:
                    assert (await db.execute(select(func.count()).select_from(Experiment))).scalar_one() == 1
                    assert (await db.execute(select(func.count()).select_from(ExperimentVariant))).scalar_one() == 4
                    assert (await db.execute(select(func.count()).select_from(SceneBranch))).scalar_one() == 4  # 1 base + 3 drafts
            finally:
                context.reset_current(token)
        finally:
            await scoped_engine.dispose()
            async with engine.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
    finally:
        await engine.dispose()
