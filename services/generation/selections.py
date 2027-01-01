"""Append-only evidence for web comparisons. Serving a GET never records exposure."""
from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from config.settings import get_settings
from db import connection
from db.models import SelectionEvent as Event
from services.accounts.context import current, current_workspace
from services.ecom import library
from services.generation import frame_review as fr, subjects

log = logging.getLogger(__name__)


class Conflict(ValueError):
    pass


def enabled():
    return get_settings().selection_tracking_enabled


def now():
    return datetime.now(timezone.utc)


def _scope(project):
    return select(Event).where(Event.workspace_id == current_workspace(), Event.project_id == project)


async def _lookup(project, **values):
    async with connection.get_session_factory()() as db:
        return (await db.execute(_scope(project).filter_by(**values).order_by(Event.id.desc()).limit(1))).scalar_one_or_none()


async def _append(row):
    async with connection.get_session_factory()() as db:
        db.add(row)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            existing = await _lookup(row.project_id, event_key=row.event_key)
            if not existing:
                raise
            return existing
    return row


def _copy(event, key, kind, **fields):
    data = {k: getattr(event, k) for k in (
        "workspace_id", "project_id", "clip_index", "stage", "round_id", "presentation_id",
        "category", "model", "rule_version", "blind", "recommended", "snapshot", "chosen",
        "cost", "measured", "source", "elapsed_ms", "exclusion",
    )}
    return Event(**{**data, "event_key": key, "kind": kind, "created_at": now(), **fields})


def _category(review, clip):
    categories = set()
    for subject in subjects.products(subjects.selected(review, clip)):
        category = subject.get("category")
        if category is None:  # Pre-4b reference: freeze the current owned label on first exposure.
            try:
                category = library.get_product(subject["id"]).get("category")
            except (ValueError, library.LibraryNotFound):
                pass
        categories.add(category or "未分类")
    return "、".join(sorted(categories)) or "无商品"


def _simulated(option):
    return (option.get("simulated") or (option.get("evaluation") or {}).get("model") == "fixture"
            or str((option.get("inputs") or {}).get("model", "")).startswith("fake:"))


def _group(option, stage):
    if stage == "frame":
        return option.get("batch_id") or f"legacy-{option['n']}", option.get("review_hash") or option.get("input_hash", "")
    if option.get("comparison_id"):
        return option["batch"], option["comparison_id"]
    inputs = {k: v for k, v in (option.get("inputs") or {}).items() if k not in ("frame_match", "frame_recommended")}
    return option.get("batch") or f"v{option['n']}", fr.digest([inputs, option.get("subject_versions")])


def _options(project, index, review, stage):
    clip = review["enriched_clips"][index]
    if stage == "video":
        return [v for v in clip.get("versions", []) if Path(v["path"]).is_file()]
    base = fr.fingerprint(project, index, review, clip)
    changed = fr.outdated(review, clip, subjects.latest_versions(subjects.selected(review, clip)))
    return [dict(o, stale=fr.stale(o, base, changed)) for o in clip.get("frame_options", [])
            if Path(o["path"]).is_file()]


def _money(options, stage):
    if stage == "frame":
        cost = sum(o.get("cost_cny", 0) + (o.get("evaluation") or {}).get("estimated_cny", 0) for o in options)
        measured = sum(o.get("actual_cny") or 0 for o in options)
        return round(cost, 4), round(measured, 4)
    return (round(sum(o.get("total_cny", o.get("cost_cny", 0)) for o in options), 4),
            round(sum(o.get("measured_cny", 0) for o in options), 4))


def _event(project, index, review, stage, presentation, order, group, rows, ranking, blind):
    clip = review["enriched_clips"][index]
    batch, fingerprint = group
    first = rows[0]
    eligible = [o["n"] for o in rows if not o.get("stale")]

    model = first.get("image_model") or (first.get("inputs") or {}).get("model") or "unknown"
    rule = (first.get("evaluation") or {}).get("rule_version") or "unscored"
    fake = any(_simulated(o) for o in rows)
    # Include the entire batch's cost even when just one tile is previewed.
    all_items = clip.get("frame_options" if stage == "frame" else "versions", [])
    cost, measured = _money([o for o in all_items if _group(o, stage)[0] == batch], stage)
    if stage == "video" and batch in review.get("accounted_takes", {}):
        cost = review["accounted_takes"][batch]
    recommended = ranking.get("recommended")
    reason = ("simulated" if fake else "stale" if not eligible else
              "no_comparison" if len(eligible) < 2 or (stage == "video" and not first.get("inputs"))
              else "preview")
    evaluation = first.get("evaluation") or {}
    version = dict(rule=rule, model=model, reviewer=evaluation.get("model"),
                   product_threshold=evaluation.get("product_threshold"))
    snapshot = dict(review_binding=fr.digest(version), batch_id=batch, input_hash=fingerprint, order=order, eligible=eligible,
                    ids={str(o["n"]): o.get("candidate_id") or f"v{o['n']}" for o in rows},
                    ranking=ranking.get("order", []), top=recommended, actor=current().user_id,
                    simulated=bool(fake), visible=bool(not blind and recommended is not None))
    round_id = fr.digest([project, index, stage, batch, fingerprint, rule])
    return Event(
        workspace_id=current_workspace(), project_id=project, clip_index=index, stage=stage,
        round_id=round_id, presentation_id=presentation,
        event_key=fr.digest(["show", presentation, round_id]), kind="show", source="canvas",
        blind=blind, category=_category(review, clip), model=model, rule_version=rule,
        recommended=recommended if recommended in eligible else None, exclusion=reason,
        cost=cost, measured=measured, snapshot=snapshot, created_at=now(),
    )


async def present(project, index, review, stage, presentation, order):
    if not enabled():
        return
    existing = await _lookup(project, presentation_id=presentation, kind="show")
    if existing:
        if (existing.clip_index != index or existing.stage != stage or existing.snapshot["order"] != order
                or existing.snapshot["actor"] != current().user_id):
            raise Conflict("展示编号已被使用")
        return
    rows = _options(project, index, review, stage)
    by_n = {o["n"]: o for o in rows}
    if len(set(order)) != len(order) or not set(order) <= by_n.keys():
        raise Conflict("候选已变化，请刷新")
    clip = review["enriched_clips"][index]
    ranking, blind = {}, False
    if stage == "frame":
        blind = bool(clip.get("frame_blind"))
        if len(order) != len(rows) or (blind and order != sorted(order)):
            raise Conflict("展示集合或顺序已变化")
        if get_settings().frame_review_enabled:
            ranking = fr.rank(rows)
    else:
        latest = rows[-1].get("batch") if rows else None
        blind = bool(rows and rows[-1].get("blind"))
        if blind and order != sorted(order):
            raise Conflict("盲选顺序已变化")
        from services.generation import take_review
        same_batch = [o["n"] for o in rows if latest and _group(o, stage) == _group(rows[-1], stage)]
        if order == same_batch:
            ranking = take_review.ranking(rows)
        if len(order) > 1 and order not in (list(by_n), same_batch):
            raise Conflict("需要展示完整的同批候选")
    groups = defaultdict(list)
    for n in order:
        groups[_group(by_n[n], stage)].append(by_n[n])
    for group, items in groups.items():
        hidden = bool(items[0].get("blind")) if stage == "video" else blind
        await _append(_event(project, index, review, stage, presentation, order, group, items, ranking, hidden))


async def replay(project, index, stage, request, presentation, n):
    if not enabled() or not request:
        return False
    event = await _lookup(project, event_key=fr.digest(["choose", request]))
    if event and (event.stage != stage or event.clip_index != index or event.chosen != n
                  or event.presentation_id != (presentation or "") or event.snapshot["actor"] != current().user_id):
        raise Conflict("选择请求号已被使用")
    return bool(event)


def _elapsed(start, end):
    return max(0, round((end - start.replace(tzinfo=timezone.utc)).total_seconds() * 1000))


async def choose(project, index, review, stage, n, *, presentation=None, request=None, source="manual"):
    """Return a receipt for the orchestrator to bind to the selected input."""
    if not enabled():
        return None
    clip = review["enriched_clips"][index]
    previous = int(clip.get("frame_pick" if stage == "frame" else "current_version") or 0)
    target = n or previous
    rows = _options(project, index, review, stage)
    item = next((o for o in rows if o["n"] == target), None)
    if not item and n:
        raise Conflict("候选不可用")
    group = _group(item, stage) if item else ("cancel", "")
    key = fr.digest(["choose", request or uuid.uuid4().hex])
    event = None
    if presentation:
        async with connection.get_session_factory()() as db:
            query = _scope(project).filter_by(clip_index=index, stage=stage, kind="show", presentation_id=presentation)
            snapshots = (await db.execute(query)).scalars().all()
        event = next((r for r in snapshots if r.snapshot["actor"] == current().user_id and
                      str(target) in r.snapshot["ids"]), None)
        if not event or (n and (n not in event.snapshot["eligible"] or item.get("stale") or
                                event.snapshot["input_hash"] != group[1] or event.snapshot["batch_id"] != group[0])):
            raise Conflict("展示记录已变化，请重新打开候选")
    if not event:
        event = _event(project, index, review, stage, "", [], group, [item or {"n": 0}], {}, False)
        event.exclusion = "simulated" if event.snapshot["simulated"] else "no_presentation"
    kind = ("auto" if source != "manual" else "cancel" if not n else
            "restore" if stage == "video" and n < previous else "switch" if previous and n != previous else "pick")
    reason = event.exclusion
    if not n:
        reason = "cancelled"
    elif source != "manual":
        reason = "automatic"
    elif reason == "preview":
        reason = "pending"
    row = _copy(event, key, kind, source=source, chosen=n, exclusion=reason,
                elapsed_ms=_elapsed(event.created_at, now()) if presentation else None)
    await _append(row)
    return key


async def frame_used(project, index, review, requested, effective, started):
    """Called after the provider reports the effective source. Stop the timer before generation."""
    if not enabled():
        return
    clip = review["enriched_clips"][index]
    receipt = clip.get("frame_decision")
    event = await _lookup(project, event_key=receipt) if receipt else None
    if requested and event and event.chosen == requested:
        ident = event.snapshot["ids"].get(str(requested))
        used = effective == ident
        reason = "" if event.exclusion == "pending" else event.exclusion
        # Time to the final human click, not to completion of earlier queued shots.
        await _append(_copy(event, fr.digest(["frame-used", receipt, effective]),
                            "adopt" if used else "fallback", exclusion=reason if used else "retry_source",
                            created_at=started))
    elif not requested or not event:
        await default_event(project, index, review, "frame", requested or 0, "default")


async def default_event(project, index, review, stage, n, source):
    clip = review["enriched_clips"][index]
    version = clip.get("current_version", 0)
    key = fr.digest([index, stage, version, source, n])
    item = next((v for v in clip.get("versions", []) if v["n"] == version), {"n": version})
    row = _event(project, index, review, stage, "", [], (key, ""), [item], {}, False)
    row.event_key, row.kind, row.chosen, row.source = key, "auto", n, source
    row.exclusion = "simulated" if row.snapshot["simulated"] else "automatic"
    await _append(row)


async def confirm_video(project, index, review, presentation=None):
    """Record the explicit review decision independently from successful composition."""
    if not enabled():
        return
    clip = review["enriched_clips"][index]
    n = clip.get("current_version")
    if not n:
        return
    key = clip.get("video_decision")
    event = await _lookup(project, event_key=key) if key else None
    if event and event.kind == "confirm" and event.chosen == n:
        return
    if not event or event.chosen != n:
        key = await choose(project, index, review, "video", n, source="manual", presentation=presentation)
        event = await _lookup(project, event_key=key)
    start = await _lookup(project, event_key=fr.digest(["show", event.presentation_id, event.round_id]))
    confirmation = _copy(event, fr.digest(["confirm", key]), "confirm",
                         elapsed_ms=_elapsed(start.created_at, now()) if start else None)
    await _append(confirmation)
    clip["video_decision"] = confirmation.event_key
    # This separate denominator includes single takes and is fixed at first approval.
    await _append(_copy(confirmation, fr.digest(["first-review", index]), "first_review",
                        chosen=int(n == 1 and len(clip["versions"]) == 1 and not clip.get("regen_count")),
                        exclusion="simulated" if event.snapshot["simulated"] else ""))


async def composed(project, review):
    if not enabled():
        return
    for index, clip in enumerate(review.get("enriched_clips", [])):
        key = clip.get("video_decision")
        decision = await _lookup(project, event_key=key) if key else None
        if not decision or decision.chosen != clip.get("current_version"):
            continue
        reason = "" if decision.exclusion == "pending" else decision.exclusion
        await _append(_copy(decision, fr.digest(["composed", key]), "adopt", exclusion=reason))


async def observe(fn, conversation_id, *args):
    """Metrics must never cause a paid generation or successful export to be retried."""
    if enabled() and conversation_id.startswith("web:"):
        try:
            await fn(conversation_id.removeprefix("web:"), *args)
        except Exception as exc:
            log.warning("Selection recording failed: %s (%s)", fn.__name__, type(exc).__name__)
