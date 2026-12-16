"""Metrics import: platform export -> matched snapshots -> viral library."""
from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import BackgroundTasks, FastAPI
from openpyxl import Workbook
from sqlalchemy import select

import api.webhooks as webhooks
from db.models import VideoMetric, VideoRecord
from services.feedback import metrics_import
from services.feedback.export_parser import ExportFormatError, ExportRow, ParsedExport, parse_count, parse_export, parse_rate
from services.feedback.matcher import Candidate, match_row, normalize_title
from services.feedback.metrics_import import format_report, import_metrics_export, plan_import
from services.feedback.queries import latest_metric_ids
from services.generation.notifier import RecordingNotifier
from tests.test_web_api import _build_sqlite_session_factory

DOUYIN_HEADER = ["作品名称", "发布时间", "播放量", "完播率", "5s完播率", "点赞量", "评论量", "分享量", "收藏量", "粉丝增量"]


def _xlsx(rows: list[list], *, preamble: list[list] | None = None) -> bytes:
    wb = Workbook()
    ws = wb.active
    for r in (preamble or []) + rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── parsing ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [("1.2万", 12000), ("3,456", 3456), ("-", 0), ("", 0), (None, 0), (987, 987), ("2.5w", 25000), ("1亿", 100_000_000)],
)
def test_parse_count(raw, expected):
    assert parse_count(raw) == expected


@pytest.mark.parametrize("raw,expected", [("35.2%", 0.352), ("35.2", 0.352), (0.352, 0.352), ("-", None), ("", None)])
def test_parse_rate(raw, expected):
    assert parse_rate(raw) == expected


def test_parse_douyin_xlsx_with_title_line_and_odd_cells():
    data = _xlsx(
        [
            DOUYIN_HEADER,
            ["猫咪为什么怕黄瓜 #萌宠 #科普", datetime(2026, 12, 2, 20, 0), "1.2万", "35.2%", "60%", 800, 50, 30, 20, 12],
            ["第二条", "2026-12-03 09:30", 500, "-", "-", 5, 0, 0, 0, 0],
            ["合计", None, 12500, None, None, 805, 50, 30, 20, 12],
            [None, None, None, None, None, None, None, None, None, None],
        ],
        preamble=[["作品数据导出 2026-12-14"], []],
    )
    parsed = parse_export(data, "抖音作品数据.xlsx")
    assert parsed.platform == "douyin"
    assert [r.title for r in parsed.rows] == ["猫咪为什么怕黄瓜 #萌宠 #科普", "第二条"]
    first = parsed.rows[0]
    assert first.views == 12000 and first.completion_rate == 0.352 and first.likes == 800
    assert first.favorites == 20
    assert first.engagement_rate == round((800 + 50 + 30 + 20) / 12000, 4)  # derived when absent
    assert first.published_at == datetime(2026, 12, 2, 20, 0)
    assert parsed.rows[1].completion_rate is None
    assert parsed.rows[1].published_at == datetime(2026, 12, 3, 9, 30)
    # "5s完播率" must not be taken for "完播率"
    assert parsed.columns["completion_rate"] == "完播率"
    assert "5s完播率" in parsed.ignored_columns and "粉丝增量" in parsed.ignored_columns


def test_parse_gbk_csv_and_platform_guess():
    text = "视频描述,发表时间,播放,点赞,评论,转发\n周末去哪儿,2026/12/01,2300,40,3,8\n"
    parsed = parse_export(text.encode("gb18030"), "视频号数据.csv")
    assert parsed.platform == "shipinhao"
    assert parsed.rows[0].views == 2300 and parsed.rows[0].shares == 8
    assert "completion_rate" not in parsed.columns


def test_parse_rejects_files_without_title_or_views():
    with pytest.raises(ExportFormatError, match="表头"):
        parse_export(_xlsx([["日期", "粉丝数"], ["2026-12-01", 10]]), "x.xlsx")
    with pytest.raises(ExportFormatError, match=".xls"):
        parse_export(b"\xd0\xcf\x11\xe0", "old.xls")
    with pytest.raises(ExportFormatError):
        parse_export(b"not a zip", "broken.xlsx")


def test_explicit_platform_overrides_guess_and_is_validated():
    data = "标题,播放量\na,1\n".encode()
    assert parse_export(data, "x.csv", platform="xiaohongshu").platform == "xiaohongshu"
    with pytest.raises(ExportFormatError, match="未知平台"):
        parse_export(data, "x.csv", platform="weibo")


# ── matching ─────────────────────────────────────────────────────────────────

T0 = datetime(2026, 12, 1, 12, 0)
CANDS = [
    Candidate("AAA0000001", "猫咪为什么怕黄瓜？", "猫怕黄瓜", T0),
    Candidate("BBB0000002", "三分钟看懂量子纠缠", "量子纠缠", T0),
    Candidate("CCC0000003", "冬天怎么给猫保暖", "猫咪保暖", T0),
    Candidate("DDD0000004", "冬天怎么给狗保暖", "狗狗保暖", T0),
]


def test_normalize_strips_hashtags_mentions_and_punctuation():
    assert normalize_title("猫咪为什么怕黄瓜？#萌宠 #科普 @小助手") == "猫咪为什么怕黄瓜"


def test_title_with_hashtags_matches():
    r = match_row(title="猫咪为什么怕黄瓜 #萌宠 #科普", published_at=T0 + timedelta(hours=3), candidates=CANDS)
    assert (r.video_id, r.how) == ("AAA0000001", "title")


def test_edited_title_still_matches_by_containment():
    r = match_row(title="一口气三分钟看懂量子纠缠（上）", candidates=CANDS)
    assert r.video_id == "BBB0000002"


def test_unrelated_title_is_not_guessed():
    r = match_row(title="今天的晚饭", candidates=CANDS)
    assert r.video_id is None and r.how == "unmatched"


def test_near_tie_is_reported_as_ambiguous():
    r = match_row(title="冬天怎么给保暖", candidates=CANDS)
    assert r.video_id is None and r.how == "ambiguous"
    assert set(r.alternatives) == {"CCC0000003", "DDD0000004"}


def test_post_published_before_video_existed_is_not_matched():
    r = match_row(title="猫咪为什么怕黄瓜", published_at=T0 - timedelta(days=5), candidates=CANDS)
    assert r.video_id is None


def test_explicit_video_id_wins_and_unknown_id_is_reported():
    assert match_row(title="随便写的", our_video_id="BBB0000002", candidates=CANDS).how == "id"
    assert match_row(title="随便写的", our_video_id="ZZZ", candidates=CANDS).how == "unknown_id"


def test_known_link_from_an_earlier_import():
    links = {normalize_title("完全改过的标题"): "CCC0000003"}
    r = match_row(title="完全改过的标题", candidates=CANDS, known_links=links)
    assert (r.video_id, r.how) == ("CCC0000003", "known")


# ── planning ─────────────────────────────────────────────────────────────────


def _parsed(*rows: ExportRow) -> ParsedExport:
    return ParsedExport(platform="douyin", rows=list(rows), columns={"title": "作品名称", "views": "播放量", "completion_rate": "完播率"})


def test_plan_detects_unchanged_duplicates_and_new_viral():
    hot = ExportRow(2, title="猫咪为什么怕黄瓜", views=20000, completion_rate=0.4, engagement_rate=0.08)
    hot_dup = ExportRow(3, title="猫咪为什么怕黄瓜！", views=300)
    same = ExportRow(4, title="三分钟看懂量子纠缠", views=900, completion_rate=0.2, engagement_rate=0.01)
    stranger = ExportRow(5, title="今天的晚饭", views=1)
    plan = plan_import(
        _parsed(hot, hot_dup, same, stranger),
        candidates=CANDS,
        known_links={},
        latest={
            "BBB0000002": {
                "views": 900, "completion_rate": 0.2, "engagement_rate": 0.01,
                "likes": 0, "comments": 0, "shares": 0, "favorites": 0,
            }
        },
        already_viral=set(),
    )
    assert [s.video_id for s in plan.to_insert] == ["AAA0000001"]
    assert plan.to_insert[0].row is hot  # bigger of the two rows
    assert plan.duplicates == [hot_dup]
    assert [s.video_id for s in plan.unchanged] == ["BBB0000002"]
    assert plan.newly_viral == ["AAA0000001"]
    assert plan.unmatched == [stranger]


def test_plan_does_not_report_viral_twice():
    hot = ExportRow(2, title="猫咪为什么怕黄瓜", views=20000, completion_rate=0.4, engagement_rate=0.08)
    plan = plan_import(_parsed(hot), candidates=CANDS, known_links={}, latest={}, already_viral={"AAA0000001"})
    assert plan.newly_viral == []


# ── end to end on a database ─────────────────────────────────────────────────


@pytest.fixture
def db():
    sf, engine = _build_sqlite_session_factory()
    s = sf()._session
    made = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    s.add_all(
        [
            VideoRecord(id="AAA0000001", title="猫咪为什么怕黄瓜？", theme="猫怕黄瓜", style_name="pet", created_at=made),
            VideoRecord(id="BBB0000002", title="三分钟看懂量子纠缠", theme="量子纠缠", style_name="science", created_at=made),
        ]
    )
    s.commit()
    s.close()
    yield sf
    engine.dispose()


def _export(views_cat=12000, views_q=800) -> bytes:
    return _xlsx(
        [
            DOUYIN_HEADER,
            ["猫咪为什么怕黄瓜 #萌宠", "2026-12-02 20:00", views_cat, "35%", "60%", 800, 50, 30, 20, 0],
            ["三分钟看懂量子纠缠", "2026-12-03 09:30", views_q, "12%", "20%", 10, 1, 0, 2, 0],
            ["不是我们的视频", "2026-12-03 10:00", 5, "1%", "1%", 0, 0, 0, 0, 0],
        ]
    )


def _snapshots(sf):
    s = sf()._session
    try:
        return s.execute(select(VideoMetric).order_by(VideoMetric.id)).scalars().all()
    finally:
        s.close()


@pytest.mark.asyncio
async def test_import_reimport_and_update(db):
    report = await import_metrics_export(_export(), "抖音.xlsx", session_factory=db)
    assert (report.imported, len(report.plan.unmatched)) == (2, 1)
    assert report.plan.newly_viral == ["AAA0000001"]
    snaps = _snapshots(db)
    assert {(m.video_id, m.platform, m.source) for m in snaps} == {
        ("AAA0000001", "douyin", "import"),
        ("BBB0000002", "douyin", "import"),
    }
    assert snaps[0].platform_title == "猫咪为什么怕黄瓜 #萌宠"
    s = db()._session
    assert s.get(VideoRecord, "AAA0000001").is_viral is True
    s.close()

    again = await import_metrics_export(_export(), "抖音.xlsx", session_factory=db)
    assert (again.imported, len(again.plan.unchanged), again.plan.newly_viral) == (0, 2, [])
    assert len(_snapshots(db)) == 2

    later = await import_metrics_export(_export(views_q=5000), "抖音.xlsx", session_factory=db)
    assert [s.video_id for s in later.plan.to_insert] == ["BBB0000002"]
    assert len(_snapshots(db)) == 3

    s = db()._session
    try:
        latest = s.execute(
            select(VideoMetric.video_id, VideoMetric.views).where(VideoMetric.id.in_(latest_metric_ids()))
        ).all()
    finally:
        s.close()
    assert sorted(latest) == [("AAA0000001", 12000), ("BBB0000002", 5000)]


@pytest.mark.asyncio
async def test_dry_run_writes_nothing(db):
    report = await import_metrics_export(_export(), "抖音.xlsx", dry_run=True, session_factory=db)
    assert report.imported == 2 and report.dry_run
    assert _snapshots(db) == []
    assert "预览" in format_report(report)


@pytest.mark.asyncio
async def test_structure_library_counts_each_video_once(db):
    from layers.L2_creative.structure_library import build_structure_library

    await import_metrics_export(_export(), "抖音.xlsx", session_factory=db)
    await import_metrics_export(_export(views_cat=30000), "抖音.xlsx", session_factory=db)
    await import_metrics_export(_export(views_cat=900), "视频号.xlsx", session_factory=db)
    wrapper = db()
    try:
        library = await build_structure_library(wrapper, limit=10)
    finally:
        wrapper._session.close()
    assert [item["video_id"] for item in library] == ["AAA0000001", "BBB0000002"]
    assert library[0]["views"] == 30000  # newest douyin snapshot, not the old one or the smaller platform


def test_report_lists_problems_and_how_to_fix():
    hot = ExportRow(2, title="今天的晚饭", views=1)
    plan = plan_import(_parsed(hot), candidates=CANDS, known_links={}, latest={}, already_viral=set())
    text = format_report(
        metrics_import.ImportReport("douyin", False, 1, plan, {}, {"title": "作品名称", "views": "播放量"}, [], [])
    )
    assert "第2行 今天的晚饭" in text and "视频编号" in text
    assert "完播率" in text  # missing column is called out


# ── entry points ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_web_endpoint_imports_raw_body(db, monkeypatch):
    import api.web_api as web_api
    import db.connection as db_connection

    monkeypatch.setattr(db_connection, "get_session_factory", lambda: db)
    monkeypatch.delenv("WEB_ACCESS_TOKEN", raising=False)
    app = FastAPI()
    app.include_router(web_api.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        ok = await client.post(
            "/api/v1/web/metrics/import", params={"filename": "抖音.xlsx", "dry_run": "true"}, content=_export()
        )
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body["imported"] == 2 and body["dry_run"] is True and body["unmatched"][0]["title"] == "不是我们的视频"
        assert "summary" in body

        bad = await client.post("/api/v1/web/metrics/import", params={"filename": "a.xlsx"}, content=b"junk")
        assert bad.status_code == 400
        empty = await client.post("/api/v1/web/metrics/import", params={"filename": "a.xlsx"}, content=b"")
        assert empty.status_code == 400
    assert _snapshots(db) == []


class _Req:
    def __init__(self, payload):
        self._payload = payload

    async def json(self):
        return self._payload


def _file_event(file_name: str) -> dict:
    return {
        "event": {
            "message": {
                "message_type": "file",
                "chat_id": "chat_metrics",
                "message_id": "om_1",
                "content": json.dumps({"file_key": "file_v3_x", "file_name": file_name}, ensure_ascii=False),
            }
        }
    }


@pytest.mark.asyncio
async def test_feishu_spreadsheet_goes_to_importer_not_video_rewrite(monkeypatch):
    monkeypatch.setattr(webhooks, "_notifier", RecordingNotifier())
    bg = BackgroundTasks()
    assert await webhooks.webhook(_Req(_file_event("抖音作品数据.xlsx")), bg) == {"ok": True}
    assert [t.func.__name__ for t in bg.tasks] == ["handle_metrics_file"]

    bg = BackgroundTasks()
    await webhooks.webhook(_Req(_file_event("clip.mp4")), bg)
    assert [t.func.__name__ for t in bg.tasks] == ["_handle_feishu_video"]


@pytest.mark.asyncio
async def test_feishu_handler_downloads_imports_and_replies(db, monkeypatch, tmp_path):
    import api.feishu_ops as ops
    import db.connection as db_connection
    import integrations.feishu as feishu

    async def fake_download(msg_id, file_key, save_path, resource_type="file"):
        assert resource_type == "file"
        with open(save_path, "wb") as f:
            f.write(_export())
        return save_path

    monkeypatch.setattr(feishu, "download_file", fake_download)
    monkeypatch.setattr(db_connection, "get_session_factory", lambda: db)
    notifier = RecordingNotifier()
    await ops.handle_metrics_file("chat_metrics", notifier, "om_1", "file_v3_x", "抖音作品数据.xlsx")
    sent = "\n".join(str(m) for m in notifier.messages)
    assert "新增数据 2 条" in sent and "AAA0000001" in sent
    assert len(_snapshots(db)) == 2
