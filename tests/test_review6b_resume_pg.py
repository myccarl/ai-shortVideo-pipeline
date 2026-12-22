"""Run only against a dedicated, disposable, migrated offline PostgreSQL test database."""
import asyncio
import os
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from config.settings import get_settings
from db import connection
from db.models import Workspace
from scripts import experiment_batch_demo as demo
from services.accounts import context, usage
from services.generation import experiment_batch as eb


@pytest.mark.pg
@pytest.mark.asyncio
async def test_resume_workspace_hold_is_atomic(monkeypatch, tmp_path):
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://") or os.environ.get("REVIEW_ISOLATED") != "1":
        pytest.skip("requires isolated PostgreSQL and REVIEW_ISOLATED=1")
    from urllib.parse import urlparse
    parsed = urlparse(url)
    assert parsed.hostname in {"127.0.0.1", "localhost", "::1"} and parsed.port != 55432
    assert parsed.path.strip("/") not in {"postgres", "myaivideos", "template0", "template1", ""}
    assert os.environ["WEB_FAKE_PIPELINE"] == "1"
    ws = "rev6b_" + uuid4().hex[:8]
    engine = create_async_engine(url)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(connection, "get_session_factory", lambda: sf)
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("DEMO_WORKSPACE_ID", ws)
    cfg = get_settings()
    monkeypatch.setattr(cfg, "output_dir", tmp_path)
    for name in ("scene_graph_workspaces", "scene_render_workspaces", "scene_studio_workspaces", "experiment_workspaces"):
        monkeypatch.setattr(cfg, name, ws)
    monkeypatch.setattr(cfg, "project_budget_cny", 100.0)
    token = context.set_current(context.Principal(workspace_id=ws, user_id="offline", username="offline", is_admin=True))

    def fail_video(stage, bid, key, meta):
        if stage == "before_submit" and meta["kind"] == "video":
            raise RuntimeError("offline failure before B")

    try:
        pairs = []
        for _ in range(2):
            pid = "CUP6" + uuid4().hex[:8].upper()
            eid = (await demo.seed(pid))["experiment_id"]
            q = await eb.quote_experiment(pid, eid)
            req = eb.BatchConfirmRequest(
                request_id="pg-" + pid, maximum_cny=q["total_limit_cny"],
                **{k: q[k] for k in ("quote_id", "input_hash", "rule_version", "rate_version")},
            )
            eb.set_fault_hook(fail_video)
            b = await eb.confirm_batch(pid, eid, req, execute_inline=True)
            eb.set_fault_hook(None)
            assert b["status"] == "partial_failed"
            pairs.append((pid, eid, b["id"]))

        async with sf() as db:
            w = await db.get(Workspace, ws)
            spent = await usage._spent(db, ws)
            cap = spent + Decimal(str(b["total_limit_cny"]))
            assert Decimal(str(b["released_cny"])) * 2 > cap - spent
            w.monthly_budget_cny = cap
            await db.commit()

        # Only align real balance reads. With a correct lock the first call times out
        # waiting for the second and then commits. No simulated balance or debit.
        both_read = asyncio.Event()
        balances = []
        original = eb.budget.funds

        async def overlap(*args, **kwargs):
            result = await original(*args, **kwargs)
            if kwargs.get("exclude_batch"):
                balances.append(result["workspace_remaining_cny"])
                if len(balances) >= 2:
                    both_read.set()
                try:
                    await asyncio.wait_for(both_read.wait(), 2)
                except asyncio.TimeoutError:
                    pass
            return result

        monkeypatch.setattr(eb.budget, "funds", overlap)
        results = await asyncio.gather(*(eb.resume_batch(*p, execute_inline=True) for p in pairs), return_exceptions=True)
        async with sf() as db:
            after = await usage._spent(db, ws)
        statuses = [r["status"] if isinstance(r, dict) else type(r).__name__ for r in results]
        print("AUDIT concurrent PG resume", spent, cap, balances, statuses, after)
        assert after <= cap
        assert statuses.count("completed") == 1
    finally:
        eb.set_fault_hook(None)
        context.reset_current(token)
        await engine.dispose()


@pytest.mark.pg
@pytest.mark.asyncio
async def test_migrated_project_id_width_matches_web_project():
    from sqlalchemy import text
    from urllib.parse import urlparse
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://") or os.environ.get("REVIEW_ISOLATED") != "1":
        pytest.skip("requires isolated PostgreSQL and REVIEW_ISOLATED=1")
    parsed = urlparse(url)
    assert parsed.hostname in {"127.0.0.1", "localhost", "::1"} and parsed.port != 55432
    assert parsed.path.strip("/") not in {"postgres", "myaivideos", "template0", "template1", ""}
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            widths = dict((await c.execute(text("""
                SELECT table_name, character_maximum_length FROM information_schema.columns
                WHERE table_schema=current_schema() AND ((column_name='id' AND table_name='web_projects')
                OR (column_name='project_id' AND table_name IN ('experiment_batches','experiment_batch_actions')))
            """))).all())
        print("AUDIT migrated project widths", widths)
        assert len(widths) == 3 and all(length is None or length >= widths["web_projects"] for length in widths.values())
    finally:
        await engine.dispose()
