from sqlalchemy import select, update
import pytest

from db.models import VideoRecord, VideoMetric
from layers.L2_creative.structure_library import build_structure_library
from services.accounts import context
from services.feedback.metrics_import import import_metrics_export
from tests.test_web_api import _build_sqlite_session_factory


@pytest.mark.asyncio
async def test_legacy_metric_candidates_history_and_updates_are_scoped():
    sf, engine = _build_sqlite_session_factory()
    async with sf() as db:
        for vid in ["default","other","orphan"]:
            db.add(VideoRecord(id=vid.upper(), title="同名食品", workspace_id=vid))
        await db.flush()
        await db.execute(update(VideoRecord).where(VideoRecord.id=="ORPHAN").values(workspace_id=None))
        for vid in ["other","orphan"]:
            db.add(VideoMetric(video_id=vid.upper(), platform="douyin", platform_title="独家标题",views=19000))
        await db.commit()
    try:
        for tenant in ("default","other"):
            token = context.set_current(context.Principal(tenant))
            try:
                data = "视频编号,作品名称,播放量,完播率\nother,同名食品,20000,80%\ndefault,同名食品,20000,80%\norphan,同名食品,20000,80%"
                report = await import_metrics_export(data.encode(), "douyin.csv",session_factory=sf)
                assert report.imported == 1 and set(report.titles) == {tenant.upper()}
                async with sf() as db:
                    library = await build_structure_library(db)
                    assert [e["video_id"] for e in library] == [tenant.upper()]
                    assert not (await db.execute(select(VideoRecord).filter_by(id="ORPHAN"))).scalar_one().is_viral
            finally:
                context.reset_current(token)
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_manual_legacy_assignment_rechecks_links_and_keeps_an_audit():
    from db.models import WebProject, WebProjectEvent
    from scripts.confirm_video_ownership import assign

    sf, engine = _build_sqlite_session_factory()
    try:
        async with sf() as db:
            db.add(VideoRecord(id="OLD"))
            db.add(WebProject(id="P", conversation_id="p", last_video_id="OLD", workspace_id="owner"))
            await db.flush()
            await db.execute(update(VideoRecord).values(workspace_id=None))
            await db.commit()
        async with sf() as db:
            preview = await assign(db, "owner", ["OLD"])
            assert preview["candidates"] == {"OLD": ["P"]} and not preview["written"]
            assert (await assign(db, "elsewhere", ["OLD"]))["unresolved"] == ["OLD"]
            db.add(WebProject(id="Q", conversation_id="q", last_video_id="OLD", workspace_id="owner"))
            await db.commit()
        async with sf() as db:
            with pytest.raises(ValueError):
                await assign(db, "owner", ["OLD"], confirm=preview["digest"], operator="admin")
            assert (await db.get(VideoRecord, "OLD")).workspace_id is None
            latest = await assign(db, "owner", ["OLD"])
            done = await assign(db, "owner", ["OLD"], confirm=latest["digest"], operator="admin")
            assert done["written"] == 1
        async with sf() as db:
            assert (await db.get(VideoRecord, "OLD")).workspace_id == "owner"
            events = (await db.execute(select(WebProjectEvent))).scalars().all()
            assert {e.project_id for e in events} == {"P", "Q"}
            assert all(e.payload["digest"] == latest["digest"] for e in events)
    finally:
        engine.dispose()
