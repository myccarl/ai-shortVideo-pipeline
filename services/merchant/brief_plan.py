"""Pure planning for local briefs. No model call, e-commerce job, or media generation."""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal
from zoneinfo import ZoneInfo

from pipeline.ecommerce_video.compliance import find_violations
from pipeline.ecommerce_video.guidance import action_text, shopping_prompt
from services.merchant.brief_contracts import Draft, Shot

# “一块排骨” describes a portion. “一块钱” and “只要 19.9” name a price.
_AMOUNT = re.compile(
    r"(?:¥|(?:售价|原价|价格|到手价|特价|活动价|店内价|到店价|会员价|折后价|券后价|现价|每份|每杯|只要|仅售)[:为]?¥?)(\d+(?:\.\d+)?)(?![\d.]|秒|分钟|小时|天|毫升|克|斤)"
    r"|(\d+(?:\.\d+)?)(?:元|块钱|块(?=[每/，。,！!]|$))"
)
_OFFER = re.compile(r"打折|优惠|特价|原价|立减|限时|促销|直降|折扣|半价|满.{1,6}减|买.{1,5}送|[0-9一二三四五六七八九]折")
_NUM = r"[0-9.零一二两三四五六七八九十百千万]+"
_PROMISE = re.compile(rf"买{_NUM}送{_NUM}|满{_NUM}减{_NUM}|{_NUM}折|半价|(?:立减|直降){_NUM}")
_OUTREACH = re.compile(r"欢迎(?:到店|进店|光临)|到店(?:品尝|试试|购买|领取)|快来|赶快|关注我|点击|扫码|下单|私信")
_MONEY_WORDS = re.compile(r"[零一二两三四五六七八九十百千万]+(?:块钱|元|块(?=[每/，。,！!]|$))|免费|免单|[¥￥]")


def references(draft: Draft) -> set[str]:
    return {draft.voice_grant_id, draft.existing_grant_id, *(s.grant_id for s in draft.shots),
            *(c.grant_id for c in draft.claims)} - {""}


def _copy_checks(draft, fields, today, missing, *, rendered=None):
    # Only copy intended for the audience; permissions, evidence and the client's
    # internal comments are never part of a caption, CTA or offer.
    content = [draft.product, draft.cta, draft.unit, draft.conditions, *(c.text for c in draft.claims)]
    for shot in draft.shots:
        content.extend([shot.visual, shot.narration, shot.caption])

    def normalize(t):
        return "".join(unicodedata.normalize("NFKC", t).split())

    lines = [normalize(t) for t in (content if rendered is None else rendered) if t]
    promises = {term for c in draft.claims if c.evidence or c.grant_id
                for term in _PROMISE.findall(normalize(c.text))}
    price = fields["price_cny"]
    start, end = fields["promo_start"], fields["promo_end"]
    if price:
        if not draft.price_type or not draft.unit or not draft.conditions:
            missing.append("补齐价格类型、计价单位和适用限制（没有限制请填无）")
    elif draft.price_card or draft.price_type or draft.unit:
        missing.append("工单未提供价格，请关闭价格卡并清空价格资料")
    if draft.price_type == "promo" and not (start and end):
        missing.append("活动价须在工单填写完整活动起止日期")
    if end and end < today:
        missing.append("工单活动已结束，请核对日期和价格")
    if draft.mode == "none" and (draft.cta or any(_OUTREACH.search(t) for t in lines)):
        missing.append("无引导模式请移除行动引导")
    if draft.mode != "commerce" and any(shopping_prompt(t) for t in lines):
        missing.append("非电商模式请移除购物车、下单引导或箭头")
    for t in lines:
        amounts = [a or b for a, b in _AMOUNT.findall(t)]
        if not price and (amounts or _MONEY_WORDS.search(t)):
            missing.append("工单未提供价格，文案不能标价或承诺免费")
        if price and _MONEY_WORDS.search(_AMOUNT.sub("", t)):
            missing.append("请按工单使用明确的数字金额，不承诺免费或使用模糊价格")
        if price and any(Decimal(x) != Decimal(price) for x in amounts):
            missing.append("文案金额与工单售价不一致")
        # Excluding a promotion is not a promise to offer one.
        advertised = re.sub(r"不(?:参与|参加|叠加|享受|与)(?:其他|其它|任何)?(?:优惠|折扣|促销)", "", t)
        if _OFFER.search(advertised) and not (draft.price_type == "promo" and start and end and price):
            missing.append("优惠文案须有活动价格和日期依据")
        if set(_PROMISE.findall(t)) - promises:
            missing.append("折扣或赠送承诺须单列为有依据的卖点")
        if hits := find_violations(t):
            missing.append("请核对宣传用语：" + "、".join(hits))


def _shot_checks(i: int, s: Shot, media, allowed, missing, warnings):
    label = f"第{i}镜"
    if not s.visual or not s.duration_ms:
        missing.append(label + "请填写画面与时长")
    if not s.verified:
        missing.append(label + "请核对形状、分量、商标及环境")
    item = media.get((s.grant_id, s.media_id))
    kind = "clip" if s.source == "clip" else "image"
    if not s.source or not item or item["kind"] != kind or s.grant_id not in allowed:
        missing.append(label + "请选用本单已授权且仍可用的素材")
        return
    if s.source == "ai":
        warnings.append(label + "为计划 AI 补景，尚未生成，需另行核对外送许可和报价")
    if s.source != "clip":
        if s.trim_start_ms or s.trim_end_ms or s.keep_audio or s.shortage != "reject":
            missing.append(label + "图片不能设置视频裁剪、补帧或环境音")
        return
    if item["width"] * 16 != item["height"] * 9 and not s.framing:
        missing.append(label + "请明确竖屏适配方式")
    if s.keep_audio and not item["has_audio"]:
        missing.append(label + "实拍没有可保留的音轨")
    take = s.trim_end_ms - s.trim_start_ms
    if not 0 <= s.trim_start_ms < s.trim_end_ms <= item["duration_ms"]:
        missing.append(label + "裁剪区间超出实拍时长或为空")
    elif take > s.duration_ms:
        missing.append(label + "请缩短裁剪区间或增加计划时长")
    elif take < s.duration_ms:
        if s.shortage != "freeze":
            missing.append(label + "片段不足，请重选、缩短时长或明确允许末帧定格")
        else:
            warnings.append(f"{label}末帧定格 {s.duration_ms - take} 毫秒，环境音不拉长")


def assess(d: Draft, order: dict, items: list[dict], now) -> dict:
    """Compute activation requirements and an integer-ms timeline without changing user input."""
    fields = order["fields"]
    missing = list(order["missing"])
    warnings = []
    allowed = {g["id"]: g for g in order["grants"] if g["selected"] and "production" in g["effective"]}
    by_key = {(m["grant_id"], m["media_id"]): m for m in items}
    today = now.astimezone(ZoneInfo(fields["timezone"])).date().isoformat()
    _copy_checks(d, fields, today, missing)
    for n, claim in enumerate(d.claims, 1):
        if not claim.text or not (claim.evidence or claim.grant_id):
            missing.append(f"卖点{n}需绑定店主确认的文字或已授权素材")
        if claim.grant_id and claim.grant_id not in allowed:
            missing.append(f"卖点{n}的素材依据已失效")
    try:
        cta = action_text(d.mode, d.cta)
    except ValueError:
        cta = ""  # An invalid prompt is already listed above; never show a shopping fallback.
    existing = d.path == "existing"
    unverified = False
    if existing:
        if d.product and d.product != fields["product"]:
            missing.append("已有成片的单品与工单不一致，请重新核对来源")
        main = d.existing_duration_ms
        if not main:
            missing.append("补录已有成片时长")
        grant = allowed.get(d.existing_grant_id)
        unverified = not (main and grant and grant["kind"] == "manual" and d.existing_ref and d.existing_verified)
        if (grant and grant["source_id"].startswith("web-") and d.existing_ref.startswith("web-")
                and grant["source_id"] != d.existing_ref):
            missing.append("成片编号与所选许可登记的带货任务不一致")
        if unverified:
            missing.append("成片来源未核实，请核对成片编号、台账授权和事实")
            warnings.append("来源未核实，仅保存补录信息，不得视为已确认成片")
        if (d.voice_mode or d.voice_grant_id or d.price_card or d.tail_ms or any(
                s != Shot(duration_ms=s.duration_ms) for s in d.shots)):
            missing.append("已有成片仅补录事实和来源，请移除额外镜头、配音及尾段")
    else:
        main = sum(s.duration_ms for s in d.shots)
        if d.existing_ref or d.existing_verified or d.existing_duration_ms or d.existing_grant_id:
            missing.append("三镜脚本不能同时补录已有成片")
        if not d.product or not d.audience or not d.moment:
            missing.append("补齐主推内容、目标顾客和最想拍的一幕")
        if len(d.shots) != 3:
            missing.append("请填写完整三镜")
        for i, shot in enumerate(d.shots, 1):
            _shot_checks(i, shot, by_key, allowed, missing, warnings)
        if not d.voice_mode:
            missing.append("请选择纯画面加屏幕字、补录人声或已授权配音")
        elif d.voice_mode == "visual":
            if any(s.narration or not s.caption for s in d.shots):
                missing.append("纯画面请清空口播并逐镜填写屏幕字")
        elif not any(s.narration for s in d.shots):
            missing.append("有声方案请填写口播")
        if d.voice_mode == "provided":
            if allowed.get(d.voice_grant_id, {}).get("kind") != "manual":
                missing.append("请选择已授权的配音台账")
        elif d.voice_grant_id:
            missing.append("本配音方式不使用配音台账")
        if d.voice_mode == "record":
            warnings.append("人声待补录，计划不会自动购买配音")
    card = d.card_ms if d.price_card and fields["price_cny"] and not existing else 0
    if d.price_card and not d.card_ms:
        missing.append("请填写价格卡时长")
    if not d.price_card and (d.card_ms or d.transition_ms):
        missing.append("关闭价格卡时请清空卡片和交叠时长")
    overlap = d.transition_ms if card else 0
    if overlap and (overlap >= card or not d.shots or overlap >= d.shots[-1].duration_ms):
        missing.append("转场交叠应短于价格卡和末镜")
        overlap = 0
    tail = 0 if existing else d.tail_ms
    total = main + card - overlap + tail
    limit = fields["seconds"] * 1000 if fields["seconds"] is not None else None
    over = max(0, total - limit) if limit is not None else 0
    if over:
        missing.append("超过约定时长，请减文案并调整镜头、移除可选片尾或重新约定时长")
    return dict(unverified=unverified, missing=list(dict.fromkeys(missing)), warnings=warnings, effective_cta=cta,
                timeline=dict(main_ms=main, card_ms=card, transition_ms=overlap, tail_ms=tail,
                              total_ms=total, limit_ms=limit, over_ms=over))
