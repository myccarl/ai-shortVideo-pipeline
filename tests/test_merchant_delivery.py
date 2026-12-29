"""Phase 7 — final sign-off, separate release and order follow-up."""

import hashlib
import io
import json
import zipfile
from uuid import uuid4

import pytest
import pytest_asyncio
from PIL import Image

from api import client_review
from tests import test_merchant_canvas as fixtures
from tests.test_client_review import BATCH, HEADERS, KEY, _start
from tests.test_merchant_canvas import (
    TERMS,
    _manual,
    _proof,
    _upload,
    film,
    get_settings,
    web_env,  # noqa: F401
)

desk, env = fixtures.desk, fixtures.env
pytestmark = pytest.mark.asyncio
CONTENT = dict(title="拿铁", caption="到店 · 仅限本机验收", topics=["咖啡"], disclosure="AI", checklist="请核对", frame_ms=0)
PERSON = "SHOP-01"
CODE = "f" * 32
PICKUP = "c" * 32


@pytest_asyncio.fixture
async def order(desk, env, monkeypatch, tmp_path):
    env["app"].include_router(client_review.router)
    monkeypatch.setitem(TERMS, "reviewers", [PERSON, "店主"])
    path, target = await _manual(desk)
    data = film(tmp_path / "original.mp4")
    await _upload(desk, path, target, data, _proof(await _upload(desk, path, target, data)))
    monkeypatch.setattr(get_settings(), "client_review_workspaces", desk.scope["workspace_id"])
    return path, data, target["grant_id"]


async def issue(desk, order):
    path, _, _ = order
    draft = dict(version=1, content=CONTENT)
    preview = await desk.client.post(path + "/reviews/preview", headers=desk.headers, json=draft)
    assert preview.status_code == 200, preview.text
    digest = preview.json()["digest"]
    auth = {**desk.headers, **KEY, "X-Final-Code": CODE}
    body = dict(
        **desk.scope,
        version=1,
        expected_revision=2,
        request_id=uuid4().hex,
        reviewer=PERSON,
        final={**draft, "digest": digest},
    )
    for change in [
        dict(reviewer="店主"),
        dict(final={**body["final"], "content": dict(CONTENT, title="另版")}),
    ]:
        assert (
            await desk.client.post(path + "/reviews", headers=auth, json={**body, **change})
        ).status_code in (404, 409)
    result = await desk.client.post(path + "/reviews", headers=auth, json=body)
    assert result.status_code == 201, result.text
    rid = result.json()["id"]
    public = "/api/v1/review/" + rid
    page = await desk.client.post(public + "/open", headers={**HEADERS, **KEY})
    assert page.status_code == 200, page.text
    assert page.json()["package"]["digest"] == digest
    assert "actor_id" not in page.text and "approval_key" not in page.text and CODE not in page.text
    return public, path + "/reviews/" + rid + "/delivery", digest


@pytest.mark.parametrize("offline", [False, True])
async def test_delivery(desk, order, offline):
    path, data, gid = order
    public, staff, digest = await issue(desk, order)
    client = desk.client

    async def submit(op, **kw):
        return await client.post(public + "/" + op, headers=HEADERS, json=dict(digest=digest, **kw))

    async def act(op):
        return await client.post(
            staff,
            headers={**desk.headers, "X-Final-Code": PICKUP},
            json=dict(
                **desk.scope,
                digest=digest,
                action=op,
                evidence="DOC-7",
                expected_revision=2,
                request_id=uuid4().hex,
            ),
        )

    async def download(name="package.zip", code=PICKUP):
        return await submit("download", file=name, code=code)

    assert (await download()).status_code == 404
    assert (await act("allow")).status_code == 409
    assert (await submit("approve", code=PICKUP, request_id="approve-1")).status_code == 404
    if offline:
        assert (await act("offline")).status_code == 200
        assert (await client.get(public)).json()["package"]["offline"]
    else:
        for _ in range(2):
            result = await submit("approve", code=CODE, request_id="approve-1")
            assert result.status_code == 200 and result.json()["package"]["approved_at"]
    assert (await client.post(public + "/feedback", headers=HEADERS, json=BATCH)).status_code == 409
    assert (await submit("approve", code=CODE, request_id="approve-2")).status_code == 409
    assert (await desk.get(path + "/versions"))["approved_package_id"] == digest
    assert (await download()).status_code == 404
    assert (await act("allow")).status_code == 200
    assert (await download(code=CODE)).status_code == 404
    assert (await download("../private")).status_code == 422
    assert (await download("film.mp4")).content == data
    with zipfile.ZipFile(io.BytesIO((await download()).content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert set(archive.namelist()) == {
            "portrait.jpg",
            "landscape.jpg",
            "film.mp4",
            "post.txt",
            "manifest.json",
        }
        for name, sha in manifest["files"].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == sha
        assert archive.read("film.mp4") == data
        assert Image.open(io.BytesIO(archive.read("portrait.jpg"))).size == (900, 1200)
        assert Image.open(io.BytesIO(archive.read("landscape.jpg"))).size == (1200, 900)
        assert "workspace" not in str(manifest) and "DOC-7" not in str(manifest)
    assert (await act("delivered")).status_code == 200
    assert (await act("stop")).status_code == 200
    assert (await download()).status_code == 404
    assert (await act("allow")).status_code == 200
    if offline:
        await desk.send(path + "/grants/" + gid + "/revoke", 2, purposes=["review"], reason="撤回")
    else:
        assert (await act("withdraw")).status_code == 200
        assert (await desk.get(path + "/versions"))["approved_package_id"] is None
    assert (await client.get(public + "/media/final")).status_code == 404
    assert (await download()).status_code == 404


async def test_block_unresolved(desk, order):
    path = order[0]
    old, staff = await _start(desk, path)
    assert (await desk.client.post(old + "/feedback", headers=HEADERS, json=BATCH)).status_code == 200
    preview = await desk.client.post(
        path + "/reviews/preview", headers=desk.headers, json=dict(version=1, content=CONTENT)
    )
    assert preview.status_code == 409
    assert (await desk.get(path + "/versions"))["unresolved"] == 3

    async def handle(i, **fields):
        return await desk.client.post(f"{staff}/comments/{i}/status", headers=desk.headers, json=fields)

    assert (await handle(1, status="done", merged_into=0)).status_code == 409
    assert (await handle(0, status="done", result="Updated", new_ms=200)).status_code == 200
    grouped = (await handle(1, status="done", merged_into=0)).json()
    assert grouped["merged_into"] == 0 and grouped["new_ms"] == 200 and grouped["result"] == "Updated"
    assert (await handle(2, status="clarify")).status_code == 200
    assert (await desk.get(path + "/versions"))["unresolved"] == 1


async def test_accounts_publication_repeat(desk, order):
    public, staff, digest = await issue(desk, order)
    path = order[0]
    assert (await desk.get(path))["status"] == "feedback"
    body = dict(digest=digest, code=CODE, request_id="approve-1")
    assert (await desk.client.post(public + "/approve", headers=HEADERS, json=body)).status_code == 200
    assert (await desk.get(path))["status"] == "delivery"
    ledger = path + "/business"
    amounts = dict(
        received="99",
        spent="8.20",
        refunded="1",
        supplier_refund="0.20",
        rate="60",
        contact=10,
        production=15,
        rework=5,
        waiting=80,
        checked=False,
        evidence="DOC-1",
    )
    first = await desk.send(ledger, 2, key="record-01", sequence=0, value=amounts, code=200)
    assert first["summary"]["contribution"] is None
    assert first == await desk.send(ledger, 2, key="record-01", sequence=0, value=amounts, code=200)
    await desk.send(ledger, 2, key="record-01", sequence=0, value=dict(amounts, checked=True), code=409)
    checked = await desk.send(ledger, 2, sequence=1, value=dict(amounts, checked=True), code=200)
    assert checked["summary"]["contribution"] == "60.00"
    assert checked["summary"]["minutes"] == 30
    post = dict(
        platform="shop",
        account="A",
        work="id",
        published="2025-04-01T12:00:00+08:00",
        check="busy",
        evidence="P-1",
    )
    await desk.send(ledger, 2, sequence=2, value=post, package_id="wrong", code=409)
    await desk.send(ledger, 2, sequence=2, value=post, package_id=digest, code=200)
    assert "DOC-1" not in (await desk.client.get(public)).text
    repeat = dict(product="新店品", package_id=digest, reuse="色调")
    new = await desk.send(path + "/repeat", 2, key="repeat-01", **repeat)
    assert (await desk.send(path + "/repeat", 2, key="repeat-01", **repeat))["id"] == new["id"]
    assert not new["grants"] and not new["fields"]["budget_cny"] and not new["fields"]["approver_code"]
    other = path.rsplit("/", 1)[0] + "/" + new["id"]
    log = await desk.get(other + "/business")
    assert log["from_order"] == path.split("/")[-1] and log["sources"] and not log["entries"]
    pair = await desk.send(other + "/business", 1, code=200, sequence=0, value=dict(amounts, checked=True))
    assert pair["pair"] == "120.00"
    unknown = dict(amounts, spent="", supplier_refund="", checked=True)
    result = await desk.send(other + "/business", 1, code=200, sequence=1, value=unknown)
    assert result["summary"]["spent"] is None and result["pair"] is None
    free = dict(amounts, received="0", refunded="", checked=True)
    result = await desk.send(other + "/business", 1, code=200, sequence=2, value=free)
    assert result["summary"]["contribution"] == "-38.00" and result["pair"] == "22.00"
    assert not (await desk.get(other + "/versions"))["reviews"]
    assert (await desk.get(path + "/versions"))["brief_status"] == "confirmed"
    assert (
        await desk.client.post(
            staff,
            headers=desk.headers,
            json=dict(
                **desk.scope,
                digest=digest,
                action="withdraw",
                expected_revision=2,
                evidence="RET-01",
                request_id="withdraw-1",
            ),
        )
    ).status_code == 200
    await desk.send(path + "/repeat", 2, **repeat, code=409)


async def test_retire_expired_only(desk, order, tmp_path):
    from db import connection
    from db.models import AssetGrant
    from scripts.retire_delivery import retire
    from services.merchant import canvas_files

    path, original, gid = order
    public, _, _ = await issue(desk, order)
    oid = path.split("/")[-1]
    args = (desk.scope["workspace_id"], oid, desk.scope["actor_id"])
    assert not (await retire(*args, apply=True))["versions"]
    same_bytes = canvas_files._folder(args[0], "second", "same", create=True)
    same_bytes.mkdir()
    copy = same_bytes / "unrelated"
    copy.write_bytes(original)
    async with connection.get_session_factory()() as db:
        grant = await db.get(AssetGrant, gid)
        grant.terms = dict(grant.terms, expires_on="2020-01-01")
        await db.commit()
    assert (await desk.client.get(public)).status_code == 404
    assert (await retire(*args))["versions"] == [1]
    assert (await retire(*args, apply=True))["removed"] > 0
    assert (await retire(*args, apply=True))["removed"] == 0
    assert copy.read_bytes() == original and (tmp_path / "original.mp4").read_bytes() == original
    assert "1" in (await desk.get(path + "/business"))["retired"]


async def test_price_change_and_previous_link(desk, order):
    public, staff, digest = await issue(desk, order)
    path = order[0]
    unchanged = await desk.get(path)
    assert (
        await desk.client.post(
            path + "/reviews/preview",
            headers=desk.headers,
            json=dict(version=1, content=dict(CONTENT, title="今日 19.90 元")),
        )
    ).status_code == 422
    await desk.send(path, 2, patch=True, fields=dict(unchanged["fields"], price_cny="19.90"))
    assert (await desk.client.get(public)).status_code == 404
    ack = await desk.client.post(
        public + "/approve", headers=HEADERS, json=dict(code=CODE, digest=digest, request_id="approve-1")
    )
    assert ack.status_code == 404
