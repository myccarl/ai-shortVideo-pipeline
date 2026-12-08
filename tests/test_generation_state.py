"""Unit tests for persistent per-conversation state store and migration 013."""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import BigInteger, create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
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
    assert review["output_dir"] == "/tmp/job_1"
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
    assert heads == ["013"]
    rev = script.get_revision("013")
    assert rev is not None
    assert rev.down_revision == "012"
