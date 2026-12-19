"""Check stored project graphs. Only --apply writes. Run from a trusted admin shell."""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import db.connection as connection
from db.models import WebProject
from services.accounts.context import Principal, reset_current, set_current
from services.generation import graph_store


async def run(*, project_id: str | None = None, apply: bool = False) -> int:
    stmt = select(WebProject.id, WebProject.workspace_id).order_by(WebProject.id)
    if project_id:
        stmt = stmt.where(WebProject.id == project_id)
    async with connection.get_session_factory()() as db:
        projects = (await db.execute(stmt)).all()
    if project_id and not projects:
        print("项目不存在")
        return 1
    failed = different = 0
    for pid, workspace in projects:
        token = set_current(Principal(workspace_id=workspace))
        try:
            if apply:
                await graph_store.sync(pid)
            diffs = await graph_store.check(pid)
            different += bool(diffs)
            print(pid, " | ".join(diffs) if diffs else "OK")
        except Exception as exc:
            failed += 1
            print(pid, "ERROR", type(exc).__name__)
        finally:
            reset_current(token)
    print(f"{'apply' if apply else 'dry-run'} projects={len(projects)} differences={different} errors={failed}")
    return int(bool(failed or (apply and different)))


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", help="only process this web project ID")
    parser.add_argument("--apply", action="store_true", help="write the graph before checking it")
    args = parser.parse_args()
    try:
        return await run(project_id=args.project, apply=args.apply)
    finally:
        await connection.close_db()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
