"""Guided product videos: a price for every shot before filming, and a person's decision
whenever a shot came out wrong. The pipeline part is ``pipeline/ecommerce_video/guided.py``.

Decisions are only written to the job's ``decisions.json`` here. The pipeline applies them,
so a click while other shots are still being filmed never races with its manifest.
"""
from __future__ import annotations

import asyncio
import subprocess
import uuid
from contextlib import ExitStack
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from pipeline.ecommerce_video import guided
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.models import Shot, shot_from_dict
from services.accounts import usage
from services.ecom import web_jobs
from services.ecom.web_jobs import EcomJobError

FOOTAGE_MAX_BYTES = 200 * 1024 * 1024
LLM_CALLS = 5  # understanding (text and photos), script, claims check


def _provider(spec: dict) -> str:
    from pipeline.ecommerce_video.visual import resolve_provider

    return resolve_provider(spec.get("provider"))


def estimate(provider: str, seconds: int) -> dict[str, Any]:
    """Before a script exists: a typical plan, replaced by the real quote before filming."""
    from pipeline.ecommerce_video.visual import clip_seconds, resolve_provider

    name = resolve_provider(provider)
    shots = 3 if seconds <= 15 else 5
    each = clip_seconds(name, 4.5)
    ai = shots * Decimal(str(CostLedger.video_cost(each, name))) + (shots - 1) * Decimal(str(CostLedger.image_cost()))
    other = Decimal(str(CostLedger.llm_cost(LLM_CALLS))) + Decimal(str(CostLedger.tts_cost(seconds * 5)))
    # Round the two visible subtotals once, then sum exactly what the customer sees.
    cent = Decimal("0.01")
    ai = ai.quantize(cent, rounding=ROUND_HALF_UP)
    other = other.quantize(cent, rounding=ROUND_HALF_UP)
    return {"ai_seconds": min(shots * each, seconds), "ai": float(ai), "other": float(other),
            "total": float(ai + other)}


def _folder(job_id: str) -> Path:
    return web_jobs.job_dir(job_id)


def _shots(manifest: dict) -> list[Shot]:
    return [shot_from_dict(s) for s in (manifest.get("script") or {}).get("shots") or []]


def _takes(job_id: str, shot: Shot, clips: Path) -> list[dict]:
    out = []
    for number, row in enumerate(shot.video_tasks, start=1):
        if row.get("clip_sha256") and (clips / f"shot{shot.index:02d}_try{number}.mp4").is_file():
            out.append({"take": number, "selected": row["state"] == "received" and bool(shot.clip_path),
                        "url": f"{_url(job_id, shot.index)}/clip?take={number}"})
    return out


@lru_cache(maxsize=256)
def _probe_seconds(path: str, _version: int) -> float | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                             capture_output=True, text=True, timeout=10, check=True).stdout
        return round(float(out), 2)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _fixed_seconds(shot: Shot, clip: Path | None) -> float | None:
    """Length of a bought or filmed clip. Pictures moved locally are remade to fit any line."""
    if clip is None or shot.clip_receipt.get("method") == "ken_burns":
        return None
    return _probe_seconds(str(clip), clip.stat().st_mtime_ns)


def _url(job_id: str, index: int) -> str:
    return f"/api/v1/web/ecom/jobs/{job_id}/shots/{index}"


def view(job_id: str, status: str, state: dict, manifest: dict) -> dict[str, Any]:
    """Everything the four guided screens show, derived from the manifest."""
    from pipeline.ecommerce_video.visual import wants_ai_motion

    base = _folder(job_id)
    decisions = guided.load_decisions(base)
    decided = decisions.get("shots") or {}
    provider = _provider(state.get("spec") or {})
    approved = bool(manifest.get("approved") or decisions.get("approved"))
    spent = float((manifest.get("cost") or {}).get("total") or 0)
    rows, start, to_spend, filming, buying = [], 0.0, 0.0, False, False
    shots = _shots(manifest)
    for shot in shots:
        decision = decided.get(str(shot.index)) or {}
        source = guided.source_of(shot, wants_ai_motion(shot))
        action = decision.get("action")
        if not approved and action in ("ai", "local", "footage"):
            source = action
        text = decision.get("narration") or shot.narration
        price = guided.ai_price(shot, provider, text) if guided.can_use_ai(shot) else None
        clip = web_jobs.resolve_job_file(job_id, shot.clip_path)
        if action and approved:
            step = "decided"
        elif shot.needs:
            step = "needs"
        elif clip:
            step = "done"
        elif status == "running" and approved and shot.frame_path and not filming:
            step, filming = "filming", True
        else:
            step = "waiting"
        paying = action == "retake" if action and approved else source == "ai" and not clip and not shot.needs
        paid_pending = any(r["state"] in ("submitting", "pending") for r in shot.video_tasks)
        buying = buying or paid_pending or bool(paying)
        if paying and price and not paid_pending:
            to_spend += price
        if not shot.audio_path or text != shot.narration:
            to_spend += CostLedger.tts_cost(len(text))
        seconds = guided.speech_seconds(shot, text) + 0.2 + (1.0 if shot is shots[-1] else 0)
        version = (shot.clip_receipt.get("clip_sha256") or "")[:12]
        frame = web_jobs.resolve_job_file(job_id, shot.frame_path)
        rows.append({
            "index": shot.index, "role": shot.role, "type": shot.type, "part": shot.part,
            "narration": text, "onscreen_text": shot.onscreen_text,
            "image_index": shot.image_index, "start": round(start, 1), "seconds": round(seconds, 1),
            "source": source, "ai_price": price, "step": step, "needs": shot.needs, "needs_note": shot.needs_note,
            "score": shot.consistency_score, "takes": _takes(job_id, shot, base / "clips"),
            "clip_url": f"{_url(job_id, shot.index)}/clip?v={version or 'local'}" if clip else "",
            "clip_seconds": _fixed_seconds(shot, clip) if status == "done" else None,
            "frame_url": f"{_url(job_id, shot.index)}/frame?v={frame.stat().st_mtime_ns}" if frame else "",
        })
        start += seconds
    if not approved:
        stage = "quote" if status == "waiting" else "script"
    else:
        stage = "done" if status == "done" else "shoot"
    return {
        "stage": stage, "shots": rows, "seconds": round(start, 1),
        "target_sec": int((state.get("spec") or {}).get("target_sec") or 0), "spent": round(spent, 2),
        "to_spend": round(to_spend, 2), "budget": float((state.get("spec") or {}).get("budget_cny") or 0),
        "max_budget": web_jobs.HARD_BUDGET_CAP_CNY,
        "voice_cny_per_char": CostLedger.tts_cost(1000) / 1000,
        # A finished film being put together again with nothing to film (new lines, another take).
        "remixing": "result" in manifest and not buying,
        "requoted": bool(manifest.get("requoted")),
        # Every answer is in, but the run ended before it could read the last one.
        "can_continue": status == "waiting" and guided.ready(manifest, decisions),
    }


# ── decisions ────────────────────────────────────────────────────────────────


def _load(job_id: str) -> tuple[dict, dict]:
    detail = web_jobs.get_job(job_id)
    if detail is None:
        raise EcomJobError("作业不存在")
    if not detail.get("guided"):
        raise EcomJobError("这条片子不是按引导流程做的，不能逐镜决定")
    return detail, web_jobs._read_json(_folder(job_id) / "manifest.json")


def _shot(manifest: dict, index: int) -> Shot:
    for shot in _shots(manifest):
        if shot.index == index:
            return shot
    raise EcomJobError("没有这个镜头")


def _raise_budget(job_id: str, budget: float | None) -> None:
    if budget is None:
        return
    spec = dict(web_jobs._read_json(_folder(job_id) / "web_job.json")["spec"])
    if web_jobs.check_budget(budget) < float(spec["budget_cny"]):
        raise EcomJobError("上限只能往上调")
    web_jobs._update_state(job_id, spec={**spec, "budget_cny": budget})


def _check_budget(job_id: str) -> None:
    plan = web_jobs.get_job(job_id)["guided"]  # type: ignore[index]
    total = round(plan["spent"] + plan["to_spend"], 2)
    if total > plan["budget"] + 1e-9:
        raise EcomJobError(f"预计共 ¥{total:.2f}，超过上限 ¥{plan['budget']:.2f}。请把一些镜头改成本机慢推，或调高上限")


def approve(job_id: str, shots: list[dict], total: float, budget: float | None = None) -> None:
    """Accept the quote, with the person's own choice and words for each shot.

    ``total`` is the price they saw. A longer line that ends up costing more is quoted again."""
    detail, manifest = _load(job_id)
    if detail["status"] != "waiting" or detail["guided"]["stage"] != "quote":
        raise EcomJobError("现在不是确认报价的时候，请刷新页面")
    current = {r["index"]: r for r in detail["guided"]["shots"]}
    plan: dict[int, dict] = {}
    for item in shots:
        shot = _shot(manifest, item["index"])
        decision: dict[str, Any] = {}
        source = item.get("source")
        if source == "footage" and current[shot.index]["source"] != "footage":
            raise EcomJobError(f"镜头 {shot.index + 1} 还没有上传实拍")
        if source == "ai" and not guided.can_use_ai(shot):
            raise EcomJobError(f"镜头 {shot.index + 1} 只能在本机做")
        if source in ("ai", "local"):
            decision["action"] = source
        elif source == "footage":
            decision = dict((guided.load_decisions(_folder(job_id)).get("shots") or {})[str(shot.index)])
        text = str(item.get("narration") or "").strip()
        if len(text) > guided.NARRATION_MAX:
            raise EcomJobError(f"镜头 {shot.index + 1} 的台词最多 {guided.NARRATION_MAX} 个字")
        if text and text != shot.narration:
            decision["narration"] = text
        if decision:
            plan[shot.index] = decision
    _raise_budget(job_id, budget)
    guided.save_decisions(_folder(job_id), shots=plan)
    _check_budget(job_id)  # the quote now includes these choices
    guided.save_decisions(_folder(job_id), approved_total=total)


def decide(job_id: str, index: int, action: str, *, take: int | None = None, budget: float | None = None) -> None:
    detail, manifest = _load(job_id)
    status, plan = detail["status"], detail["guided"]
    shot = _shot(manifest, index)
    if plan["stage"] not in ("shoot", "done"):
        raise EcomJobError("请先确认报价")
    if status not in ("queued", "running", "waiting", "done"):
        raise EcomJobError(f"当前状态（{detail['status_label']}）不能改镜头")
    if status != "done" and not shot.needs:
        raise EcomJobError("这个镜头现在不用决定")
    if web_jobs.is_card_busy(job_id):
        raise EcomJobError("价格卡正在渲染，完成后再改")
    if action == "retake" and not guided.can_use_ai(shot):
        raise EcomJobError("这个镜头是本机做的，不能用 AI 重拍")
    if action == "use" and take not in [t["take"] for t in next(
            r for r in plan["shots"] if r["index"] == index)["takes"]]:
        raise EcomJobError("没有这一条片子")
    if action not in ("retake", "local", "use"):
        raise EcomJobError("不支持的操作")
    if action == "retake":
        _raise_budget(job_id, budget)
        limit = budget if budget is not None else plan["budget"]
        price = guided.ai_price(shot, _provider(detail["spec"]))
        total = round(plan["spent"] + plan["to_spend"] + price, 2)
        if total > limit + 1e-9:
            raise EcomJobError(f"重拍后预计共 ¥{total:.2f}，超过上限 ¥{limit:.2f}")
    guided.save_decisions(_folder(job_id), shots={index: {"action": action, **({"take": take} if take else {})}})


def rewrite(job_id: str, lines: list[dict], budget: float | None = None) -> None:
    """Change spoken lines of a finished film: new voice and a new mix, no filming."""
    detail, manifest = _load(job_id)
    if detail["status"] != "done":
        raise EcomJobError("片子做好后才能在这里改台词")
    if web_jobs.is_card_busy(job_id):
        raise EcomJobError("价格卡正在渲染，完成后再改")
    changes: dict[int, dict] = {}
    for item in lines:
        shot, text = _shot(manifest, item["index"]), str(item["narration"]).strip()
        if not text:
            raise EcomJobError(f"镜头 {shot.index + 1} 的台词不能为空")
        if len(text) > guided.NARRATION_MAX:
            raise EcomJobError(f"镜头 {shot.index + 1} 的台词最多 {guided.NARRATION_MAX} 个字")
        if text != shot.narration:
            changes[shot.index] = {"action": "line", "narration": text}
    if not changes:
        raise EcomJobError("台词没有变化")
    _raise_budget(job_id, budget)
    limit = budget if budget is not None else detail["guided"]["budget"]
    total = detail["guided"]["spent"] + sum(CostLedger.tts_cost(len(c["narration"])) for c in changes.values())
    if total > limit + 1e-9:
        raise EcomJobError(f"重新配音后预计共 ¥{total:.2f}，超过上限 ¥{limit:.2f}")
    guided.save_decisions(_folder(job_id), shots=changes)


async def add_footage(job_id: str, index: int, upload: Path) -> None:
    """Use the seller's own video for a shot (local, free)."""
    detail, manifest = _load(job_id)
    shot = _shot(manifest, index)
    stage, status = detail["guided"]["stage"], detail["status"]
    if status not in ("waiting", "running", "queued", "done") or stage == "script":
        raise EcomJobError("现在还不能换成实拍")
    if shot.type == "cta":
        raise EcomJobError("价格这一镜只能在本机做")
    if stage == "shoot" and not shot.needs:
        raise EcomJobError("这个镜头正在做，完成后再换")
    name = f"shot{index:02d}_{uuid.uuid4().hex[:8]}.mp4"
    try:
        await asyncio.to_thread(guided.prepare_footage, upload, _folder(job_id) / "footage" / name)
    except ValueError as exc:
        raise EcomJobError(str(exc)) from exc
    after, _ = _load(job_id)
    if (after["status"], after["guided"]["stage"]) != (status, stage):
        raise EcomJobError("上传期间状态变了，请刷新后再试")
    guided.save_decisions(_folder(job_id), shots={index: {"action": "footage", "file": name}})


async def proceed(job_id: str) -> None:
    """Continue once every answer is in. A finished job with a new decision is made again
    from its existing shots: only a retake costs anything."""
    detail, manifest = _load(job_id)
    if detail["status"] not in ("waiting", "done"):
        return  # still filming: the pipeline reads the decision itself
    decisions = guided.load_decisions(_folder(job_id))
    if not decisions or not guided.ready(manifest, decisions):
        return
    task = web_jobs._TASKS.get(job_id)
    if task is not None and not task.done():
        await asyncio.wait({task}, timeout=30)  # it has stopped and is settling its cost
    with ExitStack() as lock:
        lock.enter_context(web_jobs.job_lock(job_id, write=True))
        budget = float(web_jobs._read_json(_folder(job_id) / "web_job.json")["spec"]["budget_cny"])
        await usage.reserve_ecom_resume(job_id, budget, web_jobs.spent_cny(job_id), title=detail["title"])
        web_jobs._update_state(job_id, status="queued", error="", resumable=False, waiting_for="")
        web_jobs._schedule(job_id, lock)


def media(job_id: str, index: int, kind: str, take: int | None = None) -> Path | None:
    manifest = web_jobs._read_json(_folder(job_id) / "manifest.json")
    for shot in _shots(manifest):
        if shot.index != index:
            continue
        if take is not None:
            if not 1 <= take <= len(shot.video_tasks):
                return None
            return web_jobs.resolve_job_file(job_id, str(_folder(job_id) / "clips" / f"shot{index:02d}_try{take}.mp4"))
        return web_jobs.resolve_job_file(job_id, shot.clip_path if kind == "clip" else shot.frame_path)
    return None
