"""Read a platform's "work data" export (Douyin / WeChat Channels / Xiaohongshu) into rows.

Creator dashboards let a personal account export per-video stats as .xlsx or .csv, while
their data APIs are enterprise-only. Column names differ by platform and change over time,
so headers are matched against an alias table after normalisation (case, spaces and
brackets ignored). Exact alias matches only: "5s完播率" must not be read as "完播率".
Unknown columns are ignored and reported, so a renamed column shows up instead of
silently reading as zero.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

PLATFORMS = ("douyin", "shipinhao", "xiaohongshu", "kuaishou", "bilibili", "other")
PLATFORM_LABELS = {
    "douyin": "抖音",
    "shipinhao": "视频号",
    "xiaohongshu": "小红书",
    "kuaishou": "快手",
    "bilibili": "B站",
    "other": "其他",
}

# field -> header aliases (compared after _norm_header)
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "our_video_id": ("视频编号", "管线视频id", "管线id", "video_id", "videoid"),
    "title": (
        "作品名称", "作品标题", "作品描述", "标题", "视频标题", "视频描述", "描述",
        "笔记标题", "内容", "title",
    ),
    "platform_item_id": ("作品id", "视频id", "笔记id", "内容id", "itemid"),
    "published_at": ("发布时间", "发表时间", "首次发布时间", "发布日期", "创建时间", "publishtime"),
    "views": ("播放量", "播放次数", "播放数", "播放", "观看量", "观看次数", "观看数", "浏览量", "阅读量", "views"),
    "completion_rate": ("完播率", "完整播放率", "completionrate"),
    "engagement_rate": ("互动率", "engagementrate"),
    "likes": ("点赞量", "点赞数", "点赞", "点赞次数", "喜欢", "likes"),
    "comments": ("评论量", "评论数", "评论", "评论次数", "comments"),
    "shares": ("分享量", "分享数", "分享", "分享次数", "转发量", "转发数", "转发", "shares"),
    "favorites": ("收藏量", "收藏数", "收藏", "收藏次数", "favorites"),
}

_ALIAS_TO_FIELD = {alias: f for f, aliases in COLUMN_ALIASES.items() for alias in aliases}
_HEADER_SCAN_ROWS = 15


class ExportFormatError(ValueError):
    """The file is not a recognisable metrics export."""


@dataclass
class ExportRow:
    line_no: int  # 1-based row number in the sheet, for messages
    title: str = ""
    our_video_id: str = ""
    platform_item_id: str = ""
    published_at: datetime | None = None
    views: int = 0
    completion_rate: float | None = None
    engagement_rate: float | None = None
    likes: int = 0
    comments: int = 0
    shares: int = 0
    favorites: int = 0


@dataclass
class ParsedExport:
    platform: str
    rows: list[ExportRow]
    columns: dict[str, str]  # field -> original header
    ignored_columns: list[str] = field(default_factory=list)
    skipped_lines: list[int] = field(default_factory=list)


def _norm_header(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"[\s_\-:：/]+", "", text)
    text = re.sub(r"[（(\[【].*?[)）\]】]", "", text)  # "播放量(次)" -> "播放量"
    return text


def parse_count(value: Any) -> int:
    """'1.2万' -> 12000, '3,456' -> 3456, '' / '-' -> 0."""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(int(round(value)), 0)
    text = str(value).strip().replace(",", "").replace("，", "").replace(" ", "")
    if text in {"", "-", "--", "—", "/", "nan", "None"}:
        return 0
    mult = 1
    for suffix, m in (("亿", 100_000_000), ("万", 10_000), ("w", 10_000), ("W", 10_000), ("k", 1_000), ("K", 1_000)):
        if text.endswith(suffix):
            text, mult = text[: -len(suffix)], m
            break
    text = text.rstrip("+")
    try:
        return max(int(round(float(text) * mult)), 0)
    except ValueError as exc:
        raise ValueError(f"不是数字：{value!r}") from exc


def parse_rate(value: Any) -> float | None:
    """'35.2%' / '35.2' / 0.352 -> 0.352; blank -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    else:
        text = str(value).strip().replace(" ", "")
        if text in {"", "-", "--", "—", "/", "nan", "None"}:
            return None
        pct = text.endswith("%")
        try:
            num = float(text.rstrip("%"))
        except ValueError as exc:
            raise ValueError(f"不是百分比：{value!r}") from exc
        if pct:
            return round(num / 100.0, 4)
    if num < 0:
        return None
    return round(num / 100.0, 4) if num > 1 else round(num, 4)


_DT_FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
    "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d",
    "%Y年%m月%d日 %H:%M", "%Y年%m月%d日",
)


def parse_datetime(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = str(value).strip()
    for fmt in _DT_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _read_table(data: bytes, filename: str) -> list[list[Any]]:
    name = filename.lower()
    if name.endswith((".xlsx", ".xlsm")):
        try:
            from openpyxl import load_workbook
        except ImportError as exc:  # pragma: no cover - listed in requirements.txt
            raise ExportFormatError("读取 .xlsx 需要安装 openpyxl") from exc
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001 - zip / xml errors
            raise ExportFormatError(f"无法打开 Excel 文件：{exc}") from exc
        try:
            ws = wb.worksheets[0]
            return [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
    if name.endswith((".csv", ".txt")):
        for enc in ("utf-8-sig", "gb18030"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ExportFormatError("CSV 编码无法识别（试过 UTF-8 和 GBK）")
        dialect = csv.excel_tab if text.count("\t") > text.count(",") else csv.excel
        return [row for row in csv.reader(io.StringIO(text), dialect)]
    if name.endswith(".xls"):
        raise ExportFormatError("不支持旧版 .xls，请在 Excel / WPS 里另存为 .xlsx 或 .csv")
    raise ExportFormatError("只支持 .xlsx 或 .csv 文件")


def _map_header(row: list[Any]) -> dict[int, str]:
    mapping: dict[int, str] = {}
    taken: set[str] = set()
    for idx, cell in enumerate(row):
        f = _ALIAS_TO_FIELD.get(_norm_header(cell))
        if f and f not in taken:
            mapping[idx] = f
            taken.add(f)
    return mapping


def _find_header(table: list[list[Any]]) -> tuple[int, dict[int, str]]:
    best: tuple[int, dict[int, str]] = (-1, {})
    for i, row in enumerate(table[:_HEADER_SCAN_ROWS]):
        mapping = _map_header(row)
        if len(mapping) > len(best[1]):
            best = (i, mapping)
    fields = set(best[1].values())
    if not ({"title", "our_video_id"} & fields) or "views" not in fields:
        raise ExportFormatError(
            "没找到表头：需要“作品名称/标题”（或“视频编号”）和“播放量”两列。"
            "请上传创作者后台导出的作品数据表"
        )
    return best


def guess_platform(filename: str, headers: list[str]) -> str:
    name = filename.lower()
    joined = " ".join(headers)
    if "视频号" in name or "channels" in name or "shipinhao" in name:
        return "shipinhao"
    if "小红书" in name or "xiaohongshu" in name or "笔记" in joined:
        return "xiaohongshu"
    if "快手" in name or "kuaishou" in name:
        return "kuaishou"
    if "bilibili" in name or "b站" in name:
        return "bilibili"
    return "douyin"


def parse_export(data: bytes, filename: str, *, platform: str | None = None) -> ParsedExport:
    table = _read_table(data, filename)
    header_idx, mapping = _find_header(table)
    header = [str(c or "").strip() for c in table[header_idx]]
    plat = (platform or "").strip().lower() or guess_platform(filename, header)
    if plat not in PLATFORMS:
        raise ExportFormatError(f"未知平台：{platform}（可选：{', '.join(PLATFORMS)}）")

    rows: list[ExportRow] = []
    skipped: list[int] = []
    for offset, raw in enumerate(table[header_idx + 1 :], start=header_idx + 2):
        values = {f: (raw[i] if i < len(raw) else None) for i, f in mapping.items()}
        title = str(values.get("title") or "").strip()
        our_id = str(values.get("our_video_id") or "").strip().upper()
        if not title and not our_id:
            if any(c not in (None, "") for c in raw):
                skipped.append(offset)
            continue
        if title in {"合计", "总计", "汇总"}:
            continue
        try:
            row = ExportRow(
                line_no=offset,
                title=title,
                our_video_id=our_id,
                platform_item_id=str(values.get("platform_item_id") or "").strip(),
                published_at=parse_datetime(values.get("published_at")),
                views=parse_count(values.get("views")),
                completion_rate=parse_rate(values.get("completion_rate")),
                engagement_rate=parse_rate(values.get("engagement_rate")),
                likes=parse_count(values.get("likes")),
                comments=parse_count(values.get("comments")),
                shares=parse_count(values.get("shares")),
                favorites=parse_count(values.get("favorites")),
            )
        except ValueError:
            skipped.append(offset)
            continue
        if row.engagement_rate is None and row.views > 0:
            row.engagement_rate = round(
                min((row.likes + row.comments + row.shares + row.favorites) / row.views, 1.0), 4
            )
        rows.append(row)

    columns = {f: header[i] for i, f in mapping.items()}
    ignored = [h for i, h in enumerate(header) if h and i not in mapping]
    return ParsedExport(platform=plat, rows=rows, columns=columns, ignored_columns=ignored, skipped_lines=skipped)
