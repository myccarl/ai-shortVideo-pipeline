"""7c.1 review: combine evidence, authority, decision, recovery and reuse states."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

from api import merchant_media
from services.accounts.context import reset_current, set_current
from services.ecom import library, web_jobs
from services.merchant import canvas_checks, canvas_files, canvas_source, catalog
from services.merchant.contracts import OrderFields
from tests.test_canvas_source import make_job
from tests.test_merchant import _png
from tests.test_merchant_canvas import (
    FIELDS, JOB, ORDERS, PROFILE, ROOT, SHOP, TERMS, _counts, _manual, _post, _preview, _proof,
    _story, _upload, _write, desk, env, film, get_settings, web_env,  # noqa: F401
)
from tests.test_merchant_footage import upload


async def _approve(desk, path, draft=None):
    url = path + "/briefs"
    preview = await _preview(desk, url, await desk.get(url), draft)
    assert preview["can_confirm"], preview["missing"]
    return await _post(desk, url, _write(preview))


async def _save(desk, path, params, data):
    key = _proof(await _upload(desk, path, params, data))
    return await _upload(desk, path, params, data, key), key


@pytest.mark.asyncio
async def test_clip_is_bound_even_on_replacement_or_after_file_loss(desk, env, tmp_path):
    env["app"].include_router(merchant_media.router)
    path, params = await _manual(desk)
    gid = params["grant_id"]
    red, blue = film(tmp_path / "a.mp4"), film(tmp_path / "b.mp4", "blue")
    q = {**desk.scope, "grant_id": gid, "expected_revision": 2, "request_id": "clip-load"}
    item = await upload(desk, path + "/brief-media", q, red)
    bad = await _upload(desk, path, params, blue, code=409)
    assert "实拍" in bad["detail"] and await _counts(env) == [0] * 6
    first, _ = await _save(desk, path, params, red)
    assert first["media_sha256"] == item["media_id"]
    await _upload(desk, path, dict(params, parent_version=1), blue, code=409)
    from services.merchant import footage
    folder = footage._binding(q["workspace_id"], first["order_id"], gid)
    (folder / item["media_id"]).rename(tmp_path / "offline")
    await _upload(desk, path, params, red, code=409)
    assert await _counts(env) == [1] * 6


@pytest.mark.asyncio
async def test_other_job_explicit_license_does_not_authorize_web_or_manual(desk, tmp_path):
    await desk.send(SHOP, 0, profile=PROFILE, patch=True)
    oid = (await desk.send(ORDERS, 1, fields=dict(FIELDS, price_cny="")))["id"]
    path = ORDERS + "/" + oid
    grant = (await desk.send(path + "/grants", 1, grant=dict(TERMS, source_id="web-A")))["grants"][0]
    url = path + "/briefs"
    draft = dict(path="existing", shots=[], existing_ref="web-B", existing_grant_id=grant["id"],
                 existing_duration_ms=1000, existing_verified=True)
    p = await _preview(desk, url, await desk.get(url), draft)
    assert not p["can_confirm"] and any("带货任务" in msg for msg in p["missing"])
    await _approve(desk, path, dict(draft, existing_ref="web-A"))
    t = dict(**desk.scope, expected_revision=2, brief_version=1)
    await _post(desk, path + "/canvas/preview", dict(t, job_id="web-B", variant="original"), 422)
    await _upload(desk, path, dict(t, parent_version=0, grant_id=grant["id"]), film(tmp_path / "a.mp4"), code=422)


@pytest.mark.asyncio
@pytest.mark.parametrize("remove", ["detach", "revoke"])
async def test_spare_removed_then_relicense_same_bytes_does_not_restore_v1(desk, tmp_path, env, remove):
    path, t = await _manual(desk)
    old = t["grant_id"]
    added = await desk.send(path + "/grants", 2, grant=dict(TERMS, source_id="SPARE"))
    spare = next(g["id"] for g in added["grants"] if g["id"] != old)
    await _approve(desk, path)
    t.update(expected_revision=3, brief_version=2)
    data = film(tmp_path / "v.mp4")
    one, key = await _save(desk, path, t, data)
    args = {"purposes": ["production"], "reason": "撤销备用"} if remove == "revoke" else {}
    await desk.send(f"{path}/grants/{spare}/{remove}", 3, code=200, **args)
    assert (await desk.get(ROOT + one["project_id"]))["available"]
    assert await _upload(desk, path, t, data, key) == one
    if remove == "revoke":
        return  # This selected but withdrawn grant still blocks new production.
    await desk.send(f"{path}/grants/{old}/revoke", 4, purposes=["production"], reason="续证")
    grants = (await desk.send(path + "/grants", 5, grant=dict(TERMS, evidence_ref="NEW")))["grants"]
    renewed = next(g["id"] for g in grants if g["selected"])
    url = path + "/briefs"
    draft = (await desk.get(url))["draft"]
    draft.update(existing_grant_id=renewed)
    await _approve(desk, path, draft)
    t.update(expected_revision=6, brief_version=3, grant_id=renewed, parent_version=1)
    checked = await _upload(desk, path, t, data)
    assert checked["reauthorization_of"] == 1 and checked["existing_project_id"] is None
    await desk.get(ROOT + one["project_id"], 404)
    await desk.get(path + "/canvas/requests/" + key["request_id"], 404)
    two, proof = await _save(desk, path, t, data)
    assert two["version"] == 2 and two["fingerprint"] != one["fingerprint"]
    assert two == await _upload(desk, path, t, data, proof)
    assert (await _upload(desk, path, t, data))["existing_project_id"] == two["project_id"]
    assert [v["available"] for v in (await desk.get(path + "/versions"))["versions"]] == [True, False]
    assert await _counts(env) == [2] * 6


@pytest.mark.asyncio
async def test_old_receipt_survives_but_same_media_cannot_move_to_new_product(desk, tmp_path, env):
    path, t = await _manual(desk)
    data = film(tmp_path / "v.mp4")
    one, key = await _save(desk, path, t, data)
    await desk.send(path, 2, patch=True, fields=dict(FIELDS, product="奶油蛋糕", price_cny=""))
    await _approve(desk, path)
    new = dict(t, parent_version=1, expected_revision=3, brief_version=2)
    refused = await _upload(desk, path, new, data, code=409)
    assert "V1" in refused["detail"] and "V2" in refused["detail"]
    await _upload(desk, path, new, data, _proof(key), 409)
    assert await _upload(desk, path, t, data, key) == one
    assert await _counts(env) == [1] * 6


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before", "after"])
async def test_loss_at_commit_then_restore_and_replay(desk, tmp_path, env, monkeypatch, when):
    path, t = await _manual(desk)
    data = film(tmp_path / "v.mp4")
    p = await _upload(desk, path, t, data)
    key = _proof(p)
    folder = canvas_files._folder(t["workspace_id"], p["order_id"], p["fingerprint"])
    lost = tmp_path / "lost"
    names = []

    def move():
        names.append(next(folder.iterdir()))
        names[-1].rename(lost)

    with monkeypatch.context() as m:
        if when == "before":
            recheck = canvas_source.recheck

            def interrupt(plan):
                recheck(plan)
                move()

            m.setattr(canvas_source, "recheck", interrupt)
        else:
            cls = type(env["session_factory"]())
            commit = cls.commit

            async def interrupt(db):
                await commit(db)
                move()

            m.setattr(cls, "commit", interrupt)
        await _upload(desk, path, t, data, key, 409)
    assert len(names) == 1 and await _counts(env) == [int(when == "after")] * 6
    if when == "after":
        record = (await desk.get(path + "/versions"))["versions"][0]
        for view in (record, await desk.get(ROOT + record["project_id"])):
            assert not view["available"] and view["authorized"] and view["bundle_status"] == "damaged"
            assert not view["assets"]
        await desk.get(path + "/canvas/requests/" + key["request_id"], 409)
        await _upload(desk, path, t, data, code=409)
    lost.rename(names[0])
    first = await _upload(desk, path, t, data, key)
    assert first["available"] and (await desk.get(path + "/versions"))["versions"][0]["available"]
    assert await _counts(env) == [1] * 6


@pytest.mark.asyncio
async def test_product_reorder_and_price_edit_independent_of_historical_permission(desk, env):
    url, view, images = await _story(desk)
    path = url.removesuffix("/briefs")
    pid = view["facts"]["product_id"]
    await desk.send(path + "/grants", 2, grant=dict(TERMS, source_id=JOB))
    draft = dict(view["draft"], mode="local_store", cta="欢迎到店")
    await _approve(desk, path, draft)
    target = dict(**desk.scope, expected_revision=3, brief_version=1, job_id=JOB, variant="card")
    folder = make_job(Path(get_settings().output_dir), JOB, target["workspace_id"])
    file = folder / "web_job.json"
    state = json.loads(file.read_text())
    state["spec"]["product_id"] = pid
    file.write_text(json.dumps(state))
    pre = path + "/canvas/preview"
    assert "商品图片" in (await _post(desk, pre, target, 422))["detail"]
    for name, blob in images:
        (folder / name).write_bytes(blob)
    state["image_paths"] = [name for name, _ in images]
    token = set_current(desk.principal)
    try:
        jid = web_jobs.create_job(web_jobs.EcomJobSpec("桂花拿铁", "", product_id=pid), images)
        created = json.loads((web_jobs.job_dir(jid) / "web_job.json").read_text())
        for field in ("product_digest", "product_image_hashes"):
            state[field] = created[field]
        assert state["product_image_hashes"] == [hashlib.sha256(blob).hexdigest() for _, blob in images]
        assert state["product_digest"] == view["sources"][pid]
        file.write_text(json.dumps(state))
        library.update_product(pid, {"price": "99.99"})
        preview = await _post(desk, pre, target, 200)
        state["image_paths"].reverse()
        file.write_text(json.dumps(state))
        assert "商品图片" in (await _post(desk, pre, target, 422))["detail"]
        state["image_paths"].reverse()
        file.write_text(json.dumps(state))
        one = await _post(desk, path + "/canvas/confirm", {**target, **_proof(preview)})
        library.update_product(pid, {}, images[::-1])
        await _post(desk, pre, target, 409)
        assert (await desk.get(ROOT + one["project_id"]))["available"]
        assert (await desk.get(path + "/versions"))["versions"][0]["available"]
    finally:
        reset_current(token)
    gid = draft["shots"][0]["grant_id"]
    await desk.send(f"{path}/grants/{gid}/revoke", 3, purposes=["production"], reason="撤销")
    await desk.get(ROOT + one["project_id"], 404)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["slogan", "logo"])
async def test_real_brand_snapshot_cannot_be_relabelled_with_new_license(desk, env, change):
    ws = desk.scope["workspace_id"]
    folder = make_job(Path(get_settings().output_dir), JOB, ws)
    token = set_current(desk.principal)
    try:
        kid = library.create_kit(dict(name="咖啡馆", color="#112233", slogan="旧片尾", end_card=True,
                                      end_card_sec=2))["id"]
        library.save_logo(kid, _png())
        before = catalog.sources(ws)[kid]["digest"]
        assert not await web_jobs.apply_brand(JOB, kid)
        state = json.loads((folder / "web_job.json").read_text())
        assert state["branded"]["render_digest"] == before
        assert state["branded"]["logo_sha256"] == hashlib.sha256(library.kit_logo_path(kid).read_bytes()).hexdigest()
        if change == "logo":
            library.save_logo(kid, _png((37, 70, 44)))
        else:
            library.update_kit(kid, {"slogan": "新片尾"})
        after = catalog.sources(ws)[kid]["digest"]
        assert before != after
    finally:
        reset_current(token)
    await desk.send(SHOP, 0, profile=dict(PROFILE, brand_id=kid), source_digest=after, patch=True)
    oid = (await desk.send(ORDERS, 1, fields=dict(FIELDS, seconds=17)))["id"]
    path = ORDERS + "/" + oid
    await desk.send(path + "/grants", 1, grant=dict(TERMS, kind="brand", source_id=kid, source_digest=after))
    row = await desk.send(path + "/grants", 2, grant=TERMS)
    gid = next(g["id"] for g in row["grants"] if g["kind"] == "manual")
    await _approve(desk, path, dict(path="existing", shots=[], existing_ref=JOB, existing_duration_ms=17000,
                                  existing_verified=True, existing_grant_id=gid, price_type="regular",
                                  unit="杯", conditions="仅本店", mode="local_store", cta="欢迎到店"))
    t = dict(**desk.scope, expected_revision=3, brief_version=1, job_id=JOB, variant="branded")
    assert "品牌" in (await _post(desk, path + "/canvas/preview", t, 422))["detail"]
    assert await _counts(env) == [0] * 6


@pytest.mark.asyncio
async def test_no_price_and_no_guidance_blocks_card_at_both_gates(desk, env):
    url, view, _ = await _story(desk, price="")
    path = url.removesuffix("/briefs")
    await desk.send(path + "/grants", 2, grant=dict(TERMS, source_id=JOB))
    await _approve(desk, path, view["draft"])
    t = dict(**desk.scope, expected_revision=3, brief_version=1, job_id=JOB, variant="card")
    make_job(Path(get_settings().output_dir), JOB, t["workspace_id"])
    assert "价格卡" in (await _post(desk, path + "/canvas/preview", t, 422))["detail"]
    original = await _post(desk, path + "/canvas/preview", dict(t, variant="original"), 200)
    await _post(desk, path + "/canvas/confirm", {**t, **_proof(original)}, 422)
    assert await _counts(env) == [0] * 6


@pytest.mark.parametrize("price,cta,note,extra,allowed", [
    ("￥19.9", "欢迎到店", "仅本店", "", True),
    ("19.90", "", "", "店内价 19.91", False),
    ("19.89", "", "", "", False),
    ("19.90", "点击下方小黄车 ↓", "", "", False),
    ("19.90", "扫码领取", "", "", False),
    ("19.90", "", "仅限会员", "", False),
    ("19.90", "", "买一送一", "", False),
])
def test_body_and_card_checked_independently(price, cta, note, extra, allowed):
    live = {"facts": OrderFields(**FIELDS).model_dump(), "draft": dict(mode="local_store", cta="欢迎到店", price_card=True,
            price_type="regular", unit="杯", conditions="仅本店"), "effective_cta": "欢迎到店"}
    offer = dict(price="19.90", cta="欢迎到店", status="verified")
    source = dict(has_card=True, card=offer, body_offer=offer, warnings=[], body_lines=[extra],
                  body_offers=[offer, dict(price=price, cta=cta, note=note)])
    if allowed:
        canvas_checks._offer(source, live, datetime.now(timezone.utc))
    else:
        with pytest.raises(HTTPException) as exc:
            canvas_checks._offer(source, live, datetime.now(timezone.utc))
        assert exc.value.status_code == 422


def test_replacing_media_does_not_remove_shared_claim_evidence():
    live = dict(facts={"product_id": ""}, opening_profile={"brand_id": ""},
                draft=dict(path="existing", existing_grant_id="A", claims=[dict(text="门店现做", grant_id="A")]),
                scope=[dict(id=k, kind="manual", source_id=k, effective=["production"]) for k in ("A", "B", "C")])
    assert canvas_checks.permission_ids(live, grant_id="B") == ["A", "B"]


@pytest.mark.parametrize("field", ["voice", "points"])
def test_other_rendered_surfaces_cannot_contradict_approved_offer(field):
    live = dict(facts=OrderFields(**FIELDS).model_dump(), draft=dict(price_card=True, price_type="regular", unit="杯", conditions="无"),
                effective_cta="")
    source = dict(has_card=True, card=dict(price="19.9"), warnings=[])
    if field == "voice":
        source["shots"] = [dict(narration="到店价39元", source_status={"audio": "verified"})]
    else:
        source["card"].update(points=[dict(key="39元", text="门店自提")])
    with pytest.raises(HTTPException) as exc:
        canvas_checks._offer(source, live, datetime.now(timezone.utc))
    assert exc.value.status_code == 422 and "售价" in exc.value.detail


@pytest.mark.parametrize("end_card,logo,slogan,rejected", [
    (False, True, "限时只要39元", False),
    (True, True, "限时只要39元", True),
    (True, True, "", False),
    (True, False, "", True),
])
def test_only_text_displayed_on_the_selected_tail_is_a_price_claim(end_card, logo, slogan, rejected):
    live = dict(facts=OrderFields(**dict(FIELDS, price_cny="")).model_dump(), draft={}, effective_cta="")
    brand = dict(config=dict(end_card=end_card, name="到店价39元", slogan=slogan), has_logo=logo)
    source = dict(has_card=False, brand=brand, warnings=[])
    if rejected:
        with pytest.raises(HTTPException) as exc:
            canvas_checks._offer(source, live, datetime.now(timezone.utc))
        assert exc.value.status_code == 422
    else:
        canvas_checks._offer(source, live, datetime.now(timezone.utc))
