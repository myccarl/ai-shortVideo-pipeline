"""Concurrent phones must submit at most one batch to the same review round."""
import asyncio
import hashlib
from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException

from config.settings import get_settings
from services.accounts.context import Principal
from services.merchant import canvas, delivery, reviews
from tests.test_merchant import TERMS
from tests.test_merchant_brief_pg import _arrange, _write
from tests.test_merchant_canvas import film
from tests.test_merchant_canvas_pg import _init
from tests.test_merchant_pg import migrated, shop  # noqa: F401

pytestmark = [pytest.mark.pg, pytest.mark.asyncio]


def _migrate(conn, direction):
    module = import_module("db.migrations.versions.039_client_reviews")
    with Operations.context(MigrationContext.configure(conn)):
        getattr(module, direction)()


async def test_concurrent_review_submissions(shop, monkeypatch, tmp_path):
    _, engine, client, scope = shop
    monkeypatch.setitem(TERMS, "reviewers", ["owner","SHOP-01"])
    url, preview = await _arrange(client, engine, scope)
    assert (await client.post(url, json=_write(preview))).status_code == 201
    ws, oid = scope["workspace_id"], preview["order_id"]
    for name in ("client_review_workspaces", "ecom_canvas_workspaces"):
        monkeypatch.setattr(get_settings(), name, ws)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path / "private")
    async with engine.begin() as conn:
        await conn.run_sync(_init)
        for action in ("upgrade", "downgrade", "upgrade"):
            await conn.run_sync(_migrate, action)
    actor = Principal(ws, user_id=scope["actor_id"])
    path = tmp_path / "movie.mp4"
    sha = hashlib.sha256(film(path, seconds=15)).hexdigest()
    target = canvas.FileInput(**scope, expected_revision=2, brief_version=1, parent_version=0,
                              grant_id=preview["draft"]["existing_grant_id"])
    check = await canvas.transfer(actor, oid, target, upload=path, upload_digest=sha)
    proof = canvas.Confirm(request_id="upload-001", preview_hash=check["preview_hash"])
    await canvas.transfer(actor, oid, target, proof, path, sha)
    body = reviews.Invite(**scope, expected_revision=2, request_id="invite-001", version=1, reviewer="owner")
    invited = await reviews.invite(actor, oid, body, "a"*64)
    rid = invited["id"]
    sessions = [await reviews.access(rid, key="a"*64) for _ in range(2)]
    batches = [reviews.Batch(request_id=f"feedback-{n}", comments=[
        dict(text=str(n), category="字幕", start_ms=100), dict(text="music", category="声音"),
    ]) for n in range(2)]
    results = await asyncio.gather(*(reviews.access(rid, session=s, batch=b)
                                     for (_, s), b in zip(sessions, batches)), return_exceptions=True)
    assert sorted(r.status_code if isinstance(r, HTTPException) else r["count"] for r in results) == [2, 409]
    saved, = await reviews.manage(actor, oid, None)
    i = int(saved["feedback"]["comments"][0]["text"])
    await asyncio.gather(*(reviews.resolve(actor, oid, rid, j, reviews.Resolution(status="done")) for j in (0, 1)))
    updated, = await reviews.manage(actor, oid, None)
    assert set(updated["feedback"]["handling"]) == {"0", "1"}
    assert await reviews.access(rid, session=sessions[i][1], batch=batches[i]) == results[i]
    revised = tmp_path / "updated.mp4"
    sha2 = hashlib.sha256(film(revised, color="blue", seconds=15)).hexdigest()
    v2 = target.model_copy(update={"parent_version": 1})
    check2 = await canvas.transfer(actor, oid, v2, upload=revised, upload_digest=sha2)
    proof2 = canvas.Confirm(request_id="upload-002", preview_hash=check2["preview_hash"])
    await canvas.transfer(actor, oid, v2, proof2, revised, sha2)
    again = body.model_copy(update=dict(version=2, previous_id=rid, request_id="invite-002"))
    new = (await reviews.invite(actor, oid, again, "b"*64))["id"]
    _, phone = await reviews.access(new, key="b"*64)
    _, tablet = await reviews.access(new, key="b"*64)
    confirm = reviews.Confirmation(request_id="confirm-01", version=2, previous_version=1)
    race = await asyncio.gather(reviews.access(new, session=phone, confirmation=confirm),
                                reviews.access(new, session=tablet, batch=batches[0]), return_exceptions=True)
    assert sorted(r.status_code if isinstance(r, HTTPException) else 200 for r in race) == [200, 409]
    latest, original = await reviews.manage(actor, oid, None)
    assert bool(latest["confirmed_at"]) != bool(latest["feedback"])
    assert original["revoked"] and original["feedback"] == updated["feedback"]
    if latest["feedback"]:
        for j in (0, 1):
            await reviews.resolve(actor,oid,new,j,reviews.Resolution(status="done"))
    preview = delivery.Preview(version=2,content=dict(title="桂花拿铁",caption="",topics=[],
                               checklist="核对",disclosure="测试",frame_ms=0))
    package = await reviews.preview(actor,oid,preview)
    final = delivery.Final(**preview.model_dump(),digest=package["digest"],replace_id=new)
    request = reviews.Invite(**scope,expected_revision=2,request_id="final-001",version=2,reviewer="SHOP-01",final=final)
    rid = (await reviews.invite(actor,oid,request,"c"*64,"d"*32))["id"]
    sessions = [await reviews.access(rid,key="c"*64) for _ in range(2)]
    approval = delivery.Approval(request_id="decision-01",code="d"*32,digest=final.digest)
    decisions = await asyncio.gather(*(reviews.access(rid,session=s,approval=approval) for _,s in sessions))
    assert decisions[0] == decisions[1]
    replacement = request.model_copy(update={"request_id":"final-002","final":final.model_copy(update={"replace_id":rid})})
    new_id = (await reviews.invite(actor,oid,replacement,"e"*64,"f"*32))["id"]
    assert (await canvas.versions(actor,oid))["approved_package_id"] is None
    with pytest.raises(HTTPException) as exc:
        await reviews.access(rid,session=sessions[0][1],approval=approval)
    assert exc.value.status_code==404
    _, session = await reviews.access(new_id,key="e"*64)
    last = replacement.model_copy(update={"request_id":"final-003","final":final.model_copy(update={"replace_id":new_id})})
    result, replaced = await asyncio.gather(
        reviews.access(new_id,session=session,approval=approval.model_copy(update={"code":"f"*32})),
        reviews.invite(actor,oid,last,"g"*64,"h"*32),return_exceptions=True)
    assert isinstance(result,dict) or isinstance(result,HTTPException) and result.status_code==404
    assert not replaced["package"]["approved_at"]
    assert (await canvas.versions(actor,oid))["active_review_id"]==replaced["id"]
    async with engine.begin() as conn:
        with pytest.raises(RuntimeError, match="review records"):
            await conn.run_sync(_migrate, "downgrade")
