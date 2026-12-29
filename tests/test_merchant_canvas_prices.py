"""Cross-check rendered facts independently of availability of individual tracks."""
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from services.merchant import canvas_checks, canvas_source
from services.merchant.contracts import OrderFields
from tests.test_merchant import FIELDS


def _live(price="19.90", *, conditions="仅限周末到店堂食", unit="杯"):
    draft = dict(product="桂花拿铁", voice_mode="visual")
    if price:
        draft.update(price_card=True, price_type="regular", unit=unit, conditions=conditions)
    return dict(facts=OrderFields(**dict(FIELDS, price_cny=price)).model_dump(), draft=draft, effective_cta="")


def _source(**labels):
    return dict(warnings=[], has_card=False, shots=[], body_offer={"status": "verified"},
                body_texts=[dict(shot_id="S2", status="verified", **labels)])


def _check(source, live):
    canvas_checks._offer(source, live, datetime.now(timezone.utc))


@pytest.mark.parametrize("raw", [
    "一块排骨", "放入2块排骨", "每杯500ml", "每杯 500 毫升", "每杯 0.5 L", "每盒500ＭＬ",
    "每袋1.2kg", "每箱 30 KG", "每盒 200g", "每份 300 克", "每杯 65°C", "每份95℃",
    "只要3分钟", "只要 20 秒", "每杯 30 s", "每份3块豆腐", "每箱24瓶", "每袋 12 个",
])
def test_portion_capacity_weight_temperature_and_time_are_not_prices(raw):
    for price in ("", "19.90"):
        source = _source(sticker=raw)
        _check(source, _live(price))
        assert not source["price_evidence"]


@pytest.mark.parametrize("raw", [
    "39块一杯", "三十九块一杯", "39块钱一杯", "每杯 39.90", "团购价39.9", "先付19.90元，再付39块",
    "只要19.90元，外卖价19.91", "每杯500ml，售价 39 元", "每箱19.90元", "19.90元/箱", "19块9一箱",
    "19.9 一箱", "19.90 元每份", "仅限会员", "会员专享", "全周通用", "仅工作日外卖可用", "周末仅限外卖",
    "仅限周末到店堂食，会员专享", "每箱团购价19.90", "19块8一杯", "团购价19.90、39.90",
])
def test_every_conflict_names_the_origin_and_preserves_the_line(raw):
    with pytest.raises(HTTPException) as exc:
        _check(_source(sticker=raw), _live())
    assert exc.value.status_code == 422
    assert "S2" in exc.value.detail and "正文贴字" in exc.value.detail and raw in exc.value.detail


@pytest.mark.parametrize("field", ["sticker", "title", "subtitle", "narration"])
def test_missing_clock_does_not_hide_verified_price(field):
    source = _source(**{field: "39块一杯"})
    with pytest.raises(HTTPException) as exc:
        _check(source, _live(""))
    assert exc.value.status_code == 422 and "工单未提供价格" in exc.value.detail


def test_rejected_preview_reports_all_shots_without_choosing_the_last_price():
    source = _source(title="团购价39.9")
    source["body_texts"].append(dict(shot_id="S3", status="verified", note="仅工作日外卖可用", price="19.90"))
    with pytest.raises(HTTPException) as exc:
        _check(source, _live())
    assert all(s in exc.value.detail for s in ("S2", "团购价39.9", "S3", "仅工作日外卖可用 19.90"))


def test_amounts_are_itemised_separately_from_render_records_and_warning_replay_is_stable():
    source = _source(title="每杯19.90元，19.9块一杯", narration="每杯 19.90 元", has_voice=True)
    source["body_texts"].append(dict(shot_id="S3", status="verified", note="店内价", price="19.90"))
    for _ in range(2):
        _check(source, _live(conditions="无"))
    a, b, c = source["price_evidence"]
    assert a["amounts"] == ["19.90", "19.9"] and a["comparison"] == "matched"
    assert b["shot_id"] == "S2" and b["origin"] == "口播" and b["text"] == "每杯 19.90 元"
    assert c["shot_id"] == "S3" and c["status"] == "verified" and c["comparison"] == "review"
    assert source["warnings"].count(c["warning"]) == 1
    assert len([w for w in source["warnings"] if "纯画面" in w and "S2" in w]) == 1


def test_spoken_fraction_includes_its_unit_and_missing_terms_require_review():
    source = _source(narration="19块9一杯", title="每杯 19.90 元")
    _check(source, _live())
    first, second = source["price_evidence"]
    assert first["amounts"] == ["19.90"] and second["amounts"] == ["19.9"]
    assert all(row["comparison"] == "review" for row in (first, second))
    assert all(row["warning"] in source["warnings"] for row in (first, second))


def test_do_not_assume_old_script_text_was_spoken():
    manifest = dict(script=dict(hook_title="咖啡", shots=[dict(type="hero", narration="39块一杯")]))
    source = dict(has_card=False, warnings=[], **canvas_source._body_copy([], manifest))
    _check(source, _live(""))
    assert source["body_texts"][0]["narration"] is None
    assert not source["price_evidence"] and all("纯画面" not in w for w in source["warnings"])
    source["has_audio"] = True
    _check(source, _live(""))
    assert any("有音轨但没有可核实的配音记录" in w for w in source["warnings"])


def test_note_and_amount_never_form_an_invented_number():
    source = _source(note="每杯19.90", price="19.90")
    _check(source, _live())
    assert source["price_evidence"][0]["amounts"] == ["19.90", "19.90"]


@pytest.mark.parametrize("title", ["桂花拿铁·新鲜现做", "拿铁", "秋日特饮"])
def test_approved_alias_or_marketing_title_needs_review_even_with_catalog_digest(title):
    live = _live("")
    if title == "秋日特饮":
        live["draft"]["product"] = title
    source = dict(_source(title=title, narration=title), production_title=title, title=title)
    canvas_checks._check_titles(source, live, "桂花拿铁")
    assert source["order_title"] == source["catalog_title"] == "桂花拿铁"
    assert any("商品名称" in warning and title in warning for warning in source["warnings"])


def test_wrong_production_title_cannot_be_hidden_by_editing_the_job_title():
    source = dict(_source(title="奶油蛋糕", narration="奶油蛋糕"), production_title="奶油蛋糕", title="桂花拿铁")
    with pytest.raises(HTTPException) as exc:
        canvas_checks._check_titles(source, _live(""), "桂花拿铁")
    assert exc.value.status_code == 422 and "奶油蛋糕" in exc.value.detail and "桂花拿铁" in exc.value.detail


@pytest.mark.parametrize("line", [
    "一杯只要39块哦", "一杯只需39块呀", "每杯19.9元，大杯39块起", "每杯19块9啦，大杯39块起售",
    "一杯只要39块就能喝", "每杯19.9元，大杯39块也能喝到",
    "每箱只需19.90元", "一箱仅需19块9哦", "每箱24罐，每箱只要19.90元", "每箱24罐，售价39元",
])
def test_spoken_suffixes_and_intervening_words_preserve_all_prices(line):
    for price in ("", "19.90"):
        with pytest.raises(HTTPException) as exc:
            _check(_source(narration=line, subtitle=line), _live(price, conditions="无"))
        assert exc.value.status_code == 422 and line in exc.value.detail
        assert "S2 口播" in exc.value.detail and "S2 字幕" in exc.value.detail


@pytest.mark.parametrize("pack", ["每箱24罐", "每箱24瓶", "每盒12枚", "每箱6组", "每组2袋", "每份3块豆腐", "一块起司"])
def test_quantity_does_not_hide_price_in_the_same_sentence(pack):
    source = _source(sticker=pack)
    _check(source, _live(""))
    assert not source["price_evidence"]
    source = _source(sticker=pack + "，每杯只需19块9哦")
    _check(source, _live(conditions="无"))
    row, = source["price_evidence"]
    assert row["comparison"] == "matched" and row["amounts"] == ["19.9"]


@pytest.mark.parametrize("line", [
    "每杯19.9元，大杯39", "每杯19.9元，另有19块9", "每杯19.9元，只要39块多", "每杯19.9元，大杯39块多",
])
def test_incomplete_quote_cannot_inherit_a_match_from_another_quote(line):
    source = _source(title=line)
    _check(source, _live(conditions="无"))
    row, = source["price_evidence"]
    assert row["comparison"] == "review" and row["warning"] in source["warnings"]


@pytest.mark.parametrize("line", ["奶油蛋糕。", "「奶油蛋糕」！", "今天推荐奶油蛋糕", "今日主推的是奶油蛋糕！"])
def test_an_affirmative_name_is_not_changed_by_punctuation(line):
    source = dict(_source(title="奶油蛋糕", narration=line), production_title="奶油蛋糕")
    live = _live("")
    with pytest.raises(HTTPException) as exc:
        canvas_checks._check_titles(source, live, "桂花拿铁")
    assert exc.value.status_code == 422 and "商品不符" in exc.value.detail
    live["draft"]["product"] = "奶油蛋糕"
    canvas_checks._check_titles(source, live, "桂花拿铁")
    assert any("商品名称" in w for w in source["warnings"])


@pytest.mark.parametrize("line", ["不推荐奶油蛋糕", "今天推荐奶油蛋糕吗？看你喜欢", "和奶油蛋糕很搭", "奶油蛋糕味拿铁"])
def test_comparison_and_incidental_mentions_still_require_a_review(line):
    source = dict(_source(title="奶油蛋糕", narration=line), production_title="奶油蛋糕")
    canvas_checks._check_titles(source, _live(""), "桂花拿铁")
    assert any("商品名称" in w for w in source["warnings"])


@pytest.mark.parametrize("terms,line", [
    ("仅限周末到店堂食", "周末不可堂食"), ("仅限周末到店堂食", "周末不支持堂食"),
    ("仅限周末，工作日不可用", "工作日可用"), ("工作日不可用", "工作日通用"),
    ("外卖不可用", "外卖可用"), ("周末堂食，工作日外卖", "工作日堂食可用"),
    ("工作日可用，周末禁止堂食", "周末堂食可用"), ("仅限周末堂食", "周末堂食不可用"),
])
def test_opposite_terms_are_rejected_even_when_the_brief_mentions_both_options(terms, line):
    with pytest.raises(HTTPException) as exc:
        _check(_source(sticker=line), _live(conditions=terms))
    assert exc.value.status_code == 422 and line in exc.value.detail and "条件" in exc.value.detail


@pytest.mark.parametrize("terms,line", [
    ("仅限周末到店堂食", "工作日不可用"), ("仅限周末到店堂食", "周末不支持外卖"),
    ("仅限周末到店堂食", "周末不支持外卖配送"),
    ("仅限周末到店堂食", "工作日禁止堂食"), ("周末可用，工作日不可用", "周末可用"),
    ("周末堂食，工作日外卖", "工作日外卖可用"), ("不支持外卖", "堂食可用"),
    ("周末可用，工作日不可用", "工作日不可用"), ("周末到店", "到店自提可用"),
])
def test_compatible_exclusions_and_different_days_are_not_a_contradiction(terms, line):
    _check(_source(sticker=line), _live(conditions=terms))


@pytest.mark.parametrize("line", ["不含添加糖", "周末不可错过", "到店不可错过"])
def test_ordinary_copy_does_not_exclude_a_day_or_channel(line):
    source = _source(sticker=line)
    _check(source, _live())
    assert not source["price_evidence"]
