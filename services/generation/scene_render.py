"""Offline-only scene jobs. A confirmed action is never blindly resubmitted."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import subprocess
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from config.settings import get_settings
from db import connection
from db.models import SceneOrder, SceneRevision, UsageCharge, WebAsset
from layers.L3_visual.image_to_video import extract_last_frame
from layers.L3_visual.providers.base import ProviderPendingError
from layers.L3_visual.providers.fake_scene import FakeSceneProvider
from layers.L3_visual.providers.kling_scene import build_scene_payload
from layers.L3_visual.scene_contract import (
    FirstFrame,
    SceneInput,
    SceneSettings,
    Shot,
    SubjectVersion,
    TailSource,
    fingerprint,
)
from services.accounts import context
from services.generation import graph, scene_budget as budget, scene_composition as comp
from services.generation import scene_graph as sg, scene_store as store, subjects
from services.generation.gate import get_generation_queue, QueueBusy
from services.generation.web_notifier import append_project_event

log = logging.getLogger(__name__)
_workers: dict[str, asyncio.Task] = {}


class Stopped(Exception):
    pass


class Unverified(Exception):
    pass


def folder(row):
    root = get_settings().output_dir.resolve()
    # Resume pre-studio journals in place. New files have a project namespace as well.
    legacy = root / "scene_jobs" / row.branch_id / row.id
    project = hashlib.sha256(f"{row.workspace_id}/{row.project_id}".encode()).hexdigest()[:24]
    path = (legacy if legacy.is_dir() else root / "scene_jobs" / project / row.branch_id / row.id).resolve()
    if not path.is_relative_to(root):
        raise ValueError("任务目录不可用")
    path.mkdir(parents=True, exist_ok=True)
    return path


async def locked(db, row):
    return (
        await db.execute(
            select(SceneOrder)
            .filter_by(id=row.id, workspace_id=row.workspace_id, project_id=row.project_id)
            .with_for_update()
        )
    ).scalar_one()


async def event(row):
    await append_project_event(
        row.project_id,
        "scene_order",
        {
            "project_id": row.project_id,
            "branch_id": row.branch_id,
            "revision": row.revision,
            "task_id": row.id,
            "sequence": row.outcome["sequence"],
            "status": row.status,
        },
    )


async def checkpoint(row, *, file=None, receipt=None):
    async with connection.get_session_factory()() as db:
        current = await locked(db, row)
        if current.status != "running":
            raise Stopped()
        if file:
            path = file.resolve()
            if not path.is_relative_to(folder(row)) or not path.is_file():
                raise ValueError("产物不属于当前订单")
            asset = WebAsset(
                project_id=row.project_id,
                kind="scene_image" if path.suffix == ".png" else "scene_video",
                rel_path=path.relative_to(get_settings().output_dir.resolve()).as_posix(),
                title=path.name,
                mime_type="image/png" if path.suffix == ".png" else "video/mp4",
            )
            db.add(asset)
            await db.flush()
            receipt["media"]["asset_id"] = asset.id
        current.actions = deepcopy(row.actions)
        current.outcome = {**current.outcome, "sequence": current.outcome.get("sequence", 0) + 1}
        await db.commit()
        row.outcome = current.outcome
    await event(row)


async def finish(row, status, *, queued_only=False, **details):
    async with connection.get_session_factory()() as db:
        current = await locked(db, row)
        if current.status not in budget.ACTIVE or (queued_only and current.status != "queued"):
            return False
        charge = (
            await db.execute(
                select(UsageCharge)
                .filter_by(workspace_id=current.workspace_id, ref_id=current.id, kind="scene_mock")
                .with_for_update()
            )
        ).scalar_one()
        amount = Decimal(str(current.quote["total_cny"]))
        settled = held = Decimal(0)
        uncertain = False
        actions = deepcopy(current.actions)
        for action in actions:
            limit = Decimal(str(action["limit_cny"]))
            if action["state"] == "ready":
                action["state"] = "released"
            elif action.get("amount_cny") is None and action["state"] in (
                "submitting",
                "submitted",
                "unknown",
            ):
                action["state"] = "unknown"
                held += limit
                uncertain = True
            else:
                settled += min(limit, Decimal(str(action.get("amount_cny", 0))))
                uncertain |= bool(action.get("overrun"))
        charge.amount_cny = min(amount, settled + held)
        charge.status = "unverified" if uncertain else "settled" if settled else "released"
        charge.updated_at = datetime.now(timezone.utc)
        current.actions = actions
        current.status = "unverified" if uncertain else status
        current.outcome = {
            **current.outcome,
            **details,
            "billing_status": charge.status,
            "sequence": current.outcome.get("sequence", 0) + 1,
            "settled_cny": float(settled),
            "unverified_cny": float(held),
            "released_cny": float(amount - charge.amount_cny),
        }
        await db.commit()
        row.status, row.actions, row.outcome = current.status, actions, current.outcome
    await event(row)
    return True


async def cancel(pid, oid):
    async with connection.get_session_factory()() as db:
        row = (await db.execute(budget.orders(pid).filter_by(id=oid).with_for_update())).scalar_one_or_none()
        if not row:
            raise LookupError("订单不存在")
        if row.status in budget.ACTIVE:
            row.outcome = {**row.outcome, "cancel_requested": True}
            await db.commit()
    if await finish(row, "cancelled", queued_only=True):
        worker = _workers.get(oid)
        if worker and worker is not asyncio.current_task():
            worker.cancel()
    return await budget.get(pid, oid)


async def check_current(row):
    if not budget.enabled():
        raise store.Conflict("场景入口已关闭")
    async with connection.get_session_factory()() as db:
        owner = await store._project(db, row.project_id)
        order = await db.get(SceneOrder, row.id)
        if order.outcome.get("cancel_requested"):
            raise Stopped()
        q = row.quote
        options = budget.Options(revision=row.revision, scope=q["scope"], transition=q["transition"])
        plan = (await budget.quotes(db, owner, row.branch_id, q["scene_id"], options, row.id))[q["mode"]]
        if plan.get("quote_id") != q["quote_id"] or plan.get("disabled"):
            raise store.Conflict("素材、费率、工作区或修订已改变")
        left = plan["project_remaining_cny"]
        if left is not None and left < q["total_cny"]:
            raise store.Conflict("项目预算已改变")


async def inputs(row):
    async with connection.get_session_factory()() as db:
        branch = await store._branch(db, row.project_id, row.branch_id)
        rev = await store._revision(db, branch, row.revision)
        assets = {a.id: a for a in await store._assets(db, row.project_id)}
        doc = deepcopy(rev.snapshot)
    return doc, assets


def provider(row):
    return FakeSceneProvider(folder(row) / "provider")


def submit(row, action, contract, frame):
    if contract:
        payload = build_scene_payload(contract, frame.read_bytes())
        return provider(row).submit(payload, contract.render_hash)["data"]["id"]
    return "local-" + action["key"]


async def poll(row, action):
    """Simulated supplier receipt. Download and settlement are deliberately separate."""
    if row.quote["mode"] == "whole_scene" and action["kind"] == "video":
        await provider(row)._outputs(action["task_id"], len(row.quote["steps"][0]["members"]), 3)
    return action["limit_cny"]


def first_frame(row, doc, assets, step, index):
    k = step["members"][0]
    item = doc["shots"][k]
    src = item["source"]
    if "frame" in src:
        return comp.source(item["frames"][src["frame"]], assets)
    if "shot" in src:
        expected = sg.binding(doc, k)
        parent = doc["shots"][src["shot"]]
        take = sg._take(parent)
        media = take["media"] if take else None
        for s in doc["scenes"]:
            if s["whole"] and src["shot"] in s["members"]:
                media = s["whole"]["assets"][0]
        if not media:
            raise ValueError("上游镜头不可用")
        path = folder(row) / f"tail-{index}.jpg"
        extract_last_frame(str(comp.source(media, assets)), str(path))
        if store._hash(path) != expected["sha256"]:
            raise ValueError("尾帧版本已改变")
        return path
    if "frame" in step:
        return comp.source(step["frame"], assets)
    image = next(a["media"] for a in row.actions if a["kind"] == "image" and a["step"] == index)
    return comp.source(image, assets)


def contract_for(row, doc, step, frame, latest):
    items = [doc["shots"][k] for k in step["members"]]
    pids = sorted({pid for item in items for pid in item["refs"]})
    origin = sg.binding(doc, step["members"][0])
    return SceneInput(
        workspace_id=row.workspace_id,
        project_id=row.project_id,
        scene_id=row.quote["scene_id"],
        shots=tuple(
            Shot(shot_id=k, visual=doc["shots"][k]["visual"], seconds=doc["shots"][k]["seconds"])
            for k in step["members"]
        ),
        duration=step["seconds"],
        settings=SceneSettings(config_version=budget.VERSION),
        subjects=tuple(
            SubjectVersion(kind="product", subject_id=p, version=latest[p], authorized=True) for p in pids
        ),
        first_frame=FirstFrame(
            candidate_id=items[0]["source"].get("frame", step.get("frame_key", "offline")),
            sha256=store._hash(frame),
            from_tail=TailSource(shot_id=origin["shot"], video_version=origin["version"])
            if "shot" in origin
            else None,
        ),
    )


async def download(row, action, contract, frame):
    if contract:
        result = await provider(row).render(contract, frame.read_bytes(), submitted_id=action["task_id"])
        if len(result.files) != 1:
            raise comp.AlignmentError("多片段不能直接当作整场文件")
        return result.files[0]
    path = folder(row) / f"shot-{action['step']}.mp4"
    duration = row.quote["steps"][action["step"]]["seconds"]
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-v",
            "error",
            "-loop",
            "1",
            "-i",
            str(frame),
            "-t",
            str(duration),
            "-vf",
            "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2,setsar=1",
            "-an",
            "-r",
            "24",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
        timeout=90,
    )
    return path


def apply_video(doc, q, action, latest):
    scene = sg.find_scene(doc, q["scene_id"])
    step = q["steps"][action["step"]]
    if q["mode"] == "whole_scene":
        scene["whole"] = sg.whole_version(
            doc,
            scene,
            action["media"],
            render_id=action["key"],
            input_hash=action["render_hash"],
            source_revision=q["revision"],
            model="offline-kling3",
            parameters={"audio": "off", "resolution": "720p"},
            latest=latest,
        )
        return
    scene["whole"] = None
    k = step["members"][0]
    item = doc["shots"][k]
    for label, take in item["takes"].items():
        if take.get("action_key") == action["key"]:
            item["selected"] = label
            return
    label = str(max(map(int, item["takes"]), default=0) + 1)
    item["takes"][label] = dict(
        media=action["media"],
        source=item["source"],
        used_source=sg.binding(doc, k),
        script=graph.script_version({"scene_summary": item["visual"]}),
        subjects={pid: latest[pid] for pid in item["refs"]},
        model="offline-kling3",
        action_key=action["key"],
    )
    item["selected"] = label


async def receipt(row, action):
    amount = await poll(row, action)
    if amount is None:
        raise Unverified()
    amount = budget.price(amount)
    action.update(state="returned", amount_cny=amount, overrun=amount > action["limit_cny"])
    await checkpoint(row)
    if action["overrun"]:
        raise Unverified()


async def perform(row):
    q = row.quote
    for action in row.actions:
        if action["state"] == "preview":
            raise comp.AlignmentError("时长偏差过大，仅保留预览")
        if action["state"] == "submitting" or action.get("overrun"):
            raise Unverified()
        if action["state"] == "submitted":
            await receipt(row, action)
    await check_current(row)
    doc, assets = await inputs(row)
    latest = subjects.latest_versions([{"id": pid} for pid in doc["subjects"]])
    root = folder(row)
    plan = None
    if q["mode"] == "compose":
        paths, plan = await asyncio.to_thread(comp.timeline, doc, assets, q["transition"])
    elif q["mode"] == "per_shot":
        sg.find_scene(doc, q["scene_id"])["whole"] = None

    for action in row.actions:
        kind, i = action["kind"], action["step"]
        if action["state"] == "done":
            if kind == "video":
                comp.source(action["media"], assets)
                apply_video(doc, q, action, latest)
            continue
        step = q["steps"][i] if not plan else None
        contract = frame = path = None
        if kind == "video":
            frame = await asyncio.to_thread(first_frame, row, doc, assets, step, i)
            with Image.open(frame) as image:
                image.verify()
            digest = store._hash(frame)
            if action.get("frame_hash", digest) != digest:
                raise store.Conflict("首帧已变化")
            action["frame_hash"] = digest
            action["input_source"] = sg.binding(doc, step["members"][0])
            if q["mode"] == "whole_scene":
                contract = contract_for(row, doc, step, frame, latest)
                build_scene_payload(contract, frame.read_bytes())
                action["render_hash"] = contract.render_hash
        if action["state"] == "ready":
            await check_current(row)
            action.update(state="submitting")
            await checkpoint(row)
            task = submit(row, action, contract, frame)
            if not task:
                raise Unverified()
            action.update(task_id=task, state="submitted")
            await checkpoint(row)
            await receipt(row, action)
        if kind == "image":
            path = root / f"first-{i}.png"
            color = hashlib.sha256(doc["shots"][step["members"][0]]["visual"].encode()).hexdigest()[:6]
            Image.new("RGB", (720, 1280), "#" + color).save(path)
            action["media"] = {"sha256": store._hash(path)}
        elif kind == "video":
            path = await download(row, action, contract, frame)
            if not path.resolve().is_relative_to(root):
                raise ValueError("不属于当前订单")
            try:
                measured = await asyncio.to_thread(comp.probe, path, step["seconds"], silent=True)
            except comp.DurationMismatch as exc:
                action.update(state="preview", media={"sha256": store._hash(path), "measured": exc.measured})
                await checkpoint(row, file=path, receipt=action)
                raise
            tail = root / f"out-{i}.jpg"
            await asyncio.to_thread(extract_last_frame, str(path), str(tail))
            action["media"] = dict(sha256=store._hash(path), tail=store._hash(tail), measured=measured)
        elif kind == "voice":
            await asyncio.to_thread(comp.prepare_audio, root, plan)
        elif kind == "captions":
            comp.captions(root, plan)
        elif kind == "post":
            if not (root / "speech.wav").exists():
                await asyncio.to_thread(comp.prepare_audio, root, plan)
            try:
                path = await asyncio.to_thread(comp.compose, root, paths, plan)
            except comp.DurationMismatch as exc:
                path = root / "preview.mp4"
                action.update(state="preview", media={"sha256": store._hash(path), "measured": exc.measured})
                await checkpoint(row, file=path, receipt=action)
                raise
            action["media"] = dict(sha256=store._hash(path), measured=plan["measured"])
            action["timeline"] = plan
        elif kind == "review":
            action["review"] = "offline_only"
        action["state"] = "done"
        await checkpoint(row, file=path, receipt=action)
        if path:
            async with connection.get_session_factory()() as db:
                asset = await db.get(WebAsset, action["media"]["asset_id"])
                assets[asset.id] = asset
        if kind == "video":
            apply_video(doc, q, action, latest)
    result = (
        {"final": row.actions[-1]["media"]}
        if plan
        else sg.render_version(doc, sg.find_scene(doc, q["scene_id"]))
    )
    await finish(row, "completed", result=result)


async def run(row, ticket):
    _workers[row.id] = asyncio.current_task()
    try:
        async with get_generation_queue().run(ticket):
            async with connection.get_session_factory()() as db:
                active = await locked(db, row)
                if active.status not in budget.ACTIVE:
                    return
                active.status = "running"
                active.outcome = {**active.outcome, "sequence": active.outcome.get("sequence", 0) + 1}
                await db.commit()
                row = active
            await event(row)
            try:
                await perform(row)
            except Stopped:
                await finish(row, "cancelled")
            except Unverified:
                await finish(row, "unverified", error="供应商用量未知或超出报价，已停止后续动作")
            except ProviderPendingError:
                async with connection.get_session_factory()() as db:
                    active = await locked(db, row)
                    active.status = "pending"
                    active.outcome = {**active.outcome, "sequence": active.outcome.get("sequence", 0) + 1}
                    await db.commit()
                await event(active)
            except comp.AlignmentError as exc:
                await finish(
                    row,
                    "preview_only",
                    error=str(exc),
                    previews=[
                        a["media"] for a in row.actions if a.get("media") and a["kind"] in ("video", "post")
                    ],
                )
            except store.Conflict as exc:
                await finish(row, "expired", error=str(exc))
            except Exception:
                log.exception("scene order %s stopped", row.id)
                await finish(row, "failed", error="动作失败，已停止。请核对回执与已返回素材")
    finally:
        _workers.pop(row.id, None)


async def resume(pid, oid):
    async with connection.get_session_factory()() as db:
        row = (await db.execute(budget.orders(pid).filter_by(id=oid))).scalar_one_or_none()
        if not row:
            raise LookupError("订单不存在")
        if row.status != "pending":
            raise store.Conflict("只有等待回执的订单可以重新查询")
        try:
            ticket = get_generation_queue().claim(pid, row.workspace_id, "查询场景任务")
        except QueueBusy:
            raise store.Conflict("项目正在执行任务") from None
        return row, ticket


async def recover():
    """Startup only. Jobs with supplier IDs resume by query. No task ID after submit means unknown."""
    async with connection.get_session_factory()() as db:
        rows = (
            (await db.execute(select(SceneOrder).where(SceneOrder.status.in_(budget.ACTIVE)))).scalars().all()
        )
    for row in rows:
        if (row.quote or {}).get("parent_hold"):
            continue
        token = context.set_current(context.Principal(row.workspace_id))
        try:
            if row.status == "queued":
                await finish(row, "interrupted")
            else:
                await run(row, get_generation_queue().claim(row.project_id, row.workspace_id, "场景恢复"))
        finally:
            context.reset_current(token)


class Select(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    revision: int = Field(ge=1)
    order_id: str
    request_id: str = Field(min_length=1, max_length=80)


def selection_inputs(doc, sid):
    # Outputs can be switched without invalidating a sibling candidate.
    if sid is None:
        return sg.cut_inputs(doc)
    scene = sg.find_scene(doc, sid)
    inputs = []
    for k in scene["members"]:
        item = doc["shots"][k]
        source = item["source"]
        binding = sg.binding(doc, k) if source.get("shot") not in scene["members"] else source
        inputs.append([k, item["visual"], item["seconds"], item["refs"], binding])
    return inputs


async def select_candidate(pid, bid, request: Select):
    async with connection.get_session_factory()() as db:
        await store._project(db, pid, lock=True)
        branch = await store._branch(db, pid, bid)
        prior = (
            await db.execute(select(SceneRevision).filter_by(branch_id=bid, request_id=request.request_id))
        ).scalar_one_or_none()
        if prior:
            if prior.request_hash != fingerprint(request.model_dump()):
                raise store.Conflict("请求 ID 已使用")
            return await store._view(db, branch, await store._revision(db, branch, prior.revision))
        order = (
            await db.execute(budget.orders(pid).filter_by(id=request.order_id, branch_id=bid))
        ).scalar_one_or_none()
        if not order:
            raise LookupError("候选不属于当前分支")
        await store.editable(db, branch)
        if order.status != "completed" or request.revision != branch.head:
            raise store.Conflict("候选不可用或编排已更新")
        rev = await store._revision(db, branch, branch.head)
        doc = deepcopy(rev.snapshot)
        latest = subjects.latest_versions([{"id": pid} for pid in doc["subjects"]])
        q = order.quote or {}
        if q.get("parent_hold"):
            raise store.Conflict("该记录属于实验批量渲染动作明细（只读溯源），请前往发布实验面板查看或采用成片")
        original = await store._revision(db, branch, order.revision)
        sid = q.get("scene_id")
        if fingerprint({"snapshot": original.projection["hash"], "subjects": latest}) != q[
            "input_hash"
        ] or selection_inputs(doc, sid) != selection_inputs(original.snapshot, sid):
            raise store.Conflict("输入已改变，请先恢复对应修订")
        assets = {a.id: a for a in await store._assets(db, pid)}
        if sid is not None:
            scene = sg.find_scene(doc, sid)
            scene["whole"] = (
                None if q["mode"] == "per_shot" else sg.find_scene(original.snapshot, sid)["whole"]
            )
            for k in scene["members"]:
                if q["mode"] == "per_shot":
                    doc["shots"][k]["selected"] = original.snapshot["shots"][k]["selected"]
        for action in order.actions:
            if "media" in action:
                await asyncio.to_thread(comp.source, action["media"], assets)
            if action["kind"] == "video":
                apply_video(doc, q, action, latest)
            if action["kind"] == "post":
                doc.update(final=action["media"], cut=sg.cut_inputs(doc))
        inspected = await asyncio.to_thread(store._inspect, deepcopy(doc), list(assets.values()))
        if sid is None:
            invalid = not sg.cut_ready(doc, inspected) or "final" in inspected["planned"]
        else:
            invalid = any(
                e.get("scene_id") == sid or e.get("shot_id") in scene["members"] for e in inspected["errors"]
            )
            invalid |= any(
                node in inspected["planned"]
                for node in ["scene:" + sid, *("shot:" + k for k in scene["members"])]
            )
        if invalid:
            raise store.Conflict("选用素材已失效，请重新核对")
        return await store._append(db, branch, request, doc, "select_result", branch.head)
