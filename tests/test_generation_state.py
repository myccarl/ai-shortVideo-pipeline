"""Unit tests for persistent per-conversation state store and migration 013."""
from __future__ import annotations

from pathlib import Path
import asyncio
import os
import uuid

import pytest
from sqlalchemy import BigInteger, create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from db.models import Base, ConversationState
from layers.L2_creative.rhythm_engine import AttentionPoint, RhythmPlan
from layers.L5_postprod.captions import CaptionItem
from services.generation.state import ConversationStateStore, DEFAULT_STYLE


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type, _compiler, **_kwargs):
    return "JSON"


@compiles(BigInteger, "sqlite")
def _compile_bigint_sqlite(_type, _compiler, **_kwargs):
    return "INTEGER"


@pytest.fixture
def sqlite_session_factory():
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine, tables=[ConversationState.__table__])
    sync_factory = sessionmaker(engine, expire_on_commit=False)

    class _AsyncSessionWrapper:
        def __init__(self):
            self._session = sync_factory()

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            self._session.close()
            return False

        async def execute(self, statement):
            return self._session.execute(statement)

        async def get(self, entity, ident):
            return self._session.get(entity, ident)

        async def commit(self):
            self._session.commit()

        async def rollback(self):
            self._session.rollback()

        def add(self, obj):
            self._session.add(obj)

        async def delete(self, obj):
            self._session.delete(obj)

    class _Factory:
        bind = engine

        def __call__(self):
            return _AsyncSessionWrapper()

    return _Factory()


@pytest.mark.asyncio
async def test_per_conversation_isolation(sqlite_session_factory):
    store = ConversationStateStore(session_factory=sqlite_session_factory)

    await store.save(
        "chat_a",
        style_name="emotional_story",
        character_key="su_wan",
        skill_id="cinematic_narrative",
        current_theme="深夜咖啡馆",
    )

    state_a = await store.get("chat_a")
    state_b = await store.get("chat_b")

    assert state_a.style_name == "emotional_story"
    assert state_a.character_key == "su_wan"
    assert state_a.skill_id == "cinematic_narrative"
    assert state_a.get("current_theme") == "深夜咖啡馆"

    assert state_b.style_name == DEFAULT_STYLE
    assert state_b.character_key == ""
    assert state_b.skill_id == ""
    assert state_b.get("current_theme") is None


@pytest.mark.asyncio
async def test_state_survives_simulated_service_restart_with_rich_objects(sqlite_session_factory):
    store_before_restart = ConversationStateStore(session_factory=sqlite_session_factory)

    rhythm = RhythmPlan(
        total_duration_sec=10.0,
        attention_points=[AttentionPoint(3.0, "cut", 4, "镜头切换", "开场")],
        density_score=2.0,
    )
    captions = [CaptionItem(text="第一句字幕", start_sec=0.0, end_sec=3.5)]
    await store_before_restart.save(
        "project_42",
        style_name="knowledge_explainer",
        character_key="lin_yue",
        skill_id="knowledge",
        pending_visual_clip_review={
            "current_index": 1,
            "rhythm_plan": rhythm,
            "timed_captions": captions,
            "output_dir": Path("/tmp/job_1"),
        },
    )

    # Fresh store instance with empty memory cache simulates a full process restart
    store_after_restart = ConversationStateStore(session_factory=sqlite_session_factory)
    reloaded = await store_after_restart.get("project_42")

    assert reloaded.style_name == "knowledge_explainer"
    assert reloaded.character_key == "lin_yue"
    assert reloaded.skill_id == "knowledge"
    review = reloaded.get("pending_visual_clip_review")
    assert review["current_index"] == 1
    assert review["output_dir"] == str(Path("/tmp/job_1"))
    assert isinstance(review["rhythm_plan"], RhythmPlan)
    assert review["rhythm_plan"].attention_points[0].narration_trigger == "开场"
    assert isinstance(review["timed_captions"][0], CaptionItem)
    assert review["timed_captions"][0].text == "第一句字幕"


@pytest.mark.asyncio
async def test_pop_keys_persists_across_restart(sqlite_session_factory):
    store1 = ConversationStateStore(session_factory=sqlite_session_factory)
    await store1.save("chat_x", pending_visual_clip_review={"a": 1}, last_video_id="VID1")
    await store1.pop_keys("chat_x", "pending_visual_clip_review")

    store2 = ConversationStateStore(session_factory=sqlite_session_factory)
    reloaded = await store2.get("chat_x")
    assert reloaded.get("pending_visual_clip_review") is None
    assert reloaded.get("last_video_id") == "VID1"


def test_migration_013_revision_chain():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    repo_root = Path(__file__).resolve().parent.parent
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "db" / "migrations"))
    script = ScriptDirectory.from_config(cfg)

    heads = script.get_heads()
    assert len(heads) == 1
    rev = script.get_revision("013")
    assert rev is not None
    assert rev.down_revision == "012"
    rev14 = script.get_revision("014")
    assert rev14 is not None
    assert rev14.down_revision == "013"


@pytest.mark.asyncio
async def test_save_non_json_serializable_payload_raises_immediately(sqlite_session_factory):
    store = ConversationStateStore(session_factory=sqlite_session_factory)

    with pytest.raises(TypeError):
        await store.save("chat_bad_json", bad_obj=object())

    with pytest.raises(ValueError):
        await store.save("chat_bad_nan", bad_num=float("nan"))

    # Must not silently populate fallback or DB
    reloaded = await store.get("chat_bad_json")
    assert reloaded.payload == {}


@pytest.mark.asyncio
async def test_save_retries_on_first_insert_pk_conflict(sqlite_session_factory):
    """Simulate a PK IntegrityError on first INSERT; store must retry and merge in DB."""
    # Pre-insert a row written by a "concurrent writer" after our first read
    other_store = ConversationStateStore(session_factory=sqlite_session_factory)

    attempts = {"count": 0}

    class _RacingSessionWrapper:
        def __init__(self, inner):
            self._inner = inner

        async def __aenter__(self):
            await self._inner.__aenter__()
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return await self._inner.__aexit__(exc_type, exc, tb)

        async def execute(self, statement):
            return await self._inner.execute(statement)

        async def get(self, entity, ident):
            return await self._inner.get(entity, ident)

        def add(self, obj):
            self._inner.add(obj)

        async def rollback(self):
            await self._inner.rollback()

        async def commit(self):
            attempts["count"] += 1
            if attempts["count"] == 1:
                await self._inner.rollback()
                # Concurrent writer inserts row first
                await other_store.save("chat_race", key_from_other="other_val")
                raise IntegrityError("INSERT", {}, Exception("duplicate key"))
            await self._inner.commit()

    class _RacingFactory:
        def __call__(self):
            return _RacingSessionWrapper(sqlite_session_factory())

    store = ConversationStateStore(session_factory=_RacingFactory())
    saved = await store.save("chat_race", key_from_me="my_val")

    assert attempts["count"] == 2
    assert saved.get("key_from_other") == "other_val"
    assert saved.get("key_from_me") == "my_val"

    # Fresh reader confirms both keys landed in DB (not just fallback cache)
    fresh = ConversationStateStore(session_factory=sqlite_session_factory)
    reloaded = await fresh.get("chat_race")
    assert reloaded.get("key_from_other") == "other_val"
    assert reloaded.get("key_from_me") == "my_val"


@pytest.mark.pg
@pytest.mark.asyncio
async def test_pg_concurrent_writes_preserve_both_keys():
    """Two coroutines concurrently updating different keys on real PostgreSQL must not lose either."""
    db_url = os.environ.get("DATABASE_URL", "")
    if not db_url.startswith("postgresql+asyncpg://"):
        pytest.skip("DATABASE_URL not set to postgresql+asyncpg://...")

    engine = create_async_engine(db_url, pool_size=5, max_overflow=5, connect_args={"timeout": 3})
    try:
        async with engine.connect() as conn:
            await conn.exec_driver_sql("SELECT 1")
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"PostgreSQL unavailable: {exc}")

    sf = async_sessionmaker(engine, expire_on_commit=False)
    conv_id = f"pg_race_{uuid.uuid4().hex[:12]}"
    store_a = ConversationStateStore(session_factory=sf)
    store_b = ConversationStateStore(session_factory=sf)

    try:
        # 1. Concurrent first-INSERT race on a brand-new conversation_id
        await asyncio.gather(
            store_a.save(
                conv_id,
                pending_visual_clip_review={"current_index": 0, "clip": "clip_01.mp4"},
            ),
            store_b.save(
                conv_id,
                skill_id="cinematic_narrative",
                style_name="emotional_story",
                skill_intensity="强增强",
            ),
        )

        # Fresh store (empty fallback cache) reads directly from PostgreSQL
        verifier = ConversationStateStore(session_factory=sf)
        after_first = await verifier.get(conv_id)
        assert after_first.get("pending_visual_clip_review") == {
            "current_index": 0,
            "clip": "clip_01.mp4",
        }
        assert after_first.skill_id == "cinematic_narrative"
        assert after_first.style_name == "emotional_story"
        assert after_first.get("skill_intensity") == "强增强"

        # 2. High-contention concurrent updates of 8 distinct keys on the existing row
        await asyncio.gather(
            *(
                ConversationStateStore(session_factory=sf).save(conv_id, **{f"k_{i}": i})
                for i in range(8)
            )
        )
        after_many = await ConversationStateStore(session_factory=sf).get(conv_id)
        for i in range(8):
            assert after_many.get(f"k_{i}") == i
        assert after_many.get("pending_visual_clip_review") == {
            "current_index": 0,
            "clip": "clip_01.mp4",
        }
        assert after_many.skill_id == "cinematic_narrative"
    finally:
        await store_a.delete(conv_id)
        await engine.dispose()


@pytest.mark.asyncio
async def test_fallback_cache_evicts_lru_over_limit():
    class _FailingFactory:
        def __call__(self):
            raise RuntimeError("db offline")

    store = ConversationStateStore(
        session_factory=_FailingFactory(),
        fallback_max_entries=3,
    )

    await store.save("c1", v=1)
    await store.save("c2", v=2)
    await store.save("c3", v=3)
    # Touch c1 so c2 becomes least-recently-used
    assert (await store.get("c1")).get("v") == 1
    await store.save("c4", v=4)

    assert len(store._fallback) == 3
    assert (await store.get("c2")).get("v") is None
    assert (await store.get("c1")).get("v") == 1
    assert (await store.get("c3")).get("v") == 3
    assert (await store.get("c4")).get("v") == 4
