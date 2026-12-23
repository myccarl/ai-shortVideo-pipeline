"""5c offline quotes and atomic confirmations. No live price or transport."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from config.settings import get_settings
from db import connection
from db.models import ExperimentBatch, SceneOrder, TakeBatch, Workspace
from layers.L3_visual.scene_contract import fingerprint, Shot
from layers.L3_visual.providers.kling_scene import encode_shots
from services.accounts import context, usage
from services.generation import scene_graph as sg, scene_store as store, subjects, take_budget
from services.generation.fakes import is_fake_pipeline_enabled
from services.generation.scene_composition import source
from services.generation.gate import get_generation_queue, QueueBusy

ACTIVE = ("queued", "running", "pending")
VERSION = "offline-1"
price = take_budget.price


class Options(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    revision: int = Field(ge=1)
    scope: Literal["refresh", "new"] = "refresh"
    transition: Literal["cut", "fade"] = "cut"


class Confirm(Options):
    scene_id: str | None = None
    mode: Literal["per_shot", "whole_scene", "compose"]
    request_id: str = Field(min_length=1, max_length=80, pattern=r"^\S+$")
    quote_id: str = Field(min_length=64, max_length=64)
    input_hash: str = Field(min_length=64, max_length=64)
    version: str
    maximum_cny: float = Field(ge=0, allow_inf_nan=False)


def enabled():
    allowed = get_settings().scene_render_workspaces.split(",")
    return (
        store.enabled()
        and is_fake_pipeline_enabled()
        and context.current_workspace() in {x.strip() for x in allowed if x.strip()}
    )


def orders(pid):
    return select(SceneOrder).filter_by(workspace_id=context.current_workspace(), project_id=pid)


def public(row):
    return dict(
        order_id=row.id,
        branch_id=row.branch_id,
        revision=row.revision,
        status=row.status,
        quote=row.quote,
        actions=row.actions,
        **row.outcome,
    )


async def get(pid, oid):
    async with connection.get_session_factory()() as db:
        row = (await db.execute(orders(pid).filter_by(id=oid))).scalar_one_or_none()
        if not row:
            raise LookupError("场景订单不存在")
        return public(row)


def spendable_cents(amount: Decimal | float) -> int:
    """An integral-cent purchase must fit the *unrounded* available amount."""
    # 4c histories and other workspace charges may carry fractions of a cent.
    # Only project the final balance to whole spendable cents, never its debits.
    return int(Decimal(str(amount)) * 100)


async def funds(db, owner, exclude=None, exclude_batch=None):
    review = await store._review(db, owner)
    spent = Decimal(str(review.get("spent_cny") or 0))
    reserved = Decimal("0")
    if review.get("enriched_clips") and not review.get("final_version") and not review.get("composed_from"):
        reserved += Decimal(str(take_budget.pending_cost(review, review.get("video_provider"), False)))
    for batch in (
        await db.execute(select(TakeBatch).filter_by(project_id=owner.id, workspace_id=owner.workspace_id))
    ).scalars():
        if batch.status in take_budget.ACTIVE:
            reserved += Decimal(str(batch.quote["total_cny"]))
        else:
            known = Decimal(str(review.get("accounted_takes", {}).get(batch.id, 0)))
            paid = Decimal(str(batch.outcome.get("settled_cny", 0)))
            spent += max(Decimal(0), paid - known)
    scene_spent, scene_reserved = await take_budget.scene_totals(db, owner.id, exclude)
    batch_spent, batch_reserved = await take_budget.experiment_batch_totals(db, owner.id, exclude_batch)
    spent += scene_spent + batch_spent
    reserved += scene_reserved + batch_reserved
    limit = Decimal(str(get_settings().project_budget_cny))
    ws = await db.get(Workspace, owner.workspace_id)
    left = None
    if ws and ws.monthly_budget_cny is not None:
        left = max(0, ws.monthly_budget_cny - await usage._spent(db, owner.workspace_id))
    return dict(
        history_cny=price(spent),
        reserved_cny=price(reserved),
        project_remaining_cny=spendable_cents(max(0, limit - spent - reserved)) / 100 if limit else None,
        workspace_remaining_cny=spendable_cents(left) / 100 if left is not None else None,
        disabled=bool(ws and ws.disabled),
    )


def rates():
    cfg = get_settings()
    return dict(
        per_shot=cfg.kling30_usd_per_sec,
        whole_scene=cfg.scene_mock_whole_usd_per_sec,
        exchange=cfg.usd_cny_rate,
        image=cfg.image_cost_cny,
        check=cfg.frame_review_call_cost_cny,
        review=cfg.vl_critic_cost_cny,
        voice=cfg.tts_cost_cny_per_char,
        post=cfg.vl_critic_cost_cny,
    )


def affordable(plan, total):
    return not plan["disabled"] and all(
        plan[key] is None or total <= plan[key]
        for key in ("workspace_remaining_cny", "project_remaining_cny")
    )


def _steps(doc, s, mode, scope, report):
    shots, members = doc["shots"], s["members"]
    if mode == "whole_scene":
        if not 2 <= len(members) <= 6:
            raise ValueError("整场只支持 2–6 镜")
        parts = tuple(
            Shot(shot_id=k, seconds=shots[k]["seconds"], visual=shots[k]["visual"]) for k in members
        )
        encode_shots(parts)
        if not 3 <= sum(p.seconds for p in parts) <= 15:
            raise ValueError("整场时长须为 3–15 秒")
        if any(
            shots[k]["source"] and shots[k]["source"].get("shot") != members[i - 1]
            for i, k in enumerate(members)
            if i
        ):
            raise ValueError("中间镜头指定了独立首帧或其他上游")
        units = [(members, scope == "new" or not s["whole"] or "scene:" + s["id"] in report["planned"])]
    else:
        if s["whole"]:
            s["whole"] = None
            report = {**report, **sg.analyze(doc, report["latest"], set(report["unavailable_assets"]))}
        units = []
        for k in members:
            item = shots[k]
            redo = scope == "new" or "shot:" + k in report["planned"] or not sg._take(item)
            if redo and (type(item["seconds"]) is not int or not 3 <= item["seconds"] <= 15):
                raise ValueError("逐镜时长须为 3–15 整秒")
            units.append(([k], redo))
    steps = []
    for keys, redo in units:
        k = keys[0]
        source = shots[k]["source"]
        if "frame" in source and source["frame"] in report["unavailable_assets"]:
            raise ValueError("首帧不可用")
        if "shot" in source and source["shot"] not in members:
            parent = next(g for g in doc["scenes"] if source["shot"] in g["members"])
            node = "scene:" + parent["id"] if parent["whole"] else "shot:" + source["shot"]
            if (
                node in report["planned"]
                or sg.binding(doc, k).get("missing")
                or any(e.get("scene_id") == parent["id"] for e in report["errors"])
            ):
                raise ValueError("请先更新所接续的上游场景")
        if (
            "shot" in source
            and source["shot"] in members
            and source["shot"] not in members[: members.index(k)]
        ):
            raise ValueError("镜头接续顺序与播放顺序冲突，请先调整")
        src = "tail" if "shot" in source else "picked" if "frame" in source else "fresh"
        steps.append(
            dict(members=keys, seconds=sum(shots[j]["seconds"] for j in keys), source=src, reuse=not redo)
        )
    return steps


def check_scene_material_availability(doc: dict, s: dict, report: dict) -> str | None:
    """Single source of truth for scene material availability, shared by quote and experiment preview."""
    if any(e.get("shot_id") in s["members"] and e["code"] != "missing_version" for e in report["errors"]):
        return "引用已失效，请先核对素材和主体"
    if any(e.get("scene_id") == s["id"] and e.get("asset_id") for e in report["errors"]):
        return "场景视频不可用，不能自动补购"
    for k in s["members"]:
        item = doc["shots"][k]
        if any(pid not in report["latest"] for pid in item["refs"]):
            return "缺少主体版本"
        take = sg._take(item)
        if take and (not take["media"] or take["media"]["asset_id"] in report["unavailable_assets"]):
            return "已选视频不可用，不能自动补购"
        if not item["visual"].strip():
            return "缺少镜头描述"
    return None


def plan(pid, bid, sid, rev, opts, mode, report, balances):
    doc = deepcopy(rev.snapshot)
    card = rates()
    actions = []
    totals = dict(image=0, video=0, review=0, retry=0, voice=0, captions=0, post=0)

    def add(kind, amount, index=0):
        amount = price(amount)
        actions.append(dict(kind=kind, step=index, limit_cny=amount))
        totals[kind] = price(totals[kind] + amount)

    if mode == "compose":
        if doc.get("bgm"):
            raise ValueError("当前合成入口尚不支持背景音乐混音（待 6b 开放），请先清除 BGM 意向后再合成")
        if not sg.cut_ready(doc, report):
            raise ValueError("存在缺失或过期镜头，请先选用有效版本")
        steps = []
        chars = sum(len(doc["shots"][k]["narration"]) for s in sg.included(doc) for k in s["members"])
        if chars:
            add("voice", card["voice"] * chars)
            add("captions", 0)
        add("post", card["post"])
    else:
        s = sg.find_scene(doc, sid)
        unavailable = check_scene_material_availability(doc, s, report)
        if unavailable:
            raise ValueError(unavailable)
        steps = _steps(doc, s, mode, opts.scope, report)
        for i, step in enumerate(steps):
            step["shots"] = [
                {"id": k, "clip_no": doc["shots"][k]["clip_no"], "seconds": doc["shots"][k]["seconds"]}
                for k in step["members"]
            ]
            if step["reuse"]:
                continue
            if step["source"] == "fresh":
                key = step["members"][0]
                shot = doc["shots"][key]
                step["frame_key"] = fingerprint(
                    dict(
                        version=VERSION,
                        shot=key,
                        visual=shot["visual"],
                        character=shot.get("character"),
                        subjects={p: report["latest"].get(p) for p in shot["refs"]},
                    )
                )
                shared = report["shared"].get(step["frame_key"])
                if shared:
                    step.update(source="shared", frame=shared)
            if step["source"] == "fresh":
                add("image", card["image"], i)
                add("review", card["check"], i)
            video = Decimal(str(card[mode])) * Decimal(str(card["exchange"])) * step["seconds"]
            if price(video) <= 0:
                raise ValueError("模拟费率未配置")
            add("video", video, i)
            add("review", card["review"], i)
    for i, step in enumerate(steps):
        step["cost_cny"] = price(sum(a["limit_cny"] for a in actions if a["step"] == i))
    data = dict(
        version=VERSION,
        offline=True,
        workspace_id=context.current_workspace(),
        project_id=pid,
        branch_id=bid,
        scene_id=sid,
        revision=rev.revision,
        scope=opts.scope,
        mode=mode,
        transition=opts.transition,
        audio="off",
        resolution="720p",
        retry_limit=0,
        rates=card,
        input_hash=fingerprint({"snapshot": rev.projection["hash"], "subjects": report["latest"]}),
        steps=steps,
        actions=actions,
        breakdown_cny=totals,
        total_cny=price(sum(totals.values())),
    )
    return {
        **data,
        "quote_id": fingerprint(data),
        **balances,
        "affordable": affordable(balances, data["total_cny"]),
    }


async def shared_frames(db, pid):
    """Only reuse completed offline frames from this project, including sibling branches."""

    query = orders(pid).filter_by(status="completed").order_by(SceneOrder.created_at.desc())
    frames = {}
    assets = None
    for row in (await db.execute(query)).scalars():
        for a in row.actions:
            if a["kind"] != "image" or a["state"] != "done":
                continue
            key = row.quote["steps"][a["step"]].get("frame_key")
            if not key or key in frames:
                continue
            if assets is None:
                assets = {a.id: a for a in await store._assets(db, pid)}
            try:
                await asyncio.to_thread(source, a["media"], assets)
            except (OSError, ValueError):
                continue
            frames[key] = a["media"]
    return frames


async def quotes(db, owner, bid, sid, opts, exclude=None):
    branch = await store._branch(db, owner.id, bid)
    if branch.archived:
        raise store.Conflict("分支已归档，请先恢复")
    if branch.head != opts.revision:
        raise store.Conflict("编排已变化，请重新报价")
    rev = await store._revision(db, branch, branch.head)
    report = await store._view(db, branch, rev)
    report["latest"] = subjects.latest_versions([{"id": pid} for pid in rev.snapshot["subjects"]])
    balances = await funds(db, owner, exclude)
    if sid is not None:
        s = sg.find_scene(rev.snapshot, sid)
        needs_frame = any(not rev.snapshot["shots"][k]["source"] for k in s["members"])
        report["shared"] = await shared_frames(db, owner.id) if needs_frame else {}
    result = {}
    for mode in ("per_shot", "whole_scene") if sid is not None else ("compose",):
        try:
            result[mode] = plan(owner.id, bid, sid, rev, opts, mode, report, balances)
        except ValueError as exc:
            result[mode] = {"unavailable": str(exc), "affordable": False}
    if sid is not None and all("quote_id" in q for q in result.values()):
        combined = price(sum(q["total_cny"] for q in result.values()))
        # A shared first frame and its check are bought once. Requote path two after path one.
        both_new = all(
            q["steps"][0].get("frame_key") and q["steps"][0]["source"] == "fresh" for q in result.values()
        )
        savings = price(sum(a["limit_cny"] for a in result["whole_scene"]["actions"][:2])) if both_new else 0
        combined = price(combined - savings)
        result["combined"] = {
            "total_cny": combined,
            "shared_cny": savings,
            "affordable": affordable(balances, combined),
        }
    return result


async def preview(pid, bid, sid, opts):
    if not enabled():
        raise LookupError("场景模拟未启用")
    async with connection.get_session_factory()() as db:
        return await quotes(db, await store._project(db, pid), bid, sid, opts)


async def reserve(pid, bid, request: Confirm):
    if not enabled():
        raise LookupError("场景模拟未启用")
    digest = fingerprint({"branch": bid, "body": request.model_dump()})
    async with usage.reservation_lock, connection.get_session_factory()() as db:
        # Global lock order (P1-02): Workspace -> WebProject -> SceneOrder.
        from db.models import Workspace
        ws_id = context.current_workspace()
        await db.execute(select(Workspace).where(Workspace.id == ws_id).with_for_update())
        owner = await store._project(db, pid, lock=True)
        existing = (
            await db.execute(orders(pid).filter_by(request_id=request.request_id))
        ).scalar_one_or_none()
        if existing:
            if existing.request_hash != digest:
                raise store.Conflict("相同请求 ID 的参数不一致")
            return existing, None
        if (await db.execute(orders(pid).where(SceneOrder.status.in_(ACTIVE)))).scalars().first():
            raise store.Conflict("项目已有未结束的场景订单")
        quote = (await quotes(db, owner, bid, request.scene_id, request)).get(request.mode)
        if (
            not quote
            or quote.get("quote_id") != request.quote_id
            or request.input_hash != quote.get("input_hash")
            or request.version != VERSION
        ):
            raise store.Conflict("报价、输入或费率已变化，请重新确认")
        amount = quote["total_cny"]
        if not quote["affordable"] or request.maximum_cny < amount:
            raise usage.QuotaExceeded("确认上限、项目预算或工作区余额不足")
        oid = uuid4().hex
        row = SceneOrder(
            id=oid,
            workspace_id=owner.workspace_id,
            project_id=pid,
            branch_id=bid,
            revision=request.revision,
            request_id=request.request_id,
            request_hash=digest,
            status="queued",
            quote={**quote, "confirmed_cny": request.maximum_cny},
            outcome={},
            actions=[dict(a, key=f"{oid}-{i}", state="ready") for i, a in enumerate(quote["actions"])],
        )
        queue = get_generation_queue()
        try:
            ticket = queue.claim(pid, owner.workspace_id, "场景模拟")
        except QueueBusy:
            raise store.Conflict("项目正在执行任务") from None
        try:
            await usage.place_hold(
                db,
                owner.workspace_id,
                "scene_mock",
                oid,
                Decimal(str(amount)),
                owner.title,
                context.current(),
            )
            db.add(row)
            await db.commit()
        except BaseException:
            queue.drop(ticket)
            raise
        return row, ticket
