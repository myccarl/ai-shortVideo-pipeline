"""Match actual production evidence to the scope and copy approved in a merchant brief."""
from __future__ import annotations

import re
import unicodedata
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from services.merchant import brief_plan, catalog, footage
from services.merchant.brief_contracts import Draft


def _warn(source, message):
    if message not in source["warnings"]:
        source["warnings"].append(message)


def catalog_dependencies(source):
    """Use the selected rendition, never a brand applied only to its sibling."""
    return {(kind, key) for kind, key in (
        ("product", source.get("product_id")),
        ("brand", (source.get("brand") or {}).get("kit_id")),
    ) if key}


def permission_ids(live, *, job_id="", grant_id="", source=None):
    """The production gate uses the whole order. A frozen version uses its own dependencies."""
    draft = Draft.model_validate(live["draft"])
    required = brief_plan.references(draft.model_copy(update={"existing_grant_id": ""}))
    required.update(footage.film_grants(live, grant_id=grant_id, job_id=job_id))
    actual = catalog_dependencies(source or {})
    for g in live["scope"]:
        if ((g["kind"], g["source_id"]) in actual
                or (g["kind"] == "product" and g["source_id"] == live["facts"]["product_id"])
                or (g["kind"] == "brand" and g["source_id"] == live["opening_profile"]["brand_id"])):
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
    _check_titles(source, live, evidence(product)["title"] if product in keys else None)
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


def _title_key(text):
    return _clean(text).casefold().strip("。.!?,:;、~…‘’“”「」『』\"'")


def _names_product(text, actual):
    # Require a standalone name or an affirmative introduction, never an
    # arbitrary substring in a comparison, qualification or negated sentence.
    name = _title_key(text)
    if name == actual:
        return True
    intro = re.match(r"^(?:今天|今日|这次|本期)?(?:给大家|给你|为您)?"
                     r"(?:推荐|主推|主打|介绍|带来|这款是|这是)(?:的?是)?(?:一款|这款)?[:,]?", name)
    return bool(intro and _title_key(name[intro.end():]) == actual)


def _check_titles(source, live, catalog_title):
    order, brief = live["facts"]["product"], live["draft"].get("product", "")
    source.update(order_title=order, brief_title=brief, catalog_title=catalog_title)
    job = source.get("title") if source.get("title") != source.get("job_id") else ""
    production = source.get("production_title")
    names = [("工单", order), ("简报", brief), ("授权商品", catalog_title),
             ("作业", job), ("制作输入", production), ("价格卡", (source.get("card") or {}).get("name"))]
    approved = {_title_key(n) for n in (order, brief, catalog_title) if _title_key(n)}
    if not production:
        _warn(source, "缺少制作商品标题，请核实成片中的商品与工单一致")
    if len({_clean(n).casefold() for _, n in names if n}) < 2:
        return
    summary = "、".join(f"{key}「{n}」" for key, n in names if n and (key != "作业" or n != production))
    actual = _title_key(production or job)
    # Allow marketing copy, shorter names and aliases explicitly approved in
    # the brief. A different title repeated on screen AND in verified speech
    # needs an amended brief, even when the photos share the same catalog ID.
    if actual and not any(actual in name or name in actual for name in approved):
        rows = [r for r in source.get("body_texts", []) if r["status"] == "verified"]
        displayed = any(_names_product(r.get(k), actual) for r in rows for k in ("title", "sticker"))
        spoken = any(_names_product(r.get("narration"), actual) for r in rows)
        if displayed and spoken:
            raise HTTPException(422, f"商品不符，{summary}。画面和口播均为「{production or job}」，"
                                "请改选成片，若为同品别名请在简报中注明并重新确认")
    _warn(source, f"商品名称有差异，{summary}，请核实为同一商品")


_WEEKEND = r"周末|周六日|双休|星期[六日天]|周[六日天]"
_WEEKDAY = r"工作日|平日|周[一二三四五]|星期[一二三四五]"
_EVERY_DAY = r"全周|整周|每天(?:可用|通用)|天天(?:可用|通用)|不限日期|不限时段|周一至周日|周一到周日"
_CONDITION = re.compile(r"限(?:时|量|购|每|\d)|仅限(?!本机|内部审看|内部试用)|满\d|起售|不含|截止|有效期|会员|[0-9]+[年月日]")
_NEGATIVE = r"(?:不支持|不适用|不允许|不可以|不可|不能|不含|禁止|无法|不提供|不接受|不参与|无效|除外)"
_DENIED_AFTER = re.compile(r"(?:不适用|不可用|无法使用|不能用|不能使用|不可以用|不参与|无效|除外|"
                           r"(?:不支持|不可|不允许|禁止|不能|不可以)$)")
_DAYS = re.compile(rf"(?P<weekend>{_WEEKEND})|(?P<weekday>{_WEEKDAY})")
_MODES = re.compile(r"(?P<delivery>外卖(?:配送|外送)?|配送|外送)|(?P<dine>堂食)|"
                    r"(?P<store>到店|店内)|(?P<take>自提|打包|外带)")


def _polarity(clause, pattern):
    positive, negative = set(), set()
    for m in pattern.finditer(clause):
        before, after = clause[:m.start()], clause[m.end():]
        denied = re.search(_NEGATIVE + "$", before) or _DENIED_AFTER.match(after)
        (negative if denied else positive).add(m.lastgroup)
    return positive, negative


def _scopes(text):
    """Preserve the applicable day of a restriction such as 周末不可堂食."""
    for clause in re.split(r"[,。;!?]", text):
        days, off_days = _polarity(clause, _DAYS)
        modes, denied = _polarity(clause, _MODES)
        if re.search(_EVERY_DAY, clause):
            days = {"weekday", "weekend"}
        if modes or denied:
            # In “周末不可堂食” the denial modifies the channel, not 周末.
            days, off_days = days | off_days, set()
        if days or off_days or modes or denied:
            yield days, off_days, modes, denied


def _has_exclusion(text):
    # “不含添加糖” and “周末不可错过” do not exclude a day or a sales channel.
    return bool(re.search(_NEGATIVE, text) and any(off or blocked for _, off, _, blocked in _scopes(text)))


def _contradicts(text, terms):
    approved = list(_scopes(terms))
    allowed_days = set().union(*(days for days, _, modes, denied in approved if modes or not denied))
    blocked_days = set().union(*(off for _, off, _, _ in approved))
    for days, off_days, modes, denied in _scopes(text):
        if off_days & allowed_days:
            return True
        if modes or not denied:
            if days & blocked_days or allowed_days and days - allowed_days:
                return True
        allowed, excluded = set(), set()
        for scope, _, channels, blocked in approved:
            if not scope or not days or days & scope:
                allowed.update(channels)
                excluded.update(blocked)
        if denied & allowed or modes & excluded:
            return True
        # 到店自提 is compatible. 堂食 and 自提 are different modes.
        for a, b in (({"store", "dine"}, {"delivery"}), ({"dine"}, {"take"})):
            if (allowed & a and not allowed & b and modes & b
                    or allowed & b and not allowed & a and modes & a):
                return True
    return False


def _restriction(text, terms, *, note, priced):
    """Reject contrary terms. Other wording still needs a line-specific review."""
    if not text or text == terms:
        return ""
    explicit = note or priced or re.search(r"仅|限|专享|可用|通用|适用|有效|会员", text) or _has_exclusion(text)
    if not explicit:
        return ""
    # A matching first clause must not excuse a second, unapproved limitation.
    if _CONDITION.search(text.replace(terms, "")) and text.replace("仅限", "仅") not in terms.replace("仅限", "仅"):
        return "活动条件与已确认简报不一致"
    if _contradicts(text, terms):
        return "适用条件与已确认简报不一致"
    return ""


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
    rows = source.get("body_texts") or []
    voice_shots = [r["shot_id"] for r in rows if r.get("has_voice")]
    if draft.voice_mode == "visual" and voice_shots:
        _warn(source, "简报为纯画面，合成记录显示" + "、".join(voice_shots) + "有配音，请核对成片和配音许可")
    elif draft.voice_mode == "visual" and source.get("has_audio"):
        _warn(source, "简报为纯画面，成片有音轨但没有可核实的配音记录，请核实是否包含旁白")
    elif draft.voice_mode in ("provided", "record") and source.get("has_audio") is False:
        _warn(source, "简报要求人声，所选成片没有音轨，请核对配音方案")
    terms = _clean(draft.conditions)
    lines, errors, evidence = [], [], []

    def inspect(origin, raw, status, sid="", *, price="", note="", cta=False):
        if not raw:
            return
        # Keep the note separate for copy checks. Joining two adjacent
        # amounts and stripping spaces would invent a third number.
        lines.append(note if price else raw)
        text = _clean(raw)
        label = f"{sid} {origin}「{raw}」".strip()
        if cta:
            action = text.removesuffix("↓") if draft.mode == "commerce" else text
            if action and action != _clean(live["effective_cta"]):
                errors.append(label + "与已确认简报的行动引导不一致")
        amounts, units, partial = brief_plan.scan_prices(text)
        if price:
            match = re.fullmatch(r"¥?([0-9]{1,12}(?:\.[0-9]{1,2})?)元?", _clean(price))
            if not match:
                errors.append(label + "缺少可核验的数字金额")
            else:
                # The price field can be bare digits. Check every other
                # amount in the note separately, even if they are identical.
                amounts = [*brief_plan.price_mentions(_clean(note))[0], match[1]]
        issue = brief_plan.price_issue(text, amount, draft.unit, amounts, units)
        clause = _clean(note) if price else text
        restriction = _restriction(clause, terms, note=bool(note), priced=bool(amounts))
        if issue or restriction:
            errors.append(label + "，" + "，".join(filter(None, (issue, restriction))))
            return
        uncertain = partial or clause != terms and (
            note or re.search(r"专享|可用|通用|适用|有效|不限|仅限", clause)
            or _has_exclusion(clause))
        if amounts or uncertain:
            incomplete = not units or not brief_plan.price_unit(draft.unit) or (terms != "无" and terms not in text)
            review = bool(uncertain or incomplete or status != "verified")
            warning = label + "请逐项核实金额、计价单位和适用条件" if review else ""
            evidence.append(dict(shot_id=sid, origin=origin, text=raw, amounts=amounts, status=status,
                                 comparison="review" if review else "matched", warning=warning))
            if warning:
                _warn(source, warning)

    def offer(label, item, status, sid=""):
        price, note = item.get("price", ""), item.get("note", "")
        inspect(label + "标价", f"{note} {price}".strip(), status, sid, price=price, note=note)
        inspect(label + "引导", item.get("cta"), status, sid, cta=True)

    for row in rows:
        sid, status = row["shot_id"], row["status"]
        for key, origin in (("title", "正文标题"), ("sticker", "正文贴字"), ("narration", "口播"), ("subtitle", "字幕")):
            inspect(origin, row.get(key), status, sid)
        offer("正文", row, status, sid)
    if not rows:
        # Older snapshots lacked independent copy receipts. Do not upgrade
        # script-only narration or unverified tracks into spoken evidence.
        for item in source.get("body_offers") or [body]:
            offer("正文", item, item.get("status", "unknown"))
        for raw in source.get("body_lines", []):
            inspect("正文", raw, body.get("status", "unknown"))
        for shot in source.get("shots", []):
            if shot.get("source_status", {}).get("audio") == "verified":
                inspect("口播", shot.get("narration"), "verified", shot.get("shot_id", ""))
    if source["has_card"]:
        status = source.get("card_status", "unknown")
        if not card.get("price"):
            _warn(source, "历史价格卡缺少金额记录，请人工逐项核对")
        offer("价格卡", card, status)
        inspect("价格卡商品名", card.get("name"), status)
        for i, point in enumerate(card.get("points", []), 1):
            for key in ("key", "text"):
                inspect(f"价格卡卖点{i}", point.get(key), status)
    brand = source.get("brand") or {}
    config = brand.get("config", {})
    if config.get("end_card"):
        # The renderer falls back to the kit name only when there is no logo.
        slogan = config.get("slogan") or (config.get("name") if brand.get("has_logo") is False else "")
        inspect("品牌片尾", slogan, "verified" if brand.get("render_digest") else "derived")
    if errors:
        raise HTTPException(422, "成片文字与确认方案冲突，" + "。".join(errors))
    source["price_evidence"] = evidence
    missing = []
    today = now.astimezone(ZoneInfo(fields["timezone"])).date().isoformat()
    brief_plan._copy_checks(draft, fields, today, missing, rendered=lines)
    if missing:
        raise HTTPException(422, "成片文字与确认方案冲突：" + missing[0])


def validate(plan, live, now, *, grant_id=""):
    """Recomputed at preview, at confirmation and under the final workspace lock."""
    source = plan.snapshot
    grants = footage.film_grants(live, grant_id=grant_id, job_id=source["job_id"])
    if not grants:
        raise HTTPException(409, "未找到对应的制作许可，请核对简报")
    for gid in grants:
        grant = next(g for g in live["scope"] if g["id"] == gid)
        if grant["source_id"].startswith("web-") and grant["source_id"] != source["job_id"]:
            raise HTTPException(422, "许可已指定带货任务，请从对应作业转入或另行登记独立成片许可")
        bound = live.get("clip_bindings", {}).get(gid)
        if bound is not None and bound != plan.hashes["final"]:
            raise HTTPException(409, "本许可已绑定另一份实拍，请核对原件或另行登记成片许可")
        if bound is not None or footage.has_binding(live["workspace_id"], live["order_id"], gid):
            if not any(m["kind"] == "clip" and m["grant_id"] == gid and m["media_id"] == plan.hashes["final"]
                       for m in live["media"]):
                raise HTTPException(409, "本许可已绑定另一份实拍或原件不可核验，请另行登记成片许可")
    if source["job_id"]:
        _catalog_versions(plan, live)
        _offer(source, live, now)
    else:
        _warn(source, "独立 MP4 无结构化价格及引导记录，请对照已确认简报核实实际画面")
