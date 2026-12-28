"""B02/B03. Real local image bytes and FFmpeg streams through the authenticated routes."""
import asyncio
import hashlib
import json
import subprocess
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio

from api import merchant_media
from services.accounts.context import reset_current, set_current
from services.ecom import library
from services.merchant import footage
from tests.test_merchant import (
    FIELDS, ORDERS, PW, SHOP, TERMS, W, _png, _shop, env, get_settings, shop, web_env,  # noqa: F401
)

pytestmark = pytest.mark.asyncio


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    folder = tmp_path_factory.mktemp("merchant-clip")
    for name, shape, audio in (("phone.mp4", "120x200", True), ("wide.mov", "200x120", False)):
        args = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={shape}:rate=25:duration=1"]
        if audio:
            args.extend(["-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono:d=1", "-c:a", "aac"])
        subprocess.run([*args, "-c:v", "libx264", "-movflags", "+faststart", str(folder / name)], check=True)
    return tuple((folder / name).read_bytes() for name in ("phone.mp4", "wide.mov"))


@pytest_asyncio.fixture
async def desk(shop, env, tmp_path, monkeypatch):
    env["app"].include_router(merchant_media.router)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path / "private")
    path = ORDERS + "/" + (await shop.start())["id"]
    row = await shop.send(path + "/grants", 1, grant=TERMS)
    params = {**shop.scope, "expected_revision": 2, "request_id": "import-01", "grant_id": row["grants"][0]["id"]}
    return path, path + "/brief-media", params


async def upload(shop, endpoint, params, payload, code=201):
    r = await shop.client.post(endpoint, params=params, content=payload, headers={
        **shop.headers, "Content-Type": "video/mp4",
    })
    assert r.status_code == code, r.text
    if code == 201:
        assert "no-store" in r.headers["cache-control"]
    return r.json()


async def test_manual_grant_isolated_replay_and_current_authority(desk, shop, clips, monkeypatch):
    path, endpoint, params = desk
    phone, wide = clips
    assert not (await shop.get(endpoint))["items"]
    c = await upload(shop, endpoint, params, phone)
    assert c == dict(grant_id=params["grant_id"], kind="clip", media_id=hashlib.sha256(phone).hexdigest(),
                     name="FILE-1", duration_ms=1000, width=120, height=200, rotation=0, has_audio=True,
                     request_id="import-01")
    assert c == await upload(shop, endpoint, params, phone)
    assert [c] == (await shop.get(endpoint))["items"]
    assert "request_id" not in footage.items(shop.principal.workspace_id, await shop.get(path))[0]
    await upload(shop, endpoint, params, wide, 409)
    await upload(shop, endpoint, dict(params, request_id="import-02"), wide, 409)
    url = f"{endpoint}/{c['grant_id']}/{c['media_id']}"
    r = await shop.client.get(url, headers=shop.headers)
    assert r.status_code == 200 and r.content == phone and r.headers["content-type"] == "video/mp4"
    assert "no-store" in r.headers["cache-control"]
    for interval, data in (("2-7", phone[2:8]), ("-9", phone[-9:]), ("512-", phone[512:])):
        r = await shop.client.get(url, headers={**shop.headers, "Range": "bytes=" + interval})
        assert r.status_code == 206 and r.content == data and "no-store" in r.headers["cache-control"]
    r = await shop.client.get(url, headers={**shop.headers, "Range": "bytes=2-1"})
    assert r.status_code == 416 and r.headers["content-range"] == f"bytes */{len(phone)}"
    assert (await shop.client.get(url)).status_code == 401

    other = await _shop(shop.client, "another")
    ws = shop.principal.workspace_id
    monkeypatch.setattr(get_settings(), "merchant_workspaces", f"{ws},{other.principal.workspace_id}")
    await other.get(endpoint, code=404)
    await other.get(url, code=404)
    await upload(other, endpoint, {**params, **other.scope}, phone, 404)
    another = await shop.send(ORDERS, 1, fields=FIELDS)
    await shop.get(url.replace(path, ORDERS + "/" + another["id"]), code=404)
    res = await shop.client.post(W + "/admin/users", json={
        "workspace_id": ws, "username": "helper", "password": PW,
    })
    assert res.status_code == 201
    token = (await shop.client.post(W + "/auth/login", json={"username": "helper", "password": PW})).json()["token"]
    res = await shop.client.get(endpoint, headers={"Authorization": "Bearer " + token})
    assert "request_id" not in res.json()["items"][0]

    edited = await shop.send(path, 2, patch=True, fields={**FIELDS, "goal": "到店试吃"})
    assert c == await upload(shop, endpoint, params, phone)
    assert (await shop.get(path)) == edited
    monkeypatch.setattr(get_settings(), "merchant_workspaces", "")
    await shop.get(url, code=404)
    await shop.get(endpoint, code=404)
    await upload(shop, endpoint, params, phone, 404)
    monkeypatch.setattr(get_settings(), "merchant_workspaces", ws)
    await shop.send(f"{path}/grants/{c['grant_id']}/revoke", 3, purposes=["production"], reason="停止使用")
    await shop.get(url, code=404)
    assert not (await shop.get(endpoint))["items"]
    await upload(shop, endpoint, params, phone, 422)
    new = await shop.send(path + "/grants", 4, grant=TERMS)
    assert not (await shop.get(endpoint))["items"]
    newer = dict(params, grant_id=new["grants"][-1]["id"], expected_revision=5)
    await upload(shop, endpoint, newer, wide, 409)
    c2 = await upload(shop, endpoint, dict(newer, request_id="import-02"), wide)
    assert (c2["width"], c2["height"], c2["has_audio"]) == (200, 120, False)
    await shop.get(url, code=404)
    await shop.get(url.replace(c["grant_id"], c2["grant_id"]), code=404)
    await shop.send(f"{path}/grants/{c2['grant_id']}/detach", 5, code=200)
    assert not (await shop.get(endpoint))["items"]


async def test_picture_selection_binds_exact_order_and_bytes(desk, shop, clips):
    path, endpoint, params = desk
    token = set_current(shop.principal)
    try:
        images = [("one.png", _png()), ("two.png", _png((45, 100, 210)))]
        pid = library.create_product({"title": "咖啡"}, images)["id"]
        src = next(s for s in (await shop.get(SHOP))["sources"] if s["id"] == pid)
        row = await shop.send(path + "/grants", 2, grant={
            **TERMS, "kind": "product", "source_id": pid, "source_digest": src["digest"],
        })
        gid = row["grants"][-1]["id"]
        found = (await shop.get(endpoint))["items"]
        assert [m["media_id"] for m in found] == [hashlib.sha256(x).hexdigest() for _, x in images]
        assert all(m["kind"] == "image" and m["width"] == m["height"] == 480 for m in found)
        url = f"{endpoint}/{gid}/{found[0]['media_id']}"
        response = await shop.client.get(url, headers=shop.headers)
        assert response.headers["content-type"] == "image/png" and response.content == images[0][1]
        await upload(shop, endpoint, dict(params, grant_id=gid, expected_revision=3), clips[0], 422)
        library.update_product(pid, {"price": "39.99"})
        assert found == (await shop.get(endpoint))["items"]
        for changed in (images[::-1], [("new.png", _png((2, 3, 5))), images[1]]):
            library.update_product(pid, {}, changed)
            assert not (await shop.get(endpoint))["items"]
            await shop.get(url, code=404)
    finally:
        reset_current(token)


async def test_invalid_files_no_partial_and_unchanged_order(desk, shop, clips, monkeypatch):
    path, endpoint, params = desk
    before = await shop.get(path)
    phone = clips[0]
    await upload(shop, endpoint, dict(params, expected_revision=1), phone, 409)
    await upload(shop, endpoint, dict(params, actor_id="someone"), phone, 404)
    await upload(shop, endpoint, dict(params, grant_id="wrong"), phone, 404)
    for data in (b"", _png(), b"not a video", phone[:len(phone)//2]):
        await upload(shop, endpoint, params, data, 422)
    monkeypatch.setattr(footage, "MAX_BYTES", len(phone) - 1)
    await upload(shop, endpoint, params, phone, 413)
    monkeypatch.setattr(footage, "MAX_BYTES", len(phone))
    monkeypatch.setattr(footage, "MAX_SECONDS", 0)
    await upload(shop, endpoint, params, phone, 422)
    assert not list(footage._root(shop.principal.workspace_id).iterdir())
    assert not (await shop.get(endpoint))["items"] and await shop.get(path) == before


@pytest.mark.parametrize("damage", ["receipt", "bytes"])
async def test_corrupt_or_mismatched_file_not_offered(desk, shop, clips, damage):
    path, endpoint, params = desk
    item = await upload(shop, endpoint, params, clips[0])
    binding = footage._binding(params["workspace_id"], path.split("/")[-1], params["grant_id"])
    if damage == "receipt":
        file, = binding.glob("*.json")
        row = json.loads(file.read_bytes())
        row["duration_ms"] = 333
        file.write_text(json.dumps(row))
    else:
        (binding / item["media_id"]).write_bytes(clips[1])
    assert not (await shop.get(endpoint))["items"]
    await shop.get(f"{endpoint}/{item['grant_id']}/{item['media_id']}", code=404)
    await upload(shop, endpoint, params, clips[0], 409)


async def test_revoke_during_probe_blocks_publication(desk, shop, clips, monkeypatch):
    path, endpoint, params = desk
    started, proceed = threading.Event(), threading.Event()
    real = footage.inspect_clip

    def hold_probe(file, sha):
        started.set()
        assert proceed.wait(timeout=10)
        return real(file, sha)

    monkeypatch.setattr(footage, "inspect_clip", hold_probe)
    pending = asyncio.create_task(upload(shop, endpoint, params, clips[0], 422))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        await shop.send(f"{path}/grants/{params['grant_id']}/revoke", 2, purposes=["production"], reason="停止使用")
    finally:
        proceed.set()
    await pending
    assert not list(footage._root(shop.principal.workspace_id).iterdir())
    assert not (await shop.get(endpoint))["items"]


async def test_phone_rotation_and_same_request_reuses_original_without_reprobe(desk, shop, clips, tmp_path, monkeypatch):
    _, endpoint, params = desk
    source, rotated = tmp_path / "phone.mp4", tmp_path / "turned.mp4"
    source.write_bytes(clips[0])
    help_text = subprocess.check_output(["ffmpeg", "-hide_banner", "-h", "full"], stderr=subprocess.STDOUT)
    display = ["-display_rotation:v:0", "90"] if b"-display_rotation" in help_text else []
    legacy = [] if display else ["-metadata:s:v:0", "rotate=90"]
    subprocess.run(["ffmpeg", "-v", "error", *display, "-i", source, *legacy, "-c", "copy", rotated], check=True)
    data = rotated.read_bytes()
    clip = await upload(shop, endpoint, params, data)
    assert clip["rotation"] in (90, 270) and (clip["width"], clip["height"]) == (200, 120)
    assert clip["media_id"] == hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(footage, "_probe", lambda *_: pytest.fail("replay decoded a second time"))
    assert await upload(shop, endpoint, params, data) == clip
    await upload(shop, endpoint, params, b"changed payload", 409)


@pytest.mark.parametrize("alias", ["symlink", "hardlink", "receipt"])
async def test_media_cannot_follow_alias_even_for_identical_bytes(desk, shop, clips, tmp_path, alias):
    path, endpoint, params = desk
    item = await upload(shop, endpoint, params, clips[0])
    binding = footage._binding(params["workspace_id"], path.split("/")[-1], params["grant_id"])
    file = next(binding.glob("*.json")) if alias == "receipt" else binding / item["media_id"]
    original = file.read_bytes()
    external = tmp_path / "separate"
    external.write_bytes(original)
    file.unlink()
    if alias == "symlink":
        file.symlink_to(external)
    else:
        file.hardlink_to(external)
    assert not (await shop.get(endpoint))["items"]
    await shop.get(f"{endpoint}/{item['grant_id']}/{item['media_id']}", code=404)
    await upload(shop, endpoint, params, clips[0], 409)
    assert external.read_bytes() == original


async def test_staging_replacement_after_decode_rejected(desk, shop, clips, monkeypatch):
    _, endpoint, params = desk
    real = footage._probe

    def replace(path):
        result = real(path)
        path.write_bytes(clips[1])
        return result

    monkeypatch.setattr(footage, "_probe", replace)
    await upload(shop, endpoint, params, clips[0], 422)
    assert not list(footage._root(shop.principal.workspace_id).iterdir())
    assert not (await shop.get(endpoint))["items"]


async def test_permission_expires_when_hashing_across_store_midnight(desk, shop, clips, monkeypatch):
    path, endpoint, params = desk
    item = await upload(shop, endpoint, params, clips[0])
    zone = ZoneInfo((await shop.get(path))["grants"][0]["timezone"])
    url = f"{endpoint}/{item['grant_id']}/{item['media_id']}"

    class AfterRead:
        @staticmethod
        def now(tz):
            return datetime(2099, 1, 2, tzinfo=zone).astimezone(tz)

    # Order projection saw a live grant, then the hash completed just after expiry.
    monkeypatch.setattr(footage, "datetime", AfterRead)
    assert not (await shop.get(endpoint))["items"]
    await shop.get(url, code=404)
    await upload(shop, endpoint, params, clips[0], 422)
