"""Import a platform metrics export: match rows to our videos, store snapshots, mark viral.

Entry points: Feishu (send the .xlsx / .csv into the chat), the web API
(``POST /api/v1/web/metrics/import``) and ``scripts/import_metrics.py``.

``plan_import`` is pure (no database) and decides everything; ``import_metrics_export``
loads what it needs, applies the plan and commits.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable
from zoneinfo import ZoneInfo

from services.feedback.export_parser import PLATFORM_LABELS, ExportRow, ParsedExport, parse_export
from services.feedback.matcher import Candidate, match_row, normalize_title
from services.feedback.rules import is_viral

# Creator dashboards export local (China) time without a zone.
EXPORT_TZ = ZoneInfo("Asia/Shanghai")
_COMPARED = ("views", "completion_rate", "engagement_rate", "likes", "comments", "shares", "favorites")


@dataclass
class Snapshot:
    video_id: str
    row: ExportRow


@dataclass
class ImportPlan:
    platform: str
    to_insert: list[Snapshot] = field(default_factory=list)
    unchanged: list[Snapshot] = field(default_factory=list)
    newly_viral: list[str] = field(default_factory=list)
    unmatched: list[ExportRow] = field(default_factory=list)
    ambiguous: list[tuple[ExportRow, tuple[str, ...]]] = field(default_factory=list)
    unknown_ids: list[ExportRow] = field(default_factory=list)
    duplicates: list[ExportRow] = field(default_factory=list)
    matched_by: dict[str, int] = field(default_factory=dict)


@dataclass
class ImportReport:
    platform: str
    dry_run: bool
    total_rows: int
    plan: ImportPlan
    titles: dict[str, str]  # video_id -> our title, for messages
    columns: dict[str, str]
    ignored_columns: list[str]
    skipped_lines: list[int]

    @property
    def imported(self) -> int:
        return len(self.plan.to_insert)

    def to_dict(self) -> dict[str, Any]:
        p = self.plan
        return {
            "platform": self.platform,
            "dry_run": self.dry_run,
            "total_rows": self.total_rows,
            "imported": len(p.to_insert),
            "unchanged": len(p.unchanged),
            "matched_by": dict(p.matched_by),
            "newly_viral": [{"video_id": v, "title": self.titles.get(v, "")} for v in p.newly_viral],
            "unmatched": [{"line": r.line_no, "title": r.title} for r in p.unmatched],
            "ambiguous": [{"line": r.line_no, "title": r.title, "candidates": list(c)} for r, c in p.ambiguous],
            "unknown_ids": [{"line": r.line_no, "video_id": r.our_video_id} for r in p.unknown_ids],
            "duplicates": [{"line": r.line_no, "title": r.title} for r in p.duplicates],
            "columns": self.columns,
            "ignored_columns": self.ignored_columns,
            "skipped_lines": self.skipped_lines,
        }


def _differs(row: ExportRow, latest: dict[str, Any] | None) -> bool:
    if latest is None:
        return True
    return any(getattr(row, k) != latest.get(k) for k in _COMPARED)


def plan_import(
    parsed: ParsedExport,
    *,
    candidates: list[Candidate],
    known_links: dict[str, str],
    latest: dict[str, dict[str, Any]],
    already_viral: set[str],
) -> ImportPlan:
    """Decide what to store. ``latest`` maps video_id -> its newest snapshot on this platform."""
    plan = ImportPlan(platform=parsed.platform)
    chosen: dict[str, ExportRow] = {}
    for row in parsed.rows:
        result = match_row(
            title=row.title,
            our_video_id=row.our_video_id,
            published_at=row.published_at,
            candidates=candidates,
            known_links=known_links,
        )
        if result.video_id is None:
            if result.how == "unknown_id":
                plan.unknown_ids.append(row)
            elif result.how == "ambiguous":
                plan.ambiguous.append((row, result.alternatives))
            else:
                plan.unmatched.append(row)
            continue
        plan.matched_by[result.how] = plan.matched_by.get(result.how, 0) + 1
        prev = chosen.get(result.video_id)
        if prev is not None:
            # Two rows for one video (re-post, or a near-identical title): keep the bigger one.
            keep, drop = (row, prev) if row.views > prev.views else (prev, row)
            chosen[result.video_id] = keep
            plan.duplicates.append(drop)
            continue
        chosen[result.video_id] = row

    for video_id, row in chosen.items():
        snap = Snapshot(video_id, row)
        if _differs(row, latest.get(video_id)):
            plan.to_insert.append(snap)
        else:
            plan.unchanged.append(snap)
        if video_id not in already_viral and is_viral(row.views, row.completion_rate, row.engagement_rate):
            plan.newly_viral.append(video_id)
    return plan


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=EXPORT_TZ)


async def import_metrics_export(
    data: bytes,
    filename: str,
    *,
    platform: str | None = None,
    dry_run: bool = False,
    session_factory: Callable[[], Any] | None = None,
) -> ImportReport:
    from sqlalchemy import select, update

    from db.models import VideoMetric, VideoRecord
    from services.feedback.queries import latest_metric_ids, scoped_videos

    parsed = parse_export(data, filename, platform=platform)
    if session_factory is None:
        from db.connection import get_session_factory

        session_factory = get_session_factory()

    async with session_factory() as session:
        records = (
            await session.execute(
                select(VideoRecord.id, VideoRecord.title, VideoRecord.theme, VideoRecord.created_at, VideoRecord.is_viral)
                .where(VideoRecord.id.in_(scoped_videos()))
            )
        ).all()
        candidates = [Candidate(r.id, r.title or "", r.theme or "", r.created_at) for r in records]
        already_viral = {r.id for r in records if r.is_viral}
        titles = {r.id: (r.title or r.theme or "") for r in records}

        links = (
            await session.execute(
                select(VideoMetric.platform_title, VideoMetric.video_id)
                .where(VideoMetric.platform == parsed.platform, VideoMetric.platform_title != "",
                       VideoMetric.video_id.in_(scoped_videos()))
                .order_by(VideoMetric.created_at)
            )
        ).all()
        # An old title is not an item identifier. Never prefer the latest
        # imported variant when more than one video has carried this title.
        title_ids: dict[str, set[str]] = {}
        for t, vid in links:
            title_ids.setdefault(normalize_title(t), set()).add(vid)
        known_links = {title: next(iter(vids)) for title, vids in title_ids.items() if title and len(vids) == 1}

        latest_rows = (
            await session.execute(
                select(VideoMetric).where(
                    VideoMetric.platform == parsed.platform,
                    VideoMetric.id.in_(latest_metric_ids()),
                )
            )
        ).scalars().all()
        latest = {m.video_id: {k: getattr(m, k) for k in _COMPARED} for m in latest_rows}

        plan = plan_import(
            parsed,
            candidates=candidates,
            known_links=known_links,
            latest=latest,
            already_viral=already_viral,
        )

        if not dry_run:
            for snap in plan.to_insert:
                r = snap.row
                session.add(
                    VideoMetric(
                        video_id=snap.video_id,
                        platform=parsed.platform,
                        source="import",
                        platform_title=r.title,
                        published_at=_aware(r.published_at),
                        views=r.views,
                        completion_rate=r.completion_rate,
                        engagement_rate=r.engagement_rate,
                        likes=r.likes,
                        comments=r.comments,
                        shares=r.shares,
                        favorites=r.favorites,
                        note="",
                    )
                )
            if plan.newly_viral:
                await session.execute(
                    update(VideoRecord).where(VideoRecord.id.in_(plan.newly_viral),
                                              VideoRecord.id.in_(scoped_videos())).values(is_viral=True)
                )
            await session.commit()

    return ImportReport(
        platform=parsed.platform,
        dry_run=dry_run,
        total_rows=len(parsed.rows),
        plan=plan,
        titles=titles,
        columns=parsed.columns,
        ignored_columns=parsed.ignored_columns,
        skipped_lines=parsed.skipped_lines,
    )


def format_report(report: ImportReport, *, max_items: int = 8) -> str:
    p = report.plan
    label = PLATFORM_LABELS.get(report.platform, report.platform)
    head = "【预览，未写入】" if report.dry_run else ""
    lines = [
        f"{head}{label}数据导入：共 {report.total_rows} 行",
        f"· 新增数据 {len(p.to_insert)} 条，数据未变 {len(p.unchanged)} 条",
    ]
    if p.newly_viral:
        lines.append(f"· 新爆款 {len(p.newly_viral)} 条（可发「爆了 <视频ID>」裂变）：")
        for vid in p.newly_viral[:max_items]:
            lines.append(f"  {vid} {report.titles.get(vid, '')[:30]}")
    problems = len(p.unmatched) + len(p.ambiguous) + len(p.unknown_ids)
    if problems:
        lines.append(f"· 没对上 {problems} 行（多半是不是本管线生成的视频）：")
        shown = 0
        for r in p.unmatched:
            if shown >= max_items:
                break
            lines.append(f"  第{r.line_no}行 {r.title[:30]}")
            shown += 1
        for r, cands in p.ambiguous:
            if shown >= max_items:
                break
            lines.append(f"  第{r.line_no}行 {r.title[:30]}（像 {' / '.join(cands[:3])}，无法确定）")
            shown += 1
        for r in p.unknown_ids:
            if shown >= max_items:
                break
            lines.append(f"  第{r.line_no}行 视频编号 {r.our_video_id} 不存在")
            shown += 1
        if problems > shown:
            lines.append(f"  ……还有 {problems - shown} 行")
        lines.append("  要强制关联：在表格里加一列「视频编号」，填我们的视频ID 后重新导入")
    if p.duplicates:
        lines.append(f"· 同一视频出现多行，已取播放量最高的一行（{len(p.duplicates)} 行被忽略）")
    if report.skipped_lines:
        lines.append(f"· 有 {len(report.skipped_lines)} 行数字无法识别，已跳过")
    missing = [n for f, n in (("completion_rate", "完播率"), ("published_at", "发布时间")) if f not in report.columns]
    if missing:
        lines.append(f"· 表里没有「{'」「'.join(missing)}」列" + ("，没有完播率时不会判定爆款" if "完播率" in missing else ""))
    return "\n".join(lines)
