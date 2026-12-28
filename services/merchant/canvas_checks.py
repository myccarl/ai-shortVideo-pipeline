"""Match actual production evidence to the scope and copy approved in a merchant brief."""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from services.merchant import brief_plan, catalog, footage
from services.merchant.brief_contracts import Draft


def _warn(source, message):
    if message not in source["warnings"]:
        source["warnings"].append(message)


def permission_ids(live, *, job_id="", grant_id=""):
    """The production gate uses the whole order. A frozen version uses its own dependencies."""
    draft = Draft.model_validate(live["draft"])
    required = brief_plan.references(draft.model_copy(update={"existing_grant_id": ""}))
    if grant_id:
        required.add(grant_id)
    elif draft.path == "existing":
        required.add(draft.existing_grant_id)
    for g in live["scope"]:
        if ((g["kind"] == "product" and g["source_id"] == live["facts"]["product_id"])
                or (g["kind"] == "brand" and g["source_id"] == live["opening_profile"]["brand_id"])
                or (g["kind"] == "manual" and job_id and draft.path == "story" and g["source_id"] == job_id)):
            required.add(g["id"])
    if not required or not required <= {g["id"] for g in live["scope"] if "production" in g["effective"]}:
        raise HTTPException(409, "成片制作许可已变化，请重新确认简报")
    return sorted(required)


def decision_digest(live, required):
    # A new document number can replace the permission for the *same* work.
    # It cannot move a film to a different item, campaign, script or image version.
    identities = {g["id"]: [g["kind"], g["source_id"], g["source_digest"]]
                  for g in live["scope"] if g["id"] in required}

    def normalize(value):
        if isinstance(value, dict):
            return {k: identities.get(v, "") if k.endswith("grant_id") else normalize(v) for k, v in value.items()}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return catalog.digest([live["facts"], live["profile"], live["opening_profile"],
                           normalize(live["draft"]), sorted(identities.values())])


def _catalog_versions(plan, live):
    source = plan.snapshot
    product = source.get("product_id")
    brand = source.get("brand") or {}
    kit = brand.get("kit_id")
    approved = live["facts"]["product_id"]
    shop_kit = live["opening_profile"]["brand_id"]
    if approved and product and approved != product:
        raise HTTPException(422, "带货任务的商品编号与工单不符")
    if shop_kit and kit and shop_kit != kit:
        raise HTTPException(422, "所选成片的品牌包与工单不符")
    keys = {key for key in (product, kit) if key and key in live["sources"]}
    known = catalog.sources(live["workspace_id"], keys, evidence=True) if keys else {}

    def evidence(key):
        item = known.get(key)
        if not item or item["digest"] != live["sources"][key]:
            raise HTTPException(409, "商品或品牌版本发生变化，请重新核对许可")
        return item["evidence"]

    # Ordered inputs, including duplicates, matter. Comparing sets loses the hero image.
    captured = source.get("product_image_hashes") or []
    uploads = {k: v for k, v in plan.hashes.items() if k.startswith("upload.")}
    inputs = {k: v for k, v in plan.hashes.items() if k.startswith("input.")}
    if product in keys:
        expected = evidence(product)["media"]
        if source.get("product_digest") and source["product_digest"] != live["sources"][product]:
            raise HTTPException(422, "成片制作时的商品版本与已授权版本不符")
        if captured and captured != expected:
            raise HTTPException(422, "制作时的商品图片与本单授权版本或顺序不符")
        if not source.get("product_digest"):
            _warn(source, "历史任务没有完整商品版本记录，请人工核实原稿和许可范围")
    else:
        expected = captured
        _warn(source, "商品库版本未与本单直接绑定，请按成片许可人工核实商品与图片")
    if expected:
        for prefix, found in (("upload", uploads), ("input", inputs)):
            if found and found != {f"{prefix}.{i}": sha for i, sha in enumerate(expected)}:
                raise HTTPException(422, "成片的商品图片内容、数量或顺序与授权版本不符")
    if not uploads and not inputs:
        _warn(source, "原始商品图缺失，请单独确认原成片的图片授权")
    if kit in keys:
        facts = evidence(kit)
        digest = brand.get("render_digest")
        logo = brand.get("logo_sha256")
        if (digest and digest != live["sources"][kit]
                or any(facts.get(k) != v for k, v in brand["config"].items())
                or brand["has_logo"] is not None and brand["has_logo"] != bool(facts["media"])
                or logo and [logo] != facts["media"]):
            raise HTTPException(422, "成片制作时的品牌配置或标志与已授权版本不符")
        if not digest:
            _warn(source, "历史任务没有完整品牌版本记录，请核对片尾、标志和授权范围")
    elif source["has_brand"]:
        _warn(source, "所选品牌未与本单品牌许可直接绑定，请人工核实原稿授权")


def _clean(text):
    return "".join(unicodedata.normalize("NFKC", text or "").split())


def _offer(source, live, now):
    draft = Draft.model_validate(live["draft"])
    fields = live["facts"]
    amount = fields["price_cny"]
    if source["has_card"] and (not amount or draft.path == "story" and not draft.price_card):
        raise HTTPException(422, "确认方案未允许价格卡，请改选原片或重新确认价格方案")
    body = source.get("body_offer") or {}
    if body.get("status") not in ("verified", "derived"):
        _warn(source, "正文标价及引导缺少完整证据，须对照确认稿人工核实")
    card = source.get("card") or {}
    lines = [card.get("name")]
    brand = source.get("brand") or {}
    config = brand.get("config", {})
    if config.get("end_card"):
        # The renderer falls back to the kit name only when there is no logo.
        lines.append(config.get("slogan") or (config.get("name") if brand.get("has_logo") is False else ""))
    lines.extend(p.get(k) for p in card.get("points", []) for k in ("key", "text"))
    for shot in source.get("shots", []):
        if shot.get("source_status", {}).get("audio") == "verified":
            lines.append(shot.get("narration"))
    offers = [("正文", x) for x in source.get("body_offers") or [body]]
    for label, offer in [*offers, ("价格卡", card)]:
        price, cta, note = (_clean(offer.get(key)) for key in ("price", "cta", "note"))
        if price:
            match = re.fullmatch(r"¥?([0-9]{1,12}(?:\.[0-9]{1,2})?)元?", price)
            if not amount or not match or Decimal(match[1]) != Decimal(amount):
                raise HTTPException(422, label + "金额与工单确认价格不一致")
        elif label == "价格卡" and source["has_card"]:
            _warn(source, "历史价格卡缺少金额记录，请人工逐项核对")
        expected = _clean(live["effective_cta"])
        if draft.mode == "commerce":
            cta = cta.removesuffix("↓")
        if cta and cta != expected:
            raise HTTPException(422, label + "行动引导与已确认简报不一致")
        if note and note != _clean(draft.conditions):
            if re.search(r"限(?:时|量|购|每|\d)|仅限|满\d|起售|不含|截止|有效期|会员|[0-9]+[年月日]", note):
                raise HTTPException(422, label + "活动条件与已确认简报不一致")
            _warn(source, label + "备注与确认稿限制请逐项对照核实")
        lines.extend([note, cta])
    lines.extend(source.get("body_lines", []))
    missing = []
    today = now.astimezone(ZoneInfo(fields["timezone"])).date().isoformat()
    brief_plan._copy_checks(draft, fields, today, missing, rendered=lines)
    if missing:
        raise HTTPException(422, "成片文字与确认方案冲突：" + missing[0])


def validate(plan, live, now, *, grant_id=""):
    """Recomputed at preview, at confirmation and under the final workspace lock."""
    source, draft = plan.snapshot, live["draft"]
    if not grant_id and draft["path"] == "story":
        grant_id = next(g["id"] for g in live["scope"] if g["kind"] == "manual"
                        and g["source_id"] == source["job_id"] and "production" in g["effective"])
    grant_id = grant_id or draft["existing_grant_id"]
    grant = next(g for g in live["scope"] if g["id"] == grant_id)
    if grant["source_id"].startswith("web-") and grant["source_id"] != source["job_id"]:
        raise HTTPException(422, "许可已指定带货任务，请从对应作业转入或另行登记独立成片许可")
    if footage.has_binding(live["workspace_id"], live["order_id"], grant_id):
        if not any(m["kind"] == "clip" and m["grant_id"] == grant_id and m["media_id"] == plan.hashes["final"]
                   for m in live["media"]):
            raise HTTPException(409, "本许可已绑定另一份实拍或原件不可核验，请另行登记成片许可")
    if source["job_id"]:
        _catalog_versions(plan, live)
        _offer(source, live, now)
    else:
        _warn(source, "独立 MP4 无结构化价格及引导记录，请对照已确认简报核实实际画面")
