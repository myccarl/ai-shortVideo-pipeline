"""Stage 6d: strictly scoped, cumulative observations. No title guessing, no raw exports in DB."""
from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import io
import re
import zipfile
from collections import defaultdict
from uuid import uuid4

from pydantic import AwareDatetime, Field, field_validator
from sqlalchemy import select

from db import connection
from db.models import ExperimentAudit, ExperimentMetric
from services.feedback import export_parser as parser
from services.generation import experiment_batch, experiment_delivery as pub, experiments
from services.generation.scene_store import Conflict

PARSER = "experiment-export-v1"
MAX_BYTES = 4 * 1024 * 1024
MAX_ROWS, MAX_COLS = 5000, 64
COUNTS = ("views", "likes", "comments", "shares", "favorites")
RATES = ("completion_rate", "engagement_rate")
EXTRA = {"交付码": "code", "发布码": "code", "deliverycode": "code", "publicationid": "publication",
         "发布记录": "publication", "账号": "account", "account": "account", "平台": "platform", "platform": "platform",
         "platformitemid": "platform_item_id"}


class Upload(pub.Command):
    filename: str = Field(max_length=240)
    content: str = Field(min_length=1, max_length=MAX_BYTES * 4 // 3 + 4)
    platform: experiments.Platform
    account: str = Field(min_length=1, max_length=80)
    observed_at: AwareDatetime
    mappings: dict[int, str] = Field(default_factory=dict, max_length=MAX_ROWS)
    corrections: list[int] = Field(default_factory=list, max_length=MAX_ROWS)
    reason: str = Field(default="", max_length=300)
    credential: str | None = None

    @field_validator("observed_at", mode="before")
    @classmethod
    def explicit_zone(cls, value):
        return pub.Registration.explicit_zone(value)


class Undo(pub.Command):
    import_id: str
    reason: str = Field(min_length=1, max_length=300)


def _table(raw, filename):
    if len(raw) > MAX_BYTES:
        raise ValueError("文件超过 4 MB")
    if filename.lower().endswith(".xlsx"):
        from openpyxl import load_workbook
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                entries = archive.infolist()
                if len(entries) > 256 or sum(i.file_size for i in entries) > 24 * 1024 * 1024:
                    raise ValueError("工作簿解压量超限")
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=False)
            try:
                sheet = wb.worksheets[0]
                if (sheet.max_row or 0) > MAX_ROWS + 15 or (sheet.max_column or 0) > MAX_COLS:
                    raise ValueError("工作表行列超限")
                sheet.reset_dimensions()
                return _bounded(sheet.iter_rows(values_only=True))
            finally:
                wb.close()
        except Exception as exc:
            raise ValueError("无法读取 Excel，请检查格式、行列及解压大小") from exc
    if not filename.lower().endswith(".csv"):
        raise ValueError("仅支持 CSV / XLSX")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gb18030")
    try:
        return _bounded(csv.reader(io.StringIO(text), csv.excel_tab if text.count("\t") > text.count(",") else csv.excel,
                                   strict=True))
    except csv.Error as exc:
        raise ValueError("CSV 格式错误") from exc


def _bounded(rows):
    table = []
    for row in rows:
        if len(row) > MAX_COLS or len(table) >= MAX_ROWS + 15:
            raise ValueError("工作表行列超限")
        table.append(row)
    return table


def _number(value, key):
    text = "" if value is None else str(value).strip()
    if not text or text in ("-", "--", "—", "N/A", "不适用"):
        return None
    if key in RATES:
        if not re.fullmatch(r"(?:\d+(?:\.\d+)?|\.\d+)%?", text) or float(text.rstrip("%")) > (100 if "%" in text else 1):
            raise ValueError(f"{key} 需为 0–1 小数或带 % 的百分比")
        return parser.parse_rate(text)
    if not re.fullmatch(r"(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.0+)?", text) or len(text) > 20:
        raise ValueError(f"{key} 必须是非负整数")
    if int(text.split(".")[0].replace(",", "").replace("，", "")) > 2**53 - 1:
        raise ValueError(f"{key} 超出精确范围")
    return parser.parse_count(text)


def _identifier(v):
    if v is None:
        return ""
    value = str(v).strip()
    if (isinstance(v, (float, bool)) or (isinstance(v, int) and len(value) > 15)
            or re.fullmatch(r"[+-]?\d+(?:\.\d+)?[Ee][+-]?\d+", value)
            or value.startswith(("=", "+", "-", "@"))):
        raise ValueError("作品编号精度或格式不可靠，请改用文本导出")
    return value


def parse(req):
    raw = base64.b64decode(req.content, validate=True)
    table = _table(raw, req.filename)
    fields = {**parser._ALIAS_TO_FIELD, **EXTRA}
    for i, row in enumerate(table[:15]):
        cols = {j: fields.get(parser._norm_header(c)) for j, c in enumerate(row)}
        columns = [f for f in cols.values() if f]
        if "views" in columns:
            break
    else:
        raise ValueError("未找到播放量列")
    if len(set(columns)) != len(columns):
        raise ValueError("同一指标存在多列，请先统一口径")
    if len(table) - i - 1 > MAX_ROWS:
        raise ValueError("最多 5000 条观测")
    rows = []
    for line, row in enumerate(table[i+1:], i+2):
        if not any(v is not None and str(v).strip() for v in row):
            continue
        data = {cols[j]: c for j, c in enumerate(row) if cols.get(j)}
        item = {"line": line, "state": "invalid"}
        rows.append(item)
        try:
            for k in ("platform_item_id", "code", "publication", "account", "platform", "our_video_id"):
                item[k] = _identifier(data.get(k))
            if item["account"] and item["account"] != req.account:
                raise ValueError("账号不匹配")
            if item["platform"] and item["platform"] not in (req.platform, parser.PLATFORM_LABELS[req.platform]):
                raise ValueError("平台不匹配")
            metrics = {k: _number(data.get(k), k) for k in COUNTS + RATES}
            if metrics["views"] is None:
                raise ValueError("播放量缺失")
            metrics["engagement_source"] = "platform" if metrics["engagement_rate"] is not None else None
            if metrics["engagement_rate"] is None and metrics["views"] and all(metrics[k] is not None for k in COUNTS[1:]):
                metrics["engagement_rate"] = round(sum(metrics[k] for k in COUNTS[1:]) / metrics["views"], 4)
                metrics["engagement_source"] = "likes+comments+shares+favorites/views"
            item.update(metrics=metrics, unavailable=[k for k in COUNTS + RATES if str(data.get(k)).strip() in ("不适用", "N/A")])
        except ValueError as exc:
            item["reason"] = str(exc)
    if not rows:
        raise ValueError("没有数据行")
    return hashlib.sha256(raw).hexdigest(), columns, rows


async def observations(db, exp, publications):
    """Expose only the last non-revoked correction for each exact binding and instant."""
    versions = {p.id:p.binding_version for p in publications if p.status == "bound"}
    records = (await db.execute(select(ExperimentMetric).filter_by(experiment_id=exp.id)
                                .order_by(ExperimentMetric.observed_at, ExperimentMetric.revision))).scalars()
    current, revisions = defaultdict(dict), {}
    for row in records:
        if versions.get(row.publication_id) != row.binding_version:
            continue
        stamp = pub.utc(row.observed_at)
        revisions[row.publication_id, stamp] = row.revision
        if not row.revoked:
            current[row.publication_id][stamp] = row
    return current, revisions


def _match(row, req, items, works, codes):
    work = row["platform_item_id"]
    manual = req.mappings.get(row["line"])
    code = row["code"]
    if work:
        p = works.get(work)
        if not p:
            raise ValueError("作品 ID 在当前实验、平台与账号中未绑定")
        method = "item_id"
    else:
        if not manual:
            raise ValueError("缺作品 ID，须人工选择唯一发布记录后重新预览")
        p = items.get(manual)
        if not p:
            raise ValueError("人工映射不属于本次账号")
        method = "manual"
    if ((manual and manual != p.id) or (code and p not in codes.get(code, ()))
            or (row["publication"] and row["publication"] != p.id) or row["our_video_id"]):
        raise ValueError("标识冲突或包含旧视频编号，请核对来源")
    if pub.utc(p.published_at) > pub.utc(req.observed_at):
        raise ValueError("观察时间早于发布时间")
    return p, method


def _classify(metrics, history, at):
    if at in history:
        return "duplicate" if history[at].metrics == metrics else "conflict"
    for t, prior in history.items():
        for k in COUNTS:
            a, b = prior.metrics[k], metrics[k]
            if a is not None and b is not None and ((t < at and a > b) or (t > at and a < b)):
                return "conflict"
    return "new"


def _gate():
    if not experiments.import_enabled():
        raise LookupError("当前工作区未开放实验数据导入")


async def upload(pid, eid, req: Upload, *, confirm=False):
    _gate()
    sha, columns, rows = await asyncio.to_thread(parse, req)
    async with connection.get_session_factory()() as db:
        _, exp, _ = await experiment_batch._load_experiment_bundle(db, pid, eid, lock_project=confirm)
        if confirm:
            key, prior = await pub.replay(db, exp, "import", req)
            if prior:
                return prior
        pubs = await pub.publications(db, exp)
        items = {p.id:p for p in pubs if p.status == "bound" and (p.platform, p.account) == (req.platform, req.account)}
        works = {p.item_id:p for p in items.values()}
        codes = defaultdict(list)
        for p in items.values():
            codes[p.manifest["code"]].append(p)
        history, revisions = await observations(db, exp, pubs)
        at = pub.utc(req.observed_at)
        by_work = defaultdict(list)
        for row in rows:
            if "reason" in row:
                continue
            try:
                p, method = _match(row, req, items, works, codes)
            except ValueError as exc:
                row["reason"] = str(exc)
                continue
            row.update(publication_id=p.id, label=p.label, match=method, state=_classify(row["metrics"], history[p.id], at))
            by_work[p.id].append(row)
        for group in by_work.values():
            if any(r["metrics"] != group[0]["metrics"] for r in group):
                for row in group:
                    row.update(state="invalid", reason="文件内同作品数据冲突")
            else:
                for row in group[1:]:
                    row.update(state="duplicate", reason="文件内重复")
        for row in rows:
            if row["state"] == "conflict":
                row["reason"] = "同一时点值不同或累计回退，须逐行确认更正"
        basis = [PARSER, sha, exp.workspace_id, pid, eid, pub.actor(), req.platform, req.account,
                 req.observed_at.isoformat(), req.mappings, columns, [(p.id,p.version) for p in items.values()]]
        # Existing identical points are safe no-ops under concurrent confirmation.
        # Conflicts, however, must bind to exactly the revision the operator saw.
        conflicts = [(r["line"], [(t.isoformat(),s.id) for t,s in history[r["publication_id"]].items()])
                     for r in rows if r["state"] == "conflict"]
        credential = pub.digest([basis, conflicts])
        if not confirm:
            return dict(rows=rows, columns=columns, missing=sorted(set(COUNTS+RATES)-set(columns)),
                        credential=credential, observed_at=at.isoformat(), parser=PARSER)
        if not req.credential or req.credential != credential:
            raise Conflict("文件、绑定或冲突记录已变化，请重新预览")
        if req.corrections and (not req.reason or not set(req.corrections) <= {line for line, _ in conflicts}):
            raise ValueError("请指定冲突行及更正原因")
        import_id = uuid4().hex[:16].upper()
        written = []
        for row in rows:
            if row["state"] != "new" and row["line"] not in req.corrections:
                continue
            p = items[row["publication_id"]]
            snap = ExperimentMetric(id=uuid4().hex[:16].upper(), experiment_id=eid, publication_id=p.id,
                                    binding_version=p.binding_version, import_id=import_id,
                                    revision=revisions.get((p.id,at),0)+1, observed_at=at,
                                    observed_source=req.observed_at.isoformat(), line_no=row["line"], metrics=row["metrics"])
            db.add(snap)
            written.append(dict(id=snap.id, line=row["line"], publication_id=p.id, revision=snap.revision))
        result = dict(import_id=import_id, inserted=len(written), snapshots=written, skipped=len(rows)-len(written))
        return await pub.finish(db, exp, "import", req, key, result, parser=PARSER, sha256=sha, columns=columns,
                                reason=req.reason, observed_at=req.observed_at.isoformat(),
                                lines=[{k:r[k] for k in ("line","match","state","reason") if k in r} for r in rows])


async def undo(pid, eid, req: Undo):
    _gate()
    async with connection.get_session_factory()() as db:
        _, exp, _ = await experiment_batch._load_experiment_bundle(db, pid, eid, lock_project=True)
        key, prior = await pub.replay(db, exp, "undo", req)
        if prior:
            return prior
        records = list((await db.execute(select(ExperimentMetric).filter_by(
            experiment_id=eid, import_id=req.import_id, revoked=False
        ))).scalars())
        if not records:
            raise Conflict("导入不存在或已撤销")
        for record in records:
            record.revoked = True
        return await pub.finish(db, exp, "undo", req, key, dict(import_id=req.import_id, revoked=len(records)),
                                reason=req.reason)


async def history(pid, eid):
    _gate()
    async with connection.get_session_factory()() as db:
        await experiment_batch._load_experiment_bundle(db, pid, eid)
        entries = (await db.execute(select(ExperimentAudit).filter_by(experiment_id=eid)
                                   .where(ExperimentAudit.operation.in_(("import", "undo")))
                                   .order_by(ExperimentAudit.created_at.desc(), ExperimentAudit.id.desc()))).scalars()
        return [dict(actor=a.actor, at=pub.utc(a.created_at).isoformat(), operation=a.operation,
                     **{k:v for k,v in a.details.items() if k != "lines"}) for a in entries]
