"""Stage 6c. Read immutable renders, never publish. All writes lock the owning project first."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import tempfile
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from db import connection
from db.models import (
    ExperimentAudit, ExperimentBatch, ExperimentBatchAction, ExperimentMetric, ExperimentPublication, ExperimentReport,
    SceneRevision, WebAsset,
)
from services.accounts import context
from services.generation import experiment_batch as batches, experiments, scene_music
from services.generation.fakes import is_fake_pipeline_enabled
from services.generation.scene_store import Conflict
from services.generation.web_notifier import resolve_safe_asset_path


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def actor():
    return context.current().user_id or "system"


def utc(value: datetime) -> datetime:
    # SQLite fixtures return naive UTC, PostgreSQL returns aware values.
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: str = Field(min_length=1, max_length=80)


async def replay(db, exp, operation, req):
    key = digest([actor(), operation, req.model_dump(mode="json")])
    prior = (await db.execute(select(ExperimentAudit).filter_by(
        experiment_id=exp.id, request_id=req.request_id
    ))).scalar_one_or_none()
    if prior and prior.request_hash != key:
        raise Conflict("请求编号已用于其他操作，请刷新后重试")
    return key, prior.details["result"] if prior else None


async def finish(db, exp, operation, req, key, result, **evidence):
    db.add(ExperimentAudit(experiment_id=exp.id, operation=operation, request_id=req.request_id,
                           created_at=datetime.now(timezone.utc),
                           request_hash=key, actor=actor(), details={"result": result, **evidence}))
    try:
        if operation in ("publication", "undo") or (operation == "import" and result["inserted"]):
            await db.execute(update(ExperimentReport).where(
                ExperimentReport.experiment_id == exp.id, ExperimentReport.workspace_id == exp.workspace_id,
                ExperimentReport.invalidated.is_(False),
            ).values(invalidated=True))
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise Conflict("作品已被绑定或记录已变化，请重新核对") from exc
    return result


def _verify_bytes(asset, sha, download):
    # Serve the exact bytes we hashed, not a reopened path that may have changed.
    spool = tempfile.SpooledTemporaryFile(max_size=2**20) if download else None
    try:
        h = hashlib.sha256()
        with resolve_safe_asset_path(asset.rel_path).open("rb") as src:
            for block in iter(lambda: src.read(2**20), b""):
                h.update(block)
                if spool is not None:
                    spool.write(block)
        if h.hexdigest() != sha:
            raise ValueError
        if spool is not None:
            spool.seek(0)
        return spool
    except (OSError, ValueError, LookupError) as exc:
        if spool is not None:
            spool.close()
        raise Conflict("成片丢失或哈希变化，停止交付，请恢复原片") from exc


async def _verify_frozen_delivery(db, exp, rev, manifest, *, download=False):
    if not rev or (rev.project_id, rev.workspace_id) != (exp.project_id, exp.workspace_id):
        raise Conflict("找不到原始修订")
    final = rev.snapshot.get("final") or {}
    if (final.get("asset_id"), final.get("sha256")) != (manifest["asset_id"], manifest["sha256"]):
        raise Conflict("成片与交付修订不匹配")
    music = final.get("bgm") or rev.snapshot.get("bgm")
    if music:
        seconds = (final.get("timeline") or {}).get("seconds") or manifest["duration_sec"]
        try:
            await asyncio.to_thread(scene_music.verify_bgm_live, music, seconds)
        except (OSError, ValueError) as exc:
            raise Conflict("背景音乐授权或文件版本无法核实") from exc
    asset = await db.get(WebAsset, manifest["asset_id"])
    if not asset or asset.project_id != exp.project_id:
        raise Conflict("成片不在此项目中")
    return await asyncio.to_thread(_verify_bytes, asset, manifest["sha256"], download)


async def _manifest(db, exp, variant, download=False):
    scope = dict(project_id=exp.project_id, workspace_id=exp.workspace_id)
    rev = (await db.execute(select(SceneRevision).filter_by(
        **scope, branch_id=variant.branch_id, revision=variant.branch_revision
    ))).scalar_one_or_none()
    if not rev:
        raise Conflict("找不到原始修订")
    final = rev.snapshot.get("final") or {}
    aid, sha = final.get("asset_id"), final.get("sha256")
    if not aid or not sha:
        raise Conflict("尚未交付成片")
    simulated = exp.is_simulated
    batch_id = None
    if variant.label == "R":
        baseline = exp.baseline_snapshot["final"]
        provenance = baseline.get("provenance") or {}
        if (aid, sha) != (exp.final_asset_id, exp.final_sha256) or not provenance.get("traced"):
            raise Conflict("对照版本缺少可核验的合成来源")
        order_id = provenance.get("order_id")
        simulated = simulated or bool(provenance.get("offline"))
        seconds = final.get("measured") or baseline["total_seconds"]
    else:
        rows = await db.execute(select(ExperimentBatch, ExperimentBatchAction).join(
            ExperimentBatchAction, ExperimentBatchAction.batch_id == ExperimentBatch.id
        ).where(
            ExperimentBatch.experiment_id == exp.id, ExperimentBatch.workspace_id == exp.workspace_id,
            ExperimentBatch.project_id == exp.project_id, ExperimentBatchAction.experiment_id == exp.id,
            ExperimentBatchAction.workspace_id == exp.workspace_id, ExperimentBatchAction.project_id == exp.project_id,
            ExperimentBatchAction.owner_label == variant.label, ExperimentBatchAction.kind == "post",
            ExperimentBatchAction.state == "done",
        ))
        for batch, action in rows:
            item = batch.outcome.get("variants", {}).get(variant.label, {})
            if (item.get("status") == "completed" and item.get("asset_id") == aid and item.get("sha256") == sha
                    and item.get("branch_id") == variant.branch_id and item.get("branch_revision") == rev.revision):
                batch_id, order_id = batch.id, action.order_id
                seconds = item.get("measured_sec") or final.get("measured")
                simulated = simulated or batch.is_simulated
                break
        else:
            raise Conflict("尚未取得匹配该修订的批次交付回执")
    if not order_id or not seconds:
        raise Conflict("合成回执或时长缺失")
    manifest = dict(experiment_id=exp.id, variant_id=variant.id, label=variant.label, platform=exp.platform,
                    branch_id=variant.branch_id, revision=rev.revision, asset_id=aid, sha256=sha,
                    order_id=order_id, batch_id=batch_id, duration_sec=seconds, simulated=simulated,
                    suggested_title=exp.name, suggested_cover="选择首镜主体清晰的画面",
                    authorization="仅供模拟登记" if simulated else "登记前须人工确认版权及平台声明")
    manifest["code"] = digest(manifest)[:12].upper()
    return manifest, await _verify_frozen_delivery(db, exp, rev, manifest, download=download)


async def delivery(pid, eid, vid, *, download=False):
    async with connection.get_session_factory()() as db:
        _, exp, variants = await batches._load_experiment_bundle(db, pid, eid)
        variant = next((v for v in variants.values() if v.id == vid), None)
        if not variant:
            raise LookupError("实验版本不存在")
        return await _manifest(db, exp, variant, download)


class Registration(Command):
    label: Literal["R", "A", "B", "C"]
    delivery_code: str = Field(pattern="^[A-F0-9]{12}$")
    platform: experiments.Platform
    account: str = Field(min_length=1, max_length=80)
    item_id: str | None = Field(default=None, min_length=1, max_length=160)
    published_at: AwareDatetime
    traffic_type: experiments.TrafficType
    channel: str = Field(min_length=1, max_length=80)
    conditions: str = Field(default="", max_length=300)
    title: str = Field(min_length=1, max_length=200)
    cover: str = Field(min_length=1, max_length=200)
    link: str = Field(default="", max_length=600)
    primary: StrictBool = True
    rights_confirmed: StrictBool
    platform_declared: StrictBool
    repost_of: str | None = None
    publication_id: str | None = None
    version: int | None = None
    reason: str = Field(default="", max_length=300)

    @field_validator("published_at", mode="before")
    @classmethod
    def explicit_zone(cls, v):
        if isinstance(v, str) and re.search(r"(Z|[+-]\d\d:\d\d)$", v):
            return v
        if isinstance(v, datetime):
            return v
        raise ValueError("发布时间须含时区")

    @field_validator("item_id")
    @classmethod
    def require_text_id(cls, v):
        if v and re.fullmatch(r"[+-]?\d+(?:\.\d*)?[eE][+-]?\d+", v):
            raise ValueError("请使用文本格式的完整作品编号，不接受科学记数法")
        return v

    @field_validator("link")
    @classmethod
    def public_link(cls, v):
        u = urlsplit(v)
        if v and (u.scheme != "https" or not u.hostname or u.username or u.password or u.query or u.fragment):
            raise ValueError("请填写无凭据和查询参数的 HTTPS 作品链接")
        return v


class Withdrawal(Command):
    publication_id: str
    version: int
    status: Literal["withdrawn", "deleted"]
    reason: str = Field(min_length=1, max_length=300)


def serialize(row):
    return dict(id=row.id, label=row.label, status=row.status, version=row.version, manifest=row.manifest,
                binding_version=row.binding_version, **row.details)


async def publications(db, exp):
    return list((await db.execute(select(ExperimentPublication).filter_by(
        experiment_id=exp.id, workspace_id=exp.workspace_id
    ).order_by(ExperimentPublication.label, ExperimentPublication.id))).scalars())


async def list_publications(pid, eid):
    async with connection.get_session_factory()() as db:
        _, exp, _ = await batches._load_experiment_bundle(db, pid, eid)
        rows = await publications(db, exp)
        history = (await db.execute(select(ExperimentAudit).filter_by(
            experiment_id=eid, operation="publication"
        ).order_by(ExperimentAudit.created_at, ExperimentAudit.id))).scalars()
        return {"publications": [serialize(r) for r in rows],
                "history": [dict(actor=e.actor, at=utc(e.created_at).isoformat(), **e.details) for e in history],
                "import_enabled": experiments.import_enabled(), "insight_enabled": experiments.insight_enabled()}


async def register(pid, eid, req: Registration | Withdrawal):
    async with connection.get_session_factory()() as db:
        _, exp, variants = await batches._load_experiment_bundle(db, pid, eid, lock_project=True)
        key, prior = await replay(db, exp, "publication", req)
        if prior:
            return prior
        rows = {r.id: r for r in await publications(db, exp)}
        row = rows.get(req.publication_id)
        if req.publication_id is not None and not row:
            raise LookupError("发布记录不存在")
        before = serialize(row) if row else None
        if row and (row.status not in ("bound", "pending") or row.version != req.version or not req.reason):
            raise Conflict("记录已关闭、版本变化或未填写更正理由")
        if isinstance(req, Withdrawal):
            row.version += 1
            row.status = req.status
            # Keep the item reserved for a deleted post. A mistaken registration
            # can explicitly withdraw and free the identifier, with its audit intact.
            if req.status == "withdrawn":
                row.item_id = None
        else:
            if not (req.rights_confirmed and req.platform_declared):
                raise ValueError("请确认版权和平台声明")
            if req.traffic_type == "paid" and not req.conditions:
                raise ValueError("投流须记录投放条件")
            if row:
                if row.label != req.label or req.repost_of != row.details["repost_of"]:
                    raise Conflict("更正不得改变交付版本或重发来源")
                manifest = row.manifest
            else:
                if req.repost_of is not None and (req.repost_of not in rows or rows[req.repost_of].label != req.label):
                    raise Conflict("重发来源不属于本实验版本")
                manifest, _ = await _manifest(db, exp, variants[req.label])
            if manifest["code"] != req.delivery_code:
                raise Conflict("交付版本不匹配，请重新下载核对")
            if manifest["simulated"] != exp.is_simulated or manifest["simulated"] != is_fake_pipeline_enabled():
                raise Conflict("模拟交付只能在隔离演示环境的模拟实验中登记，不能与真实发布混用")
            account_changed = row is not None and (row.platform, row.account) != (req.platform, req.account)
            binding_changed = row is not None and (
                account_changed or row.item_id != req.item_id or utc(row.published_at) != utc(req.published_at)
            )
            if binding_changed and req.item_id:
                rev = await db.get(SceneRevision, (manifest["branch_id"], manifest["revision"]))
                await _verify_frozen_delivery(db, exp, rev, manifest)
            # Observations retain their original account even after a demotion.
            # Moving their row would erase the old account's primary-selection guard.
            if account_changed and (await db.execute(select(ExperimentMetric.id).where(
                ExperimentMetric.publication_id == row.id
            ).limit(1))).scalar_one_or_none():
                raise Conflict("已观测的作品不能跨账号或平台改绑主发布，请撤回后单独登记")
            # Never promote a better-performing repost after seeing this arm's numbers.
            if req.primary and (not row or not row.details["primary"] or binding_changed):
                observed = (await db.execute(select(ExperimentMetric.id).join(ExperimentPublication).where(
                    ExperimentMetric.experiment_id == eid, ExperimentPublication.label == req.label,
                    ExperimentPublication.platform == req.platform, ExperimentPublication.account == req.account,
                ).limit(1))).scalar_one_or_none()
                if observed:
                    raise Conflict("该版本已有观测记录，不得事后改选主发布或改变其观察窗口；纠错请改为补充发布")
            if req.primary and any(r is not row and r.status in ("bound", "pending") and r.label == req.label
                                   and r.account == req.account and r.platform == req.platform
                                   and r.details["primary"] for r in rows.values()):
                raise Conflict("同账号该版本已有主发布，请将本次登记为补充发布")
            if not row:
                row = ExperimentPublication(id=uuid4().hex[:16].upper(), experiment_id=eid,
                                            workspace_id=exp.workspace_id, label=req.label,
                                            version=0, binding_version=1, manifest=manifest)
                db.add(row)
            elif binding_changed:
                row.binding_version += 1
            row.platform, row.account, row.item_id = req.platform, req.account, req.item_id
            row.published_at = utc(req.published_at)
            row.status = "bound" if req.item_id else "pending"
            row.version += 1
            row.details = req.model_dump(mode="json", exclude={
                "request_id", "publication_id", "version", "label", "reason", "delivery_code"
            })
        return await finish(db, exp, "publication", req, key, serialize(row), before=before, reason=req.reason)
