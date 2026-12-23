"""Stage 6e. Reproducible, descriptive comparisons, never automatic publishing or training."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from pydantic import Field
from sqlalchemy import select

from db import connection
from db.models import ExperimentAudit, ExperimentBatch, ExperimentBatchAction, ExperimentMetric, ExperimentReport, SceneRevision
from services.feedback.experiment_import import observations
from services.generation import experiment_batch as batch, experiment_delivery as pub, experiments, scene_graph
from services.generation.scene_store import Conflict

RULES = dict(version="completion-72-v1", metric="completion_rate", min_views=1000,
             window_hours=[72,74], publication_span_hours=24, min_gap_pp=3, engagement_floor_pp=-1)


def _pp(a, b):
    return float((Decimal(str(a)) - Decimal(str(b))) * 100)


def decide(rows, *, supported=True):
    """All three planned arms must qualify. Never drop a weak arm to award another."""
    reasons = []
    ordered = sorted((k for k in "ABC" if not rows[k]["missing"]),
                     key=lambda k: -rows[k]["metrics"]["completion_rate"])
    result = dict(ranking=ordered, reasons=reasons, winner=None, relative_pp=None, gap_pp=None, learning=False)
    if not supported:
        reasons.append("仅支持预先指定的 72 小时完播率规则，其他计划只展示原始指标")
    if len(ordered) < 3:
        reasons.append("三版未全部达标，不能剔除缺失版本后另选赢家")
    if reasons:
        return result
    leader, runner = ordered[:2]
    first = rows[leader]["metrics"]
    gap = _pp(first["completion_rate"], rows[runner]["metrics"]["completion_rate"])
    result["gap_pp"] = gap
    if gap < RULES["min_gap_pp"]:
        reasons.append("并列或领先不足 3 个百分点")
    if rows["R"]["missing"]:
        reasons.append("没有可比原片，仅可展示三版内排名")
        if gap >= RULES["min_gap_pp"]:
            result["group_leader"] = leader
        return result
    base = rows["R"]["metrics"]
    relative = {k:_pp(rows[k]["metrics"]["completion_rate"],base["completion_rate"]) for k in ordered}
    result["relative_pp"] = relative
    if relative[leader] < 0:
        reasons.append("领先版本完播率低于原片")
    if _pp(first["engagement_rate"],base["engagement_rate"]) < RULES["engagement_floor_pp"]:
        reasons.append("互动率相对原片下降超过 1 个百分点")
    if not reasons:
        result["winner"] = leader
        result["learning"] = rows[leader]["single_factor"]
        if not result["learning"]:
            reasons.append("开头与接续组合或多因素变化，不能归为单节点偏好")
    return result


def _select(exp, label, pubs, history):
    excluded = []
    entrants = []
    for p in pubs:
        if p.label != label:
            continue
        why = None
        if p.status != "bound":
            why = "待绑定或已撤回、删帖"
        elif (p.platform,p.account) != (exp.platform,exp.account):
            why = "非计划平台或账号"
        elif not p.details["primary"]:
            why = "非主发布"
        elif p.details["traffic_type"] != exp.traffic_type:
            why = "流量类型与计划不同"
        if why:
            excluded.append(dict(id=p.id, reason=why))
        else:
            entrants.append(p)
    row = dict(excluded=excluded, missing=[], metrics=None, publication=None, snapshot=None)
    if len(entrants) != 1:
        row["missing"].append("请绑定唯一且符合计划的主发布")
        return row
    p, = entrants
    row["publication"] = pub.serialize(p)
    start = pub.utc(p.published_at)
    for instant, s in sorted(history.get(p.id,{}).items()):
        if not timedelta(hours=72) <= instant-start <= timedelta(hours=74):
            continue
        if any(s.metrics.get(key) is None for key in ("views","completion_rate","engagement_rate")):
            continue
        row.update(metrics=s.metrics, snapshot=dict(id=s.id, import_id=s.import_id, revision=s.revision,
                   line=s.line_no, observed_at=instant.isoformat(), observed_source=s.observed_source,
                   imported_at=pub.utc(s.created_at).isoformat()))
        if s.metrics["views"] < RULES["min_views"]:
            row["missing"].append("首份有效快照播放不足 1000")
        break
    else:
        row["missing"].append("缺发布后 72–74 小时内含播放、完播和互动的快照")
    return row


def _comparable(rows):
    def signature(r):
        p = r["publication"]
        return (p["title"],p["cover"],p["channel"],p["conditions"],p["manifest"]["simulated"],
                r["metrics"]["engagement_source"] if r["metrics"] else None)

    def span(group):
        times = [pub.utc(datetime.fromisoformat(r["publication"]["published_at"])) for r in group]
        return max(times) - min(times) > timedelta(hours=24)

    group = [rows[k] for k in "ABC" if not rows[k]["missing"]]
    if len(group) < 3:
        return
    if span(group) or len({signature(r) for r in group}) > 1:
        for r in group:
            r["missing"].append("发布时间相差超过 24 小时，或标题、封面、渠道、投放、来源、互动口径不同")
    control = rows["R"]
    if not control["missing"] and (span([*group,control]) or signature(control) != signature(group[0])):
        control["missing"].append("原片发布时间或条件不可比")


async def _production(db, exp, variant, row, batches, actions):
    manifest = (row["publication"] or {}).get("manifest") or {}
    bid = manifest.get("batch_id")
    b = batches.get(bid)
    branch = manifest.get("branch_id",variant.branch_id)
    revision = manifest.get("revision",variant.branch_revision)
    row.update(branch_id=branch, revision=revision, factor=variant.factor, changes=variant.intentional_changes,
               derived=variant.cascade_redos, reused=variant.reused_items, shots=[], single_factor=False)
    rev = await db.get(SceneRevision,(branch,revision))
    if rev and rev.project_id == exp.project_id and rev.workspace_id == exp.workspace_id:
        for sc in scene_graph.included(rev.snapshot):
            for sid in sc["members"]:
                shot = rev.snapshot["shots"][sid]
                take = scene_graph._take(shot) or {}
                whole = sc.get("whole")
                media = whole["assets"][0] if whole else (take.get("media") or {})
                source = whole.get("source") if whole else take.get("used_source")
                row["shots"].append(dict(shot_id=sid, clip_no=shot["clip_no"], visual=shot["visual"],
                                         frame=(source or {}).get("frame"), asset_id=media.get("asset_id"),
                                         sha256=media.get("sha256"), whole=bool(whole)))
    if variant.label == "R":
        row.update(explanation="冻结原片", cost={"known_cny":0,"total_cny":0,"missing":[]})
        return
    affected = [a for a in actions if a.batch_id == bid and variant.label in a.consumers]
    owned = [a for a in affected if a.owner_label == variant.label]
    known = sum((a.settled_cny or Decimal(0)) for a in owned)
    missing = [a.action_key for a in affected if a.state != "done" or a.unverified_cny or
               a.settled_cny is None or (a.receipt or {}).get("additional_risk_cny") or
               (a.kind in ("video","image","post","voice") and not
                ((a.receipt or {}).get("dry_voice" if a.kind=="voice" else "media") or {}).get("sha256"))]
    quote = b.quote_snapshot["variants"][variant.label] if b else {}
    if not quote or set(quote["action_keys"]) != {a.action_key for a in affected}:
        missing.append("缺少匹配的动作回执")
    if quote:
        row["reused"] = quote["reused_items"]
        for item in row["reused"]:
            if item["kind"] in ("video","whole_scene_video","dry_voice","frame") and not item.get("sha256"):
                missing.append(f"缺少复用素材回执：{item['kind']}")
    row["cost"] = dict(known_cny=float(known) if owned else None, total_cny=None if missing else float(known),
                       missing=missing, shared=[a.action_key for a in affected if a.owner_label != variant.label])
    change = (variant.intentional_changes or [{}])[0]
    composite = bool(variant.cascade_redos) or sum(a.kind=="video" for a in affected)>1
    if variant.factor == "opening_shot":
        explanation = "开头与接续组合" if composite else f"镜头 {change.get('clip_no')} 画面"
    else:
        explanation = "首句旁白（字幕随之改变）" if variant.factor=="hook" else "背景音乐（混音随之改变）"
    row["explanation"] = explanation
    row["single_factor"] = len(variant.intentional_changes)==1 and not composite and bool(row["shots"])


async def _calculate(db, exp, variants):
    pubs = await pub.publications(db, exp)
    history, _ = await observations(db, exp, pubs)
    scope = dict(experiment_id=exp.id, workspace_id=exp.workspace_id, project_id=exp.project_id)
    batches = {b.id:b for b in (await db.execute(select(ExperimentBatch).filter_by(**scope))).scalars()}
    actions = list((await db.execute(select(ExperimentBatchAction).filter_by(**scope)
                                    .order_by(ExperimentBatchAction.seq))).scalars())
    rows = {}
    for label in "RABC":
        row = _select(exp,label,pubs,history)
        await _production(db,exp,variants[label],row,batches,actions)
        rows[label] = row
    # A planned single change is not evidence of single-factor execution.
    # Verify the actual cut against R, including the sequence of reused takes.
    def cut(row):
        return [(s["shot_id"], s["sha256"]) for s in row["shots"]]

    original = cut(rows["R"])
    for label in "ABC":
        arm = rows[label]
        actual = cut(arm)
        opening = arm["factor"] == "opening_shot"
        if (not original or len(actual) != len(original) or
                any(not sha for _, sha in original + actual) or
                (opening and (actual[0][0] != original[0][0] or actual[1:] != original[1:])) or
                (not opening and actual != original)):
            arm["single_factor"] = False
            arm["explanation"] = "开头与接续组合" if opening else "画面复用证据不足或存在额外变化"
        elif opening and actual == original:
            arm["single_factor"] = False
            arm["explanation"] = "首镜素材与原片相同"
    _comparable(rows)
    choice = decide(rows, supported=(exp.primary_metric=="completion_rate" and exp.window_hours==72
                                     and exp.rule_version==experiments.RULE_VERSION))
    leader = choice["winner"]
    suggested = None
    if leader and choice["learning"]:
        change = rows[leader]["changes"][0]
        after = change.get("after")
        example = after.get("track_id") if isinstance(after,dict) else after
        suggested = f"同账号同类选题可优先试用{rows[leader]['explanation']}：{str(example or '')[:160]}"
    measured = {k:r["metrics"]["views"] for k,r in rows.items() if r["metrics"]}
    # Include revoked and superseded record identities so undo never silently
    # reactivates a previously approved report, even when numbers match again.
    lineage = (await db.execute(select(ExperimentMetric.id, ExperimentMetric.revoked)
                               .filter_by(experiment_id=exp.id).order_by(ExperimentMetric.id))).all()
    report = dict(experiment_id=exp.id, name=exp.name, rules=RULES, plan_version=exp.rule_version,
                  platform=exp.platform, account=exp.account, primary_metric=exp.primary_metric,
                  traffic_type=exp.traffic_type, rows=rows, decision=choice, suggestion=suggested,
                  most_views=[k for k,v in measured.items() if v==max(measured.values())],
                  simulated=exp.is_simulated or any(p.manifest["simulated"] for p in pubs),
                  limitation="仅描述同账号下的观察关联，不证明因果或统计显著性。")
    report["evidence_hash"] = pub.digest([report,[(p.id,p.version) for p in pubs],[list(r) for r in lineage]])
    return report


def _snapshot(row):
    expired = row.expires_at is not None and pub.utc(row.expires_at) <= datetime.now(timezone.utc)
    return dict(id=row.id, frozen_at=pub.utc(row.created_at).isoformat(), actor=row.actor,
                invalidated=row.invalidated, approval=row.approval, expired=expired, scope=row.scope,
                report=row.report, can_manage=row.actor==pub.actor())


async def read(pid,eid):
    async with connection.get_session_factory()() as db:
        _, exp, variants = await batch._load_experiment_bundle(db,pid,eid,lock_project=True)
        current = await _calculate(db, exp, variants)
        frozen = (await db.execute(select(ExperimentReport).filter_by(
            workspace_id=exp.workspace_id,experiment_id=eid
        ).order_by(ExperimentReport.created_at.desc(),ExperimentReport.id.desc()))).scalars()
        events = (await db.execute(select(ExperimentAudit).filter_by(experiment_id=eid)
                                   .where(ExperimentAudit.operation.startswith("approve:") |
                                          ExperimentAudit.operation.startswith("revoke:"))
                                   .order_by(ExperimentAudit.created_at))).scalars()
        return dict(current=current, history=[_snapshot(f) for f in frozen],
                    audit=[dict(actor=e.actor,at=pub.utc(e.created_at).isoformat(),**e.details) for e in events])


class Freeze(pub.Command):
    evidence_hash: str = Field(min_length=64,max_length=64)


async def freeze(pid,eid,req):
    async with connection.get_session_factory()() as db:
        _, exp, variants = await batch._load_experiment_bundle(db,pid,eid,lock_project=True)
        key, prior = await pub.replay(db,exp,"freeze",req)
        if prior:
            return prior
        if pub.actor() != exp.actor:
            raise Conflict("仅实验创建者可冻结证据")
        report = await _calculate(db,exp,variants)
        if req.evidence_hash != report["evidence_hash"]:
            raise Conflict("实验数据已变化，请重新计算报告")
        row = (await db.execute(select(ExperimentReport).filter_by(experiment_id=eid,
                               evidence_hash=req.evidence_hash))).scalar_one_or_none()
        if not row:
            row = ExperimentReport(id=uuid4().hex[:16].upper(),workspace_id=exp.workspace_id,experiment_id=eid,
                                   evidence_hash=req.evidence_hash,actor=pub.actor(),report=report)
            db.add(row)
        return await pub.finish(db,exp,"freeze",req,key,{"id":row.id})


class Review(pub.Command):
    reason: str = Field(min_length=1,max_length=300)
    category: str = Field(default="",max_length=80)
    style: str = Field(default="",max_length=80)
    valid_days: int = Field(default=90,ge=1,le=365)


async def review(pid,eid,rid,operation: Literal["approve","revoke"],req):
    if operation=="approve" and not experiments.insight_enabled():
        raise LookupError("当前工作区未开放实验经验")
    async with connection.get_session_factory()() as db:
        _, exp, variants = await batch._load_experiment_bundle(db,pid,eid,lock_project=True)
        row = (await db.execute(select(ExperimentReport).filter_by(id=rid,experiment_id=eid,
                               workspace_id=exp.workspace_id,actor=pub.actor()).with_for_update())).scalar_one_or_none()
        if not row:
            raise LookupError("未找到本人冻结的报告")
        key, prior = await pub.replay(db,exp,operation+":"+rid,req)
        if prior:
            return prior
        if operation=="approve":
            if not req.category or not req.style:
                raise ValueError("请指定适用品类和风格")
            if (row.invalidated or row.approval!="pending" or not row.report.get("suggestion")
                    or row.evidence_hash != (await _calculate(db,exp,variants))["evidence_hash"]):
                raise Conflict("证据已失效、不可重复批准或没有单因素建议")
            row.scope = dict(category=req.category,style=req.style,platform=exp.platform,account=exp.account)
            row.expires_at = datetime.now(timezone.utc)+timedelta(days=req.valid_days)
            row.approval = "approved"
        else:
            if row.approval!="approved":
                raise Conflict("没有生效中的批准")
            row.approval = "revoked"
        return await pub.finish(db,exp,operation+":"+rid,req,key,dict(id=rid,approval=row.approval),
                                reason=req.reason,scope=row.scope)
