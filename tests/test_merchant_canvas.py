"""C01–C07. Exercise the commercial endpoints with real local media and sessions."""
import hashlib
import json
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from api import commercial_canvas, merchant_api
from config.settings import get_settings
from db.models import (
    CommercialEvent, CommercialSource, ConversationState, DeliveryVersion, GraphNode, SceneOrder,
    UsageCharge, WebAsset, WebProject,
)
from services.merchant import canvas_files, canvas_projection
from tests.test_merchant import FIELDS, ORDERS, PROFILE, SHOP, TERMS, W, _shop, env, web_env  # noqa: F401
from tests.test_merchant_briefs import _post, _preview, _story, _write

pytestmark = pytest.mark.asyncio
ROOT = W + "/commercial/projects/"
JOB = "web-" + "A" * 76  # exercise the full job ID, independent from the 16-byte project id


@pytest_asyncio.fixture
async def desk(env, monkeypatch, tmp_path):
    env["app"].include_router(merchant_api.router)
    env["app"].include_router(commercial_canvas.router)
    store = await _shop(env["client"], "maker")
    cfg = get_settings()
    monkeypatch.setattr(cfg, "merchant_workspaces", store.principal.workspace_id)
    monkeypatch.setattr(cfg, "ecom_canvas_workspaces", store.principal.workspace_id)
    monkeypatch.setattr(cfg, "data_dir", tmp_path / "private")
    yield store
    async with env["session_factory"]() as db:
        for model in (UsageCharge, SceneOrder):
            assert (await db.execute(select(func.count()).select_from(model))).scalar_one() == 0


def film(path, color="red", seconds=1):
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                    f"color=c={color}:s=90x160:r=24:d={seconds}", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    return path.read_bytes()


async def _manual(desk):
    await desk.send(SHOP, 0, profile=PROFILE, patch=True)
    order = await desk.send(ORDERS, 1, fields={**FIELDS, "price_cny": ""})
    path = ORDERS + "/" + order["id"]
    row = await desk.send(path + "/grants", 1, grant=TERMS)
    gid = row["grants"][0]["id"]
    url = path + "/briefs"
    approved = await _preview(desk, url, await desk.get(url), dict(
        path="existing", shots=[], existing_ref=JOB, existing_duration_ms=1000, existing_verified=True,
        existing_grant_id=gid,
    ))
    assert approved["can_confirm"], approved["missing"]
    await _post(desk, url, _write(approved))
    return path, {**desk.scope, "expected_revision": 2, "brief_version": 1, "parent_version": 0, "grant_id": gid}


async def _upload(shop, path, target, video, proof=None, code=None):
    r = await shop.client.post(path + "/media/" + ("confirm" if proof else "preview"),
                               headers={**shop.headers, "Content-Type": "video/mp4"},
                               params={**target, **(proof or {})}, content=video)
    assert r.status_code == (code or (201 if proof else 200)), r.text
    if r.status_code < 300:
        assert "no-store" in r.headers["cache-control"]
    return r.json()


def _proof(checked):
    return dict(request_id=uuid4().hex, preview_hash=checked["preview_hash"])


async def _counts(env):
    async with env["session_factory"]() as db:
        return [(await db.execute(select(func.count()).select_from(model))).scalar_one() for model in
                (CommercialSource, DeliveryVersion, CommercialEvent, WebProject, WebAsset, ConversationState)]


async def _bytes(desk, url, data):
    for window, code, expected in [(None, 200, data), ("bytes=2-8", 206, data[2:9]), ("bytes=7-", 206, data[7:]),
                                   ("bytes=-3", 206, data[-3:]), ("bytes=1000000000-", 416, None)]:
        headers = {**desk.headers, **({"Range": window} if window else {})}
        r = await desk.client.get(url, headers=headers)
        assert r.status_code == code and "no-store" in r.headers["cache-control"]
        if expected is not None:
            assert r.content == expected and r.headers["content-type"] == "video/mp4"
        if window:
            assert r.headers["content-range"].endswith("/" + str(len(data)))


async def test_c02_c04_manual_versions_are_private_and_revocable(desk, env, tmp_path, monkeypatch):
    path, target = await _manual(desk)
    a, b = film(tmp_path / "a.mp4"), film(tmp_path / "b.mp4", "blue", 2)
    await _upload(desk, path, target, b, code=422)
    await _upload(desk, path, target, b"broken", code=422)
    await _upload(desk, path, dict(target, grant_id="UNKNOWN"), a, code=404)
    p = await _upload(desk, path, target, a)
    assert p["mode"] == "whole" and not p["shots"] and p["charge_ref"] is None
    assert await _counts(env) == [0] * 6 and not (get_settings().data_dir / "merchant-canvas").exists()
    key = _proof(p)
    first = await _upload(desk, path, target, a, key)
    assert first["version"] == 1 and first["parent_version"] is None
    assert first["media_sha256"] == hashlib.sha256(a).hexdigest()
    assert first == await _upload(desk, path, target, a, key)
    await _upload(desk, path, target, b, key, 409)
    await _upload(desk, path, target, b, code=422)
    v2 = dict(target, parent_version=1)
    second = await _upload(desk, path, v2, b, _proof(await _upload(desk, path, v2, b)))
    assert second["version"] == 2 and second["parent_version"] == 1
    assert second["media_sha256"] == hashlib.sha256(b).hexdigest()
    await _upload(desk, path, v2, film(tmp_path / "c.mp4", "white"), code=409)
    assert await _counts(env) == [2] * 6
    assert [x["version"] for x in (await desk.get(path + "/versions"))["versions"]] == [2, 1]
    project = ROOT + first["project_id"]
    media = project + "/media/" + first["assets"]["final"]["id"]
    await _bytes(desk, media, a)
    await desk.get(project + "/media/" + second["assets"]["final"]["id"], 404)
    other = await _shop(desk.client, "second")
    for k in ("merchant_workspaces", "ecom_canvas_workspaces"):
        monkeypatch.setattr(get_settings(), k, ",".join([desk.principal.workspace_id, other.principal.workspace_id]))
    await other.get(media, 404)
    await other.get(path + "/versions", 404)
    await other.get(project, 404)
    await desk.send(path + "/grants/" + target["grant_id"] + "/revoke", 2, purposes=["production"], reason="撤销")
    await desk.get(media, 404)
    await desk.get(project, 404)
    assert all(not v["available"] and not v["assets"] for v in (await desk.get(path + "/versions"))["versions"])


@pytest.mark.parametrize("point", ["copy", "before", "after", "tamper"])
async def test_c05_atomic_recovery(desk, tmp_path, env, monkeypatch, point):
    path, target = await _manual(desk)
    data = film(tmp_path / "a.mp4")
    p = await _upload(desk, path, target, data)
    key = _proof(p)
    receipt = path + "/canvas/requests/" + key["request_id"]
    folder = canvas_files._folder(target["workspace_id"], path.split("/")[-1], p["fingerprint"])
    folder.parent.mkdir(parents=True, exist_ok=True)
    other = folder.parent / "operator-note"
    other.write_bytes(b"keep")
    with monkeypatch.context() as m:
        cls = type(env["session_factory"]())
        commit = cls.commit

        async def interrupted(db):
            if point == "after":
                await commit(db)
            raise OSError("lost connection")

        def no_space(src, dest, digest):
            dest.write_bytes(b"part")
            raise OSError("ENOSPC")

        project = canvas_projection.project_graph

        async def replace(db, owner, payload):
            await project(db, owner, payload)
            next(folder.iterdir()).write_bytes(b"other")

        if point == "copy":
            m.setattr(canvas_files, "_copy_verified", no_space)
        elif point == "tamper":
            m.setattr(canvas_projection, "project_graph", replace)
        else:
            m.setattr(cls, "commit", interrupted)
        await _upload(desk, path, target, data, key, 409 if point == "tamper" else 503)
    assert other.read_bytes() == b"keep"
    assert not list(folder.parent.glob(".stage-*"))
    assert await _counts(env) == [int(point == "after")] * 6
    assert (await desk.get(receipt))["found"] is (point == "after")
    if point == "tamper":
        await _upload(desk, path, target, data, key, 409)
        assert next(folder.iterdir()).read_bytes() == b"other"
        return
    result = await _upload(desk, path, target, data, key)
    assert (await desk.get(receipt))["project_id"] == result["project_id"]
    assert await _counts(env) == [1] * 6
    next(folder.iterdir()).write_bytes(b"corrupt")
    await desk.get(receipt, 409)
    await _upload(desk, path, target, data, key, 409)
    assert (await _counts(env)) == [1] * 6
    await desk.get(ROOT + result["project_id"] + "/media/" + result["assets"]["final"]["id"], 409)


async def test_c01_c03_c06_card_and_source_binding_survive_reopens(desk, env, monkeypatch):
    from tests.test_canvas_source import make_job
    from services.merchant import canvas_source

    url, story, _ = await _story(desk)
    story["draft"].update(mode="local_store", cta="欢迎到店")
    await _post(desk, url, _write(await _preview(desk, url, story)))
    path = url.removesuffix("/briefs")
    target = {**desk.scope, "expected_revision": 2, "brief_version": 1, "job_id": JOB, "variant": "card"}
    root = make_job(Path(get_settings().output_dir), JOB, target["workspace_id"])
    plan = canvas_source.inspect_job(target["workspace_id"], JOB, "card")
    data = plan.files["final"].read_bytes()
    preview, confirm = path + "/canvas/preview", path + "/canvas/confirm"
    # Workspace membership and a valid grant on a product do not authorize an unrelated job.
    refusal = await _post(desk, preview, target, 422)
    assert "制作许可" in refusal["detail"]
    await desk.send(path + "/grants", 2, grant={**TERMS, "source_id": JOB + "A"}, code=422)
    await desk.send(path + "/grants", 2, grant={**TERMS, "source_id": "A" * 65}, code=422)
    await desk.send(path + "/grants", 2, grant={**TERMS, "source_id": JOB})
    target["expected_revision"] = 3
    await _post(desk, preview, target, 409)
    await _post(desk, url, _write(await _preview(desk, url, await desk.get(url))))
    target["brief_version"] = 2
    await _post(desk, preview, dict(target, job_id="web-other"), 422)
    state = root / "web_job.json"
    preserved = state.read_bytes()
    alt = json.loads(preserved)
    alt["spec"]["product_id"] = "unrelated"
    state.write_text(json.dumps(alt))
    assert "商品编号" in (await _post(desk, preview, target, 422))["detail"]
    state.write_bytes(preserved)
    assert "时长" in (await _post(desk, preview, dict(target, variant="branded"), 422))["detail"]
    sibling = dict(target, variant="original")
    stale = _proof(await _post(desk, preview, sibling, 200))
    check = await _post(desk, preview, target, 200)
    assert check == await _post(desk, preview, target, 200)
    assert check["has_card"] and check["mode"] == "shots" and check["duration_ms"] == 15000
    assert await _counts(env) == [0] * 6
    assert not (get_settings().data_dir / "merchant-canvas").exists()
    proof = {**target, **_proof(check)}
    state = root / "web_job.json"
    original = state.read_bytes()
    state.write_bytes(original + b" ")
    await _post(desk, confirm, proof, 409)
    state.write_bytes(original)
    stage = canvas_projection.project_graph

    async def changed(db, owner, payload):
        await stage(db, owner, payload)
        state.write_bytes(original + b"  ")

    with monkeypatch.context() as m:
        m.setattr(canvas_projection, "project_graph", changed)
        await _post(desk, confirm, proof, 409)
    assert await _counts(env) == [0] * 6
    state.write_bytes(original)
    version = await _post(desk, confirm, proof)
    pid = version["project_id"]
    assert version["job_id"] == JOB and len(pid) == 16
    # Another source became V1 after the preview of the original film.
    await _post(desk, confirm, {**sibling, **stale}, 409)
    refreshed = await _post(desk, preview, sibling, 200)
    assert refreshed["parent_version"] == 1 and refreshed["preview_hash"] != stale["preview_hash"]
    assert (await _post(desk, preview, target, 200))["existing_project_id"] == pid
    assert (await _post(desk, confirm, dict(proof, request_id=uuid4().hex)))["project_id"] == pid
    await _post(desk, confirm, dict(proof, variant="original"), 409)
    assert (await _counts(env)) == [1, 1, 2, 1, len(plan.files), 1]
    assert plan.files["final"].read_bytes() == data
    plan.files["final"].unlink()
    assert version == await _post(desk, confirm, proof)
    result = await desk.get(ROOT + pid)
    assert result["assets"] == version["assets"] and result["timeline"] == check["timeline"]
    await _bytes(desk, ROOT + pid + "/media/" + result["assets"]["final"]["id"], data)
    async with env["session_factory"]() as db:
        assert (await db.execute(select(func.count()).select_from(GraphNode))).scalar_one() >= 4
        state = await db.get(ConversationState, canvas_projection.conversation_id(pid))
        clips = state.payload["completed_review"]["enriched_clips"]
        assert len(clips) == 3 and clips[1]["versions"][0]["asset_id"] == result["assets"]["S2.clip"]["id"]
        state.payload = {}
        await db.commit()
    await desk.get(ROOT + pid, 409)
    monkeypatch.setattr(get_settings(), "ecom_canvas_workspaces", "")
    await desk.get(path + "/versions", 404)
    await _post(desk, confirm, proof, 404)


@pytest.mark.parametrize("replace_clip,variant", [(False, "card"), (True, "card"), (True, "branded")])
async def test_c09_c11_reprice_without_model_or_overwriting_job(desk, env, tmp_path, replace_clip, variant):
    from api import merchant_media
    from tests.test_canvas_source import make_job, _digest_tree
    from tests.test_merchant_footage import upload

    env["app"].include_router(merchant_media.router)
    seconds = 17 if variant == "branded" else 15
    url, story, _ = await _story(desk, seconds=seconds)
    path = url.removesuffix("/briefs")
    story["draft"].update(mode="local_store", cta="欢迎到店")
    await _post(desk, url, _write(await _preview(desk, url, story)))
    await desk.send(path + "/grants", 2, grant={**TERMS, "source_id": JOB})
    await _post(desk, url, _write(await _preview(desk, url, await desk.get(url))))
    root = make_job(Path(get_settings().output_dir), JOB, desk.scope["workspace_id"])
    before = _digest_tree(root)
    target = {**desk.scope, "expected_revision": 3, "brief_version": 2, "job_id": JOB, "variant": variant}
    check = await _post(desk, path + "/canvas/preview", target, 200)
    original = await _post(desk, path + "/canvas/confirm", {**target, **_proof(check)})
    facts = (await desk.get(url))["facts"]
    await desk.send(path, 3, patch=True, fields={**facts, "price_cny": "16.90"})
    rev = 4
    if replace_clip:
        grants = await desk.send(path + "/grants", 4, grant={**TERMS, "source_id": "milk"})
        rev = 5
        gid = next(g["id"] for g in grants["grants"] if g["source_id"] == "milk")
        shot = film(tmp_path / "milk.mp4", color="yellow", seconds=5)
        await upload(
            desk,
            path + "/brief-media",
            dict(**desk.scope, expected_revision=5, request_id="milk-001", grant_id=gid),
            shot,
        )
    updated = await desk.get(url)
    updated["draft"]["conditions"] = "仅限周末"
    if replace_clip:
        clip = next(m for m in updated["media"] if m["kind"] == "clip")
        updated["draft"]["shots"][1].update(
            source="clip", grant_id=gid, media_id=clip["media_id"], trim_end_ms=4000, framing="crop"
        )
    await _post(desk, url, _write(await _preview(desk, url, updated)))
    cmd = dict(
        target,
        expected_revision=rev,
        brief_version=3,
        request_id="recut-01",
        parent_version=1,
        fingerprint=original["fingerprint"],
        replace_clips=replace_clip,
    )
    revised = await _post(desk, path + "/recut", cmd)
    assert (await _post(desk, path + "/recut", cmd))["version"] == 2
    assert revised["card"]["price"] == "16.90" and "周末" in revised["card"]["note"]
    assert revised["duration_ms"] == seconds * 1000 and revised["incremental_cny"] == "0.00"
    for name in ("S1.clip", "S2.clip", "S3.clip", "S1.audio", "S2.audio", "S3.audio", "original", "final"):
        changed = revised["assets"][name]["sha256"] != original["assets"][name]["sha256"]
        assert changed == (name == "final" or replace_clip and name in ("original", "S2.clip"))
    assert before == _digest_tree(root)
    assert all(v["available"] for v in (await desk.get(path + "/versions"))["versions"])
    import io
    from PIL import Image

    item = revised["assets"]["final"]
    with canvas_files.read_asset(
        desk.scope["workspace_id"],
        revised["order_id"],
        revised["fingerprint"],
        "final",
        item,
        0,
        item["size"],
    ) as stream:
        output = tmp_path / "cut.mp4"
        output.write_bytes(stream.read())

    def sample(t):
        data = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                str(t),
                "-i",
                str(output),
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ]
        )
        return Image.open(io.BytesIO(data)).convert("RGB").getpixel((20, 100))

    red, green, blue = sample(6.2)
    assert (red > 190 and green > 190 and blue < 50) == replace_clip
    assert sample(1.9)[2] > 80 and sample(8.4)[0] > 110
