"""List or retire expired private commercial copies for one order, never the original library."""

import argparse
import asyncio
import json

from sqlalchemy import select

from db import connection
from db.models import Workspace
from services.accounts.context import Principal
from services.merchant import business, canvas, canvas_files, intake, reviews


async def retire(workspace, order_id, actor, *, apply=False):
    async with connection.get_session_factory()() as db:
        ctx = intake.Intake(db, Principal(workspace, user_id=actor))
        # Same lock order as issuing links and revoking rights. No media I/O on a dry run.
        await db.execute(select(Workspace).filter_by(id=workspace).with_for_update())
        await ctx.load(load_catalog=False)
        order = await ctx.order(order_id)
        grants = await ctx.grants(order_id)
        expired = {
            g.id
            for g in grants
            if g.terms.get("expires_on")
            and reviews._until(g.terms["expires_on"], g.terms["timezone"]) <= ctx.now
        }
        rows = (await db.execute(canvas._bindings(ctx, order_id=order_id))).all()
        pending = {row[1].version: row[0] for row in rows if canvas._frozen_dependencies(row)[0] & expired}
        summary = {"versions": sorted(pending), "apply": apply, "removed": 0}
        if not apply or not pending:
            return summary
        query = reviews._rounds(workspace, order_id).with_for_update()
        for r in (await db.execute(query)).scalars():
            if not r.revoked_at and (
                r.version in pending or r.snapshot.get("previous", {}).get("version") in pending
            ):
                r.revoked_at, r.revoked_by = ctx.now, actor
        # Expiry is immutable. Every reader already denies these versions. A retry after an
        # interrupted unlink skips missing files and finishes the same scoped manifest.
        operations = order.fields.get(business.PRIVATE, {})
        retired = dict(operations.get("retired", {}))
        for version, src in pending.items():
            folder = canvas_files._folder(workspace, order_id, src.fingerprint)
            for name, item in src.snapshot["assets"].items():
                path = folder / canvas_files._filename(name, item["sha256"])
                try:
                    path.unlink()
                    summary["removed"] += 1
                except FileNotFoundError:
                    pass
            retired.setdefault(str(version), dict(actor=actor, at=ctx.now.isoformat(), source=src.id))
        order.fields = {**order.fields, business.PRIVATE: {**operations, "retired": retired}}
        await db.commit()
        return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace")
    parser.add_argument("order")
    parser.add_argument("actor")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(retire(args.workspace, args.order, args.actor, apply=args.apply))))
