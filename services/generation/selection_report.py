"""One row per comparison. Apply date filters *after* deduplicating final decisions."""
from datetime import datetime, time, timedelta, timezone
from math import floor

from sqlalchemy import case, func, select

from db import connection
from db.models import SelectionEvent as Event
from services.accounts.usage import CHINA_TZ


def _rate(n, d):
    return round(n / d, 4) if d else None


def _detail(row):
    # An incomplete historical snapshot must not break inspection of the other rounds.
    snapshot = {"eligible": [], "order": [], "ranking": [], **row.snapshot}
    pairs = []
    if not row.exclusion and row.kind == "adopt":
        pairs = [[row.chosen, n] for n in snapshot["eligible"] if n != row.chosen]
    return dict(
        project_id=row.project_id, index=row.clip_index, stage=row.stage, kind=row.kind,
        round_id=row.round_id, presentation_id=row.presentation_id, source=row.source,
        category=row.category, model=row.model, rule_version=row.rule_version,
        blind=row.blind, recommended=row.recommended, chosen=row.chosen,
        created_at=row.created_at.replace(tzinfo=timezone.utc).astimezone(CHINA_TZ).isoformat(),
        elapsed_ms=row.elapsed_ms, cost_cny=row.cost, measured_cny=row.measured,
        exclusion=row.exclusion or None, pairs=pairs,
        **{k: v for k, v in snapshot.items() if k != "actor"},
    )


async def events(workspace, project, round_id, page, size):
    query = select(Event).where(Event.workspace_id == workspace, Event.project_id == project,
                                Event.round_id == round_id, Event.kind != "first_review")
    async with connection.get_session_factory()() as db:
        rows = (await db.execute(query.order_by(Event.id.desc()).offset((page-1)*size).limit(size+1))).scalars().all()
        return dict(events=[_detail(r) for r in rows[:size]], more=len(rows) > size)


def _midnight(day):
    return datetime.combine(day, time.min, CHINA_TZ).astimezone(timezone.utc)


async def report(workspace, *, stage=None, category=None, model=None, rule_version=None,
                 start=None, end=None, mode=None, page=1, size=20, first_only=False):
    # A subsequent preview or a pending switch cannot overwrite the last adopted input.
    priority = case((Event.kind == "adopt", 2), (Event.kind == "show", 0), else_=1)
    ranked = select(Event.id, func.row_number().over(
        partition_by=(Event.project_id, Event.round_id), order_by=(priority.desc(), Event.id.desc())
    ).label("position")).where(Event.workspace_id == workspace, Event.kind != "first_review").subquery()
    filters = [Event.workspace_id == workspace]
    for column, value in ((Event.stage, stage), (Event.category, category), (Event.model, model),
                          (Event.rule_version, rule_version)):
        if value:
            filters.append(column == value)
    if start:
        filters.append(Event.created_at >= _midnight(start))
    if end:
        filters.append(Event.created_at < _midnight(end + timedelta(days=1)))
    if mode:
        filters.append(Event.blind == (mode == "blind"))
    outcome = [*filters, Event.id.in_(select(ranked.c.id).where(ranked.c.position == 1))]
    counted = [*outcome, Event.kind == "adopt", Event.exclusion == "", Event.source == "manual",
               Event.snapshot["eligible"][1].as_integer().is_not(None)]
    match = Event.chosen == Event.recommended
    valid = Event.recommended.is_not(None)
    async with connection.get_session_factory()() as db:
        async def one(query):
            return (await db.execute(query)).one()

        def count(condition):
            return func.count().filter(condition)

        n, covered, hits, blind, blind_hits, cost, measured, timed = await one(select(
            func.count(), count(valid), count(match), count(valid & Event.blind), count(match & Event.blind),
            func.sum(Event.cost), func.sum(Event.measured), func.count(Event.elapsed_ms),
        ).where(*counted))
        total, = await one(select(func.count()).select_from(Event).where(*outcome))
        reviewed, first = await one(select(func.count(), func.sum(Event.chosen)).where(
            *filters, Event.kind == "first_review", Event.exclusion == "", Event.source == "manual"))
        reasons = dict((await db.execute(select(Event.exclusion, func.count()).where(
            *outcome, Event.exclusion != "").group_by(Event.exclusion))).all())

        async def percentile(fraction):
            if not timed:
                return None
            pos = (timed - 1) * fraction
            query = select(Event.elapsed_ms).where(*counted, Event.elapsed_ms.is_not(None))
            values = (await db.execute(query.order_by(Event.elapsed_ms).offset(floor(pos)).limit(2))).scalars().all()
            return round(values[0] + (values[-1] - values[0]) * (pos - floor(pos)))

        dimensions = {}
        for name in ("category", "model", "rule_version"):
            col = getattr(Event, name)
            dimensions[name] = (await db.execute(select(col).where(
                Event.workspace_id == workspace).distinct().order_by(col))).scalars().all()
        if first_only:
            outcome = [*filters, Event.kind == "first_review", Event.exclusion == "", Event.source == "manual"]
            total = reviewed
        items = (await db.execute(select(Event).where(*outcome).order_by(
            Event.created_at.desc(), Event.id.desc()).offset((page - 1) * size).limit(size))).scalars().all()
        return dict(
            workspace_id=workspace, total=total, page=page, size=size, dimensions=dimensions,
            samples=n, covered=covered, hits=hits, coverage=_rate(covered, n),
            agreement=_rate(hits, covered), override=_rate(covered - hits, covered),
            visible=dict(samples=covered-blind, hits=hits-blind_hits, rate=_rate(hits-blind_hits, covered-blind)),
            blind=dict(samples=blind, hits=blind_hits, rate=_rate(blind_hits, blind)),
            first_pass=dict(samples=reviewed, hits=first or 0, rate=_rate(first or 0, reviewed)),
            median_ms=await percentile(.5), p90_ms=await percentile(.9),
            cost_per_adoption_cny=round(cost/n, 4) if n else None,
            measured_share=_rate(measured, cost), exclusions=reasons, details=[_detail(row) for row in items],
        )
