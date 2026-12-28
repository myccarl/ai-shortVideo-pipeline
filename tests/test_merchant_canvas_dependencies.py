"""Freeze the actual dependencies across import routes, versions and partial failures."""
import hashlib
import json
from pathlib import Path

import pytest

from api import merchant_media
from db.models import CommercialOrder, CommercialSource
from services.accounts.context import reset_current, set_current
from services.ecom import library, web_jobs
from services.merchant import canvas_files, catalog, footage, intake
from tests.test_canvas_source import make_job
from tests.test_merchant import _png
from tests.test_merchant_canvas import (
    FIELDS, JOB, ORDERS, PROFILE, ROOT, SHOP, TERMS, _counts, _manual, _post, _proof, _upload, desk,
    env, film, get_settings, web_env,  # noqa: F401
)
from tests.test_merchant_canvas_review import _approve, _save
from tests.test_merchant_footage import upload

pytestmark = pytest.mark.asyncio


async def _web_import(desk, *, with_artwork=False):
    ws = desk.scope["workspace_id"]
    base = make_job(Path(get_settings().output_dir), JOB, ws)
    records = {}
    if with_artwork:
        token = set_current(desk.principal)
        try:
            pics = [("cup.png", (base / "S1.png").read_bytes())]
            pid = library.create_product({"title": FIELDS["product"]}, pics)["id"]
            jid = web_jobs.create_job(web_jobs.EcomJobSpec(FIELDS["product"], "", product_id=pid), pics)
            made = json.loads((web_jobs.job_dir(jid) / "web_job.json").read_text())
            meta = base / "web_job.json"
            doc = json.loads(meta.read_text())
            doc["spec"]["product_id"] = pid
            for key in ("product_digest", "product_image_hashes"):
                doc[key] = made[key]
            meta.write_text(json.dumps(doc))
            kit = library.create_kit(dict(name="咖啡", slogan="现做", end_card=True, end_card_sec=2))["id"]
            library.save_logo(kit, _png())
            assert not await web_jobs.apply_brand(JOB, kit)
            records = catalog.sources(ws)
        finally:
            reset_current(token)

    await desk.send(SHOP, 0, profile=PROFILE, patch=True)
    order = await desk.send(ORDERS, 1, fields=dict(FIELDS, seconds=17))
    path = ORDERS + "/" + order["id"]
    manual = (await desk.send(path + "/grants", 1, grant=TERMS))["grants"][0]["id"]
    grants = {}
    for sid, row in records.items():
        g = dict(TERMS, source_id=sid, kind=row["kind"], source_digest=row["digest"])
        added = await desk.send(path + "/grants", 2 + len(grants), grant=g)
        grants[row["kind"]] = next(x for x in added["grants"] if x["source_id"] == sid)
    await _approve(desk, path, dict(
        path="existing", shots=[], existing_ref=JOB, existing_duration_ms=17000 if with_artwork else 15000,
        existing_verified=True, existing_grant_id=manual, price_type="regular", unit="杯",
        conditions="仅本店", mode="local_store", cta="欢迎到店",
    ))
    target = dict(**desk.scope, expected_revision=2 + len(grants), brief_version=1, job_id=JOB,
                  variant="branded" if with_artwork else "card")
    proof = _proof(await _post(desk, path + "/canvas/preview", target, 200))
    version = await _post(desk, path + "/canvas/confirm", {**target, **proof})
    return path, target, proof, version, base, manual, grants


@pytest.mark.parametrize("kind,action,legacy", [
    ("product", "revoke", False), ("brand", "detach", False),
    ("product", "detach", True), ("brand", "revoke", True),
])
async def test_supplemental_grants_withdrawn_relicensed_and_replayed(desk, env, kind, action, legacy):
    path, t, key, v, _, manual, grants = await _web_import(desk, with_artwork=True)
    g = grants[kind]
    async with env["session_factory"]() as db:
        src = await db.get(CommercialSource, v["source_id"])
        assert set(src.snapshot["permissions"]) == {manual, grants["product"]["id"], grants["brand"]["id"]}
        assert src.snapshot["licensed_versions"][g["source_id"]]["digest"] == g["source_digest"]
        if legacy:
            # Emulate the incomplete frozen mapping written before this fix.
            src.snapshot = {**src.snapshot, "permissions": [manual], "licensed_versions": {},
                            "decision_digest": "prior-incomplete-decision"}
            await db.commit()
    project = ROOT + v["project_id"]
    assert (await desk.get(project))["available"]
    extra = dict(purposes=["production"], reason="换证") if action == "revoke" else {}
    await desk.send(f"{path}/grants/{g['id']}/{action}", 4, code=200, **extra)
    await desk.get(project, 404)
    await desk.get(path + "/canvas/requests/" + key["request_id"], 404)
    await _post(desk, path + "/canvas/confirm", {**t, **key}, 404)
    for layer in ("upload.0", "brand.logo", "final"):
        response = await desk.client.get(project + "/media/" + v["assets"][layer]["id"],
                                         headers={**desk.headers, "Range": "bytes=0-3"})
        assert response.status_code == 404
    if action == "detach":
        await _approve(desk, path)
        await _post(desk, path + "/canvas/preview", dict(t, expected_revision=5, brief_version=2), 409)
    renewed = dict(TERMS, kind=kind, source_id=g["source_id"], source_digest=g["source_digest"],
                   evidence_ref="NEW")
    await desk.send(path + "/grants", 5, grant=renewed)
    brief = await _approve(desk, path)
    t.update(expected_revision=6, brief_version=brief["version"])
    preview = await _post(desk, path + "/canvas/preview", t, 200)
    assert preview["reauthorization_of"] == 1 and not preview["existing_project_id"]
    new = await _post(desk, path + "/canvas/confirm", {**t, **_proof(preview)})
    assert new["version"] == 2 and new["media_sha256"] == v["media_sha256"]
    await desk.get(project, 404)
    assert [r["available"] for r in (await desk.get(path + "/versions"))["versions"]] == [True, False]


@pytest.mark.parametrize("legacy", [False, True])
async def test_whole_clip_directory_lost_then_order_edited_and_reupload_attempted(desk, env, tmp_path, legacy):
    env["app"].include_router(merchant_media.router)
    path, t = await _manual(desk)
    oid, gid = path.split("/")[-1], t["grant_id"]
    a, b = film(tmp_path / "a.mp4"), film(tmp_path / "b.mp4", "blue")
    q = dict(**desk.scope, grant_id=gid, expected_revision=2, request_id="clip-test")
    await upload(desk, path + "/brief-media", q, a)
    # The clip was registered after the first brief. Even if the directory
    # disappears before the next save, its grant cannot become unbound.
    folder = footage._binding(t["workspace_id"], oid, gid)
    if legacy:
        await desk.send(path, 2, patch=True, fields=dict(FIELDS, goal="看样", price_cny=""))
        assert intake.CLIP_BINDINGS not in (await desk.get(path))["fields"]
        await _approve(desk, path)
        t.update(brief_version=2, expected_revision=3)
        async with env["session_factory"]() as db:
            order = await db.get(CommercialOrder, oid)
            order.fields = {k: v for k, v in order.fields.items() if k != intake.CLIP_BINDINGS}
            await db.commit()
    first, _ = await _save(desk, path, t, a)
    folder.rename(tmp_path / "held")
    assert (await desk.get(path + "/briefs"))["status"] == "stale"
    await _upload(desk, path, dict(t, parent_version=1), b, code=409)
    await upload(desk, path + "/brief-media", dict(q, expected_revision=t["expected_revision"],
                                                   request_id="replace-test"), b, 409)
    assert len((await desk.get(path + "/versions"))["versions"]) == 1
    (tmp_path / "held").rename(folder)
    assert (await desk.get(path + "/briefs"))["status"] == "confirmed"
    assert (await _upload(desk, path, t, a))["existing_project_id"] == first["project_id"]


async def test_different_clip_cannot_redefine_manual_receipt_after_import(desk, env, tmp_path):
    env["app"].include_router(merchant_media.router)
    path, t = await _manual(desk)
    a, b = film(tmp_path / "a.mp4"), film(tmp_path / "b.mp4", "blue")
    old, key = await _save(desk, path, t, a)
    q = dict(**desk.scope, grant_id=t["grant_id"], expected_revision=2, request_id="clip-later")
    await upload(desk, path + "/brief-media", q, b, 409)
    assert (await upload(desk, path + "/brief-media", q, a))["media_id"] == old["media_sha256"]
    assert await _upload(desk, path, t, a, key) == old


async def test_same_film_losing_a_track_or_changing_route_and_product(desk, env):
    path, t, key, v, base, manual, _ = await _web_import(desk)
    data = (base / "final_card_test.mp4").read_bytes()
    assert hashlib.sha256(data).hexdigest() == v["media_sha256"]
    rows = await _counts(env)
    q = dict(**desk.scope, grant_id=manual, expected_revision=2, brief_version=1, parent_version=1)
    await _upload(desk, path, q, data, code=409)
    await desk.send(path, 2, patch=True, fields=dict(FIELDS, product="奶油蛋糕", price_cny=""))
    draft = (await desk.get(path + "/briefs"))["draft"]
    draft.update(product="奶油蛋糕", price_type="", unit="", conditions="", mode="none", cta="")
    await _approve(desk, path, draft)
    q.update(expected_revision=3, brief_version=2)
    await _upload(desk, path, q, data, code=409)
    await _upload(desk, path, q, data, key, 409)
    await _post(desk, path + "/canvas/preview", dict(t, expected_revision=3, brief_version=2), 422)
    assert (await _post(desk, path + "/canvas/confirm", {**t, **key}))["version"] == 1
    assert await _counts(env) == rows


async def test_missing_private_track_disables_full_range_and_unrelated_asset_until_restored(desk, env, tmp_path):
    path, _, proof, v, _, _, _ = await _web_import(desk)
    item = v["assets"]["S2.audio"]
    file = canvas_files._folder(v["workspace_id"], v["order_id"], v["fingerprint"]) / canvas_files._filename(
        "S2.audio", item["sha256"])
    project = ROOT + v["project_id"]
    receipt = path + "/canvas/requests/" + proof["request_id"]
    held = tmp_path / "missing"
    file.rename(held)
    assert not (await desk.get(project))["available"]
    await desk.get(receipt, 409)
    for key in ("final", "S1.clip", "S2.audio"):
        url = project + "/media/" + v["assets"][key]["id"]
        for headers in ({}, {"Range": "bytes=0-3"}):
            response = await desk.client.get(url, headers={**desk.headers, **headers})
            assert response.status_code == 409
    held.rename(file)
    assert (await desk.get(receipt))["found"]
    response = await desk.client.get(project + "/media/" + v["assets"]["final"]["id"], headers=desk.headers)
    assert response.status_code == 200 and hashlib.sha256(response.content).hexdigest() == v["media_sha256"]
