"""A01-A04 / B01-B04. Personal sessions, real catalogue bytes, no provider."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from db.models import BriefVersion, CommercialOrder, MerchantRequest
from services.accounts.context import reset_current, set_current
from services.ecom import library
from services.merchant import intake
from tests.test_merchant import (
    FIELDS, ORDERS, PROFILE, SHOP, TERMS, _png, _shop, get_settings,
    env, shop, web_env,  # noqa: F401
)

pytestmark = pytest.mark.asyncio


async def _post(shop, url, body, code=201):
    r = await shop.client.post(url, headers=shop.headers, json=body)
    assert r.status_code == code, r.text
    if code < 300:
        assert 'no-store' in r.headers['cache-control']
    return r.json()


def _input(view, draft=None):
    return dict(workspace_id=view["workspace_id"], actor_id=view["actor_id"],
                expected_revision=view["revision"], expected_version=view["version"],
                expected_profile_revision=view["profile_revision"], draft=draft or view["draft"])


async def _preview(shop, url, view, draft=None):
    return await _post(shop, url + "/preview", _input(view, draft), 200)


def _write(view, action="confirm", key=None):
    return {**_input(view), "request_id": key or uuid4().hex, "action": action,
            "preview_hash": view["preview_hash"], "script_checked": action == "confirm",
            "scope_checked": action == "confirm", "budget_checked": action == "confirm"}


async def _story(shop, *, price="19.90", seconds=15):
    token = set_current(shop.principal)
    images = [("front.png", _png()), ("side.png", _png((4, 108, 62)))]
    try:
        pid = library.create_product({"title": "桂花拿铁"}, images)["id"]
    finally:
        reset_current(token)
    item = next(s for s in (await shop.get(SHOP))["sources"] if s["id"] == pid)
    await shop.send(SHOP, 0, profile=PROFILE, patch=True)
    order = await shop.send(ORDERS, 1, fields={**FIELDS, "price_cny": price, "product_id": pid, "seconds":seconds},
                            source_digest=item["digest"])
    path = ORDERS + "/" + order["id"]
    await shop.send(path + "/grants", 1, grant={**TERMS, "kind": "product", "source_id": pid,
                    "source_digest": item["digest"], "showcase": True})
    url = path + "/briefs"
    view = await shop.get(url)
    assert view["status"] == "draft" and view["version"] == 0 and len(view["media"]) == 2
    draft = view["draft"]
    draft.update(moment="奶泡与桂花", voice_mode="visual", opinions="保留杯身标识",
                 claims=[{"text": "每日现做", "evidence": "店主确认现做"}])
    if price:
        draft.update(price_type="regular", unit="杯", conditions="仅本店", price_card=True,
                     card_ms=5000, transition_ms=400)
    for index, s in enumerate(draft["shots"]):
        media = view["media"][index % 2]
        s.update(source="image", grant_id=media["grant_id"], media_id=media["media_id"], visual="奶泡细节",
                 caption="桂花拿铁", verified=True)
    return url, view, images


async def _counts(env):
    async with env["session_factory"]() as db:
        return [(await db.execute(select(func.count()).select_from(t))).scalar()
                for t in (BriefVersion, CommercialOrder, MerchantRequest)]


@pytest.mark.parametrize("mode,cta,expected", [
    ("none", "", ""), ("local_store", "", ""), ("local_store", "欢迎到店品尝", "欢迎到店品尝"),
    ("commerce", "", "点击下方小黄车"),
])
async def test_b01_manual_no_price_no_automatic_cart_or_generation(shop, env, mode, cta, expected):
    url, v, _ = await _story(shop, price="")
    v["draft"].update(mode=mode, cta=cta)
    before = await _counts(env)
    p = await _preview(shop, url, v)
    assert p["can_confirm"] and not p["missing"] and p["effective_cta"] == expected
    assert p["timeline"]["total_ms"] == 10400 and p["timeline"]["card_ms"] == 0
    assert p["preview_hash"] == (await _preview(shop, url, v))["preview_hash"]
    assert await _counts(env) == before
    saved = await _post(shop, url, _write(p, "save"))
    assert not saved["purchase_authorized"] and not saved["final_approved"] and saved["version"] == 1
    assert (await _counts(env)) == [1, *before[1:]]


async def test_b01_bad_copy_and_fact_bindings_block_only_confirmation(shop):
    url, v, _ = await _story(shop, price="")
    for text in ["点小 黄 车", "下方↓", "购物车", "欢迎到店", "19.90元", "19块", "下 单", "原价39", "限时优惠"]:
        v["draft"]["shots"][0]["caption"] = text
        p = await _preview(shop, url, v)
        assert not p["can_confirm"], text
        await _post(shop, url, _write(p), 422)
    v["draft"]["shots"][0]["caption"] = "新鲜现做"
    v["draft"].update(price_card=True, card_ms=5000)
    p = await _preview(shop, url, v)
    assert p["timeline"]["card_ms"] == 0 and p["missing"]
    v["draft"].update(price_card=False, card_ms=0, claims=[dict(text="每日现做")])
    p = await _preview(shop, url, v)
    assert "卖点1" in str(p["missing"])
    v["draft"]["claims"][0]["grant_id"] = v["media"][0]["grant_id"]
    assert (await _preview(shop, url, v))["can_confirm"]


async def test_b04_three_shots_overlap_tail_and_withdrawal_are_zero_cost(shop, env):
    url, v, _ = await _story(shop)
    p = await _preview(shop, url, v)
    assert p["timeline"] == dict(main_ms=10400, card_ms=5000, transition_ms=400, total_ms=15000,
                                 tail_ms=0, over_ms=0, limit_ms=15000)
    assert p["can_confirm"], p
    for check in ("script_checked", "scope_checked", "budget_checked"):
        await _post(shop, url, {**_write(p), check: False}, 422)
    await _post(shop, url, {**_write(p), "purchase_authorized": True}, 422)
    original = _write(p)
    a = await _post(shop, url, original)
    assert a["status"] == "confirmed" and not a["can_confirm"] and not a["purchase_authorized"]
    assert not a["final_approved"] and a["version"] == 1
    a["draft"]["tail_ms"] = 2000
    too_long = await _preview(shop, url, a)
    assert too_long["timeline"]["total_ms"] == 17000 and too_long["timeline"]["over_ms"] == 2000
    assert not too_long["can_confirm"]
    await _post(shop, url, _write(too_long), 422)
    live = await shop.get(url)
    assert live["status"] == "confirmed" and live["timeline"]["total_ms"] == 15000
    undo = _write(live, "cancel")
    now = await _post(shop, url, undo)
    assert now["status"] == "cancelled" and now["version"] == 2
    assert await _post(shop, url, undo) == now
    replay = await _post(shop, url, original)
    assert replay["status"] == "cancelled" and replay["receipt"]["version"] == 1
    assert (await shop.get(url + "/1"))["historical"]
    await _post(shop, url, {**undo, "action": "save"}, 409)
    await _post(shop, url, _write(now, "cancel"), 409)
    assert await _counts(env) == [2, 1, 3]


async def test_b02_live_profile_order_price_and_grant_do_not_transfer_confirmation(shop):
    url, v, _ = await _story(shop)
    path = url.removesuffix("/briefs")
    first = _write(await _preview(shop, url, v))
    confirmed = await _post(shop, url, first)
    await shop.send(SHOP, 1, patch=True, profile={**PROFILE, "name": "新店名"})
    renamed = await shop.get(url)
    assert renamed["status"] == "stale" and renamed["store_name"] == "新店名"
    assert confirmed["store_name"] == renamed["opening_profile"]["name"] == PROFILE["name"]
    assert (await shop.get(url + "/1"))["store_name"] == PROFILE["name"]
    await _post(shop, url, _write(confirmed), 409)
    revived = await _post(shop, url, _write(await _preview(shop, url, renamed)))
    assert revived["version"] == 2 and revived["status"] == "confirmed"
    await shop.send(path, 2, patch=True, fields={**revived["facts"], "price_cny": "20.00"})
    repriced = await shop.get(url)
    assert repriced["status"] == "stale" and repriced["facts_hash"] != revived["facts_hash"]
    assert repriced["visual_hash"] == revived["visual_hash"]
    assert repriced["facts_changed"] and not repriced["visual_changed"] and not repriced["scope_changed"]
    current = await _post(shop, url, _write(await _preview(shop, url, repriced)))
    await shop.send(path, 3, patch=True, fields={**current["facts"], "promo_start": "2035-01-01",
                                                "promo_end": "2035-01-31"})
    stale = await shop.get(url)
    assert stale["status"] == "stale" and stale["facts_hash"] != current["facts_hash"]
    fresh = await _post(shop, url, _write(await _preview(shop, url, stale)))
    swapped = deepcopy(fresh["draft"])
    swapped["shots"].reverse()
    swapped["shots"][0]["media_id"] = fresh["media"][1]["media_id"]
    assert (await _preview(shop, url, fresh, swapped))["visual_hash"] != fresh["visual_hash"]
    gid = fresh["scope"][0]["id"]
    await shop.send(path + "/grants/" + gid + "/revoke", 4, purposes=["showcase"], reason="撤回展示")
    partial = await shop.get(url)
    assert partial["status"] == "stale" and partial["scope_hash"] != fresh["scope_hash"]
    assert partial["visual_hash"] == fresh["visual_hash"]
    assert partial["scope_changed"] and not partial["visual_changed"] and not partial["facts_changed"]
    assert partial["scope"][0]["effective"] == ["production"]
    await shop.send(path + "/grants/" + gid + "/revoke", 5, purposes=["production"], reason="撤回制作")
    replay = await _post(shop, url, first)
    assert replay["status"] == "stale" and not replay["can_confirm"] and not replay["media"]
    await _post(shop, url, _write(replay), 422)


@pytest.mark.parametrize("reorder", [True, False])
async def test_b02_image_content_and_order_not_library_price_invalidate_visual(shop, reorder):
    url, v, images = await _story(shop)
    p = await _preview(shop, url, v)
    current = await _post(shop, url, _write(p))
    token = set_current(shop.principal)
    try:
        pid = v["facts"]["product_id"]
        library.update_product(pid, {"price": "90"})
        same = await shop.get(url)
        assert same["status"] == "confirmed" and same["visual_hash"] == p["visual_hash"]
        patch = images[::-1] if reorder else [images[0], ("two.png", _png((19, 1, 7)))]
        library.update_product(pid, {}, patch)
        after = await shop.get(url)
        assert after["visual_hash"] != current["visual_hash"] and not after["media"]
        assert after["visual_changed"] and after["scope_changed"]
        assert after["status"] == "stale" and not after["can_confirm"]
        await _post(shop, url, _write(current, "save"), 409)
    finally:
        reset_current(token)


async def test_b02_b03_declared_price_terms_and_voice_modes(shop):
    url, v, _ = await _story(shop)
    d = v["draft"]
    for text in ["仅29元", "免费", "免单", "九十九元", "只要¥25", "限时优惠"]:
        d["shots"][0]["caption"] = text
        assert not (await _preview(shop, url, v))["can_confirm"], text
    d["shots"][0]["caption"] = "售价19.9元"
    d["price_type"] = "promo"
    assert not (await _preview(shop, url, v))["can_confirm"]
    d.update(price_type="regular", voice_mode="")
    assert not (await _preview(shop, url, v))["can_confirm"]
    d["shots"][0].update(narration="尝一口桂花拿铁", source="ai")
    for mode in ("provided", "visual", "record"):
        d["voice_mode"] = mode
        p = await _preview(shop, url, v)
        assert p["can_confirm"] == (mode == "record")
        assert "AI" in str(p["warnings"])
    d["shots"][0]["verified"] = False
    assert not (await _preview(shop, url, v))["can_confirm"]


async def test_b03_clip_audio_framing_freeze_and_cuts(shop, monkeypatch):
    url, v, _ = await _story(shop)
    from services.merchant import footage
    clips = [dict(v["media"][0], kind="clip", width=1920, height=1080, duration_ms=2500, has_audio=False)]
    monkeypatch.setattr(footage, "items", lambda ws, order: clips + v["media"][1:])
    s = v["draft"]["shots"][0]
    v["draft"]["shots"][2]["media_id"] = v["media"][1]["media_id"]
    s.update(source="clip", trim_end_ms=2500, keep_audio=True)
    p = await _preview(shop, url, v)
    assert all(k in str(p["missing"]) for k in ["竖屏", "没有", "不足"])
    s.update(keep_audio=False, framing="crop", shortage="freeze")
    p = await _preview(shop, url, v)
    assert p["can_confirm"] and "500 毫秒" in str(p["warnings"])
    for start, end in ((0, 0), (1000, 500), (100, 2501)):
        s.update(trim_start_ms=start, trim_end_ms=end)
        assert not (await _preview(shop, url, v))["can_confirm"]
    clips[0].update(has_audio=True, duration_ms=5000)
    s.update(trim_start_ms=500, trim_end_ms=3500, keep_audio=True, shortage="reject", framing="fit")
    p = await _preview(shop, url, v)
    assert p["can_confirm"]
    s["trim_end_ms"] = 3501
    assert not (await _preview(shop, url, v))["can_confirm"]


async def test_b03_existing_cut_has_no_script_purchase_and_loses_verification_on_expiry(shop, monkeypatch):
    order = await shop.start()
    path = ORDERS + "/" + order["id"]
    row = await shop.send(path + "/grants", 1, grant=TERMS)
    url = path + "/briefs"
    view = await shop.get(url)
    draft = dict(path="existing", shots=[], existing_ref="ARCHIVE", existing_duration_ms=14999,
                 price_type="regular", unit="杯", conditions="到店")
    partial = await _preview(shop, url, view, draft)
    assert partial["unverified"] and not partial["can_confirm"]
    saved = await _post(shop, url, _write(partial, "save"))
    draft.update(existing_verified=True, existing_grant_id=row["grants"][0]["id"])
    p = await _preview(shop, url, saved, draft)
    assert not p["unverified"] and p["can_confirm"] and p["timeline"]["total_ms"] == 14999
    mismatch = await _preview(shop, url, saved, dict(draft, product="上一版的单品"))
    assert not mismatch["can_confirm"] and "单品" in str(mismatch["missing"])
    original = _write(p)
    ok = await _post(shop, url, original)
    assert not ok["draft"]["shots"] and ok["status"] == "confirmed"

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2100, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(intake, "datetime", Later)
    expired = await _post(shop, url, original)
    assert expired["status"] == "stale" and expired["unverified"] and not expired["can_confirm"]


async def test_scope_receipts_old_preview_and_switch_off(shop, monkeypatch):
    url, v, _ = await _story(shop)
    p = await _preview(shop, url, v)
    other = await _shop(shop.client, "otherstore")
    ws = shop.principal.workspace_id
    monkeypatch.setattr(get_settings(), "merchant_workspaces", f"{ws},{other.principal.workspace_id}")
    await other.start()
    await other.get(url, 404)
    await _post(other, url, {**_write(p), **other.scope}, 404)
    await _post(shop, url, {**_write(p), **other.scope}, 404)
    forged = deepcopy(p)
    forged["draft"]["shots"][0]["grant_id"] = "OTHER"
    await _post(shop, url, _write(forged), 404)
    forged = deepcopy(p)
    forged["draft"]["opinions"] = "改了意见"
    await _post(shop, url, _write(forged), 409)
    original = _write(p)
    await _post(shop, url, original)
    rpath = url + "/requests/" + original["request_id"]
    assert (await shop.get(rpath))["found"]
    await other.get(rpath, 404)
    await _post(shop, url, _write(p), 409)
    await _post(shop, url, {**original, "action": "save"}, 409)
    monkeypatch.setattr(get_settings(), "merchant_workspaces", "")
    r = await shop.get(url)
    assert r["readonly"] and not r["can_confirm"]
    await _post(shop, url, original, 404)
    await _post(shop, url + "/preview", _input(r), 404)


async def test_b01_only_commerce_uses_cart_and_arrow_in_card_or_overlay(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    from pipeline.ecommerce_video import assemble
    from services.ecom import offer_card

    raw = dict(price="18", points=[{"key": "桂花"}])
    assert offer_card.validate(raw)["cta"] == "点击下方小黄车"
    assert offer_card.validate(raw, mode="local_store")["cta"] == ""
    assert offer_card.validate(dict(raw, cta="购物车"), mode="none")["cta"] == ""
    with pytest.raises(offer_card.OfferCardError):
        offer_card.validate(dict(raw, cta="点击下方小黄车"), mode="local_store")
    template = (Path(__file__).parents[1] / "motion/offer-card/index.html").read_text()
    assert "小黄车" not in template and "if (!v.cta?.trim())" in template
    labels = []
    monkeypatch.setattr(assemble, "_pill", lambda _, label, *a, **kw: labels.append(label))
    shot = SimpleNamespace(type="cta", onscreen_text="")
    product = SimpleNamespace(price="", cta_text="欢迎到店")
    args = (shot, None, product, tmp_path / "test.png", False)
    assemble.render_overlay(*args, mode="local_store")
    assemble.render_overlay(*args, mode="none")
    product.cta_text = "点击下方小黄车"
    assemble.render_overlay(*args)
    assert labels == ["欢迎到店", "点击下方小黄车 ↓"]


@pytest.mark.parametrize("price", ["", "19.90"])
async def test_b01_portions_are_not_currency_and_offers_require_evidence(shop, price):
    url, v, _ = await _story(shop, price=price)
    d = v["draft"]
    d["conditions"] = "不参与其他优惠"
    for text in ("夹起一块排骨", "只要3分钟", "放入2块排骨"):
        d["shots"][0]["visual"] = text
        assert (await _preview(shop, url, v))["can_confirm"], text
    for text in ("售价 29.9", "价格：29", "只要19.9", "每杯￥19.90"):
        d["shots"][0]["caption"] = text
        assert (await _preview(shop, url, v))["can_confirm"] == (bool(price) and "19" in text), text
    if price:
        await shop.send(url.removesuffix("/briefs"), 2, patch=True, fields={
            **v["facts"], "promo_start": "2035-01-01", "promo_end": "2035-01-31"})
        v = await shop.get(url)
        d["price_type"] = "promo"
        d["shots"][0]["caption"] = "买一送一"
        assert not (await _preview(shop, url, v, d))["can_confirm"]
        d["claims"].append(dict(text="活动期间买一送一", evidence="店主确认"))
        assert (await _preview(shop, url, v, d))["can_confirm"]
        d["shots"][0]["caption"] = "买一送二"
        assert not (await _preview(shop, url, v, d))["can_confirm"]
