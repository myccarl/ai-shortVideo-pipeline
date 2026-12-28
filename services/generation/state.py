"""Per-conversation persistent state store for video generation.

Replaces module-level in-memory session dictionaries and global style/character/skill
variables with PostgreSQL-backed per-conversation records (`conversation_states`),
using a process-local fallback only when the database is unavailable.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import copy
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import delete as sa_delete
from sqlalchemy import func, literal, select
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import db.connection as db_connection
from db.models import ConversationState as ConversationStateORM
from layers.L2_creative.rhythm_engine import AttentionPoint, RhythmPlan
from layers.L5_postprod.captions import CaptionItem
from services.generation.project_scope import require_mutable_conversation

log = logging.getLogger(__name__)

DEFAULT_STYLE = "hot_news_commentary"
_PK_RETRY_ATTEMPTS = 3
DEFAULT_STATE_DB_TIMEOUT_SEC = 1.2
DEFAULT_FALLBACK_MAX_ENTRIES = 1000


@dataclass
class ConversationData:
    """In-memory snapshot of one conversation's generation state."""

    conversation_id: str
    style_name: str = DEFAULT_STYLE
    character_key: str = ""
    skill_id: str = ""
    payload: dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        if key == "style_name":
            return self.style_name
        if key == "current_character":
            return self.character_key
        if key == "current_skill":
            return self.skill_id
        return self.payload.get(key, default)


def _encode_value(value: Any) -> Any:
    if isinstance(value, CaptionItem):
        return {
            "__type__": "CaptionItem",
            "text": value.text,
            "start_sec": value.start_sec,
            "end_sec": value.end_sec,
        }
    if isinstance(value, AttentionPoint):
        return {
            "__type__": "AttentionPoint",
            "timestamp_sec": value.timestamp_sec,
            "point_type": value.point_type,
            "intensity": value.intensity,
            "description": value.description,
            "narration_trigger": value.narration_trigger,
        }
    if isinstance(value, RhythmPlan):
        return {
            "__type__": "RhythmPlan",
            "total_duration_sec": value.total_duration_sec,
            "attention_points": [_encode_value(pt) for pt in value.attention_points],
            "density_score": value.density_score,
        }
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _encode_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_encode_value(item) for item in value]
    if isinstance(value, tuple):
        return [_encode_value(item) for item in value]
    return value


def _decode_value(value: Any) -> Any:
    if isinstance(value, list):
        return [_decode_value(item) for item in value]
    if isinstance(value, dict):
        tag = value.get("__type__")
        if tag == "CaptionItem":
            return CaptionItem(
                text=str(value.get("text", "")),
                start_sec=float(value.get("start_sec", 0.0)),
                end_sec=float(value.get("end_sec", 0.0)),
            )
        if tag == "AttentionPoint":
            return AttentionPoint(
                timestamp_sec=float(value.get("timestamp_sec", 0.0)),
                point_type=str(value.get("point_type", "cut")),
                intensity=int(value.get("intensity", 3)),
                description=str(value.get("description", "")),
                narration_trigger=str(value.get("narration_trigger", "")),
            )
        if tag == "RhythmPlan":
            pts = [_decode_value(pt) for pt in value.get("attention_points", [])]
            return RhythmPlan(
                total_duration_sec=float(value.get("total_duration_sec", 0.0)),
                attention_points=[pt for pt in pts if isinstance(pt, AttentionPoint)],
                density_score=float(value.get("density_score", 0.0)),
            )
        return {k: _decode_value(v) for k, v in value.items()}
    return value


def _validate_json_serializable(encoded_patch: dict[str, Any]) -> None:
    """Fail fast if any encoded payload value cannot be serialized to JSON."""
    json.dumps(encoded_patch, allow_nan=False)


def _is_postgresql_session(db_sess: Any) -> bool:
    candidates = [
        getattr(db_sess, "bind", None),
        getattr(getattr(db_sess, "sync_session", None), "bind", None),
    ]
    get_bind = getattr(db_sess, "get_bind", None)
    if callable(get_bind):
        try:
            candidates.append(get_bind())
        except Exception:
            pass
    for bind in candidates:
        if bind is None:
            continue
        dialect = getattr(bind, "dialect", None)
        if getattr(dialect, "name", "") == "postgresql":
            return True
    return False


class ConversationStateStore:
    """PostgreSQL-backed per-conversation state store with graceful fallback."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        db_timeout_sec: float = DEFAULT_STATE_DB_TIMEOUT_SEC,
        fallback_max_entries: int = DEFAULT_FALLBACK_MAX_ENTRIES,
    ) -> None:
        self._explicit_factory = session_factory
        self._db_timeout_sec = float(db_timeout_sec)
        self._fallback_max_entries = max(1, int(fallback_max_entries))
        self._fallback: OrderedDict[str, ConversationData] = OrderedDict()

    def _fallback_get(self, conversation_id: str) -> ConversationData | None:
        cached = self._fallback.get(conversation_id)
        if cached is not None:
            self._fallback.move_to_end(conversation_id)
            return copy.deepcopy(cached)
        return None

    def _fallback_set(self, conversation_id: str, state: ConversationData) -> None:
        self._fallback[conversation_id] = copy.deepcopy(state)
        self._fallback.move_to_end(conversation_id)
        while len(self._fallback) > self._fallback_max_entries:
            self._fallback.popitem(last=False)

    def _factory(self) -> async_sessionmaker[AsyncSession]:
        return self._explicit_factory or db_connection.get_session_factory()

    def _from_row(self, row: ConversationStateORM) -> ConversationData:
        decoded_payload = _decode_value(row.payload or {})
        return ConversationData(
            conversation_id=row.conversation_id,
            style_name=row.style_name or DEFAULT_STYLE,
            character_key=row.character_key or "",
            skill_id=row.skill_id or "",
            payload=decoded_payload if isinstance(decoded_payload, dict) else {},
        )

    async def get(self, conversation_id: str) -> ConversationData:
        async def _read() -> ConversationData:
            async with self._factory()() as db_sess:
                row = await db_sess.get(ConversationStateORM, conversation_id)
                if row is not None:
                    return self._from_row(row)
                return ConversationData(conversation_id=conversation_id)

        try:
            return await asyncio.wait_for(_read(), timeout=self._db_timeout_sec)
        except Exception as exc:
            log.warning("[state] DB read failed/timed out for %s, using fallback cache: %s", conversation_id, exc)
            cached = self._fallback_get(conversation_id)
            if cached is not None:
                return cached
            return ConversationData(conversation_id=conversation_id)

    async def _save_in_db(
        self,
        conversation_id: str,
        *,
        style_name: str | None,
        character_key: str | None,
        skill_id: str | None,
        encoded_patch: dict[str, Any],
    ) -> ConversationData:
        for attempt in range(_PK_RETRY_ATTEMPTS):
            async with self._factory()() as db_sess:
                if _is_postgresql_session(db_sess):
                    patch_expr = literal(encoded_patch, type_=JSONB)
                    empty_jsonb = literal({}, type_=JSONB)
                    stmt = pg_insert(ConversationStateORM).values(
                        conversation_id=conversation_id,
                        style_name=style_name if style_name is not None else DEFAULT_STYLE,
                        character_key=character_key if character_key is not None else "",
                        skill_id=skill_id if skill_id is not None else "",
                        payload=encoded_patch,
                    )
                    set_clause: dict[str, Any] = {
                        "payload": func.coalesce(
                            ConversationStateORM.payload, empty_jsonb
                        ).op("||")(patch_expr),
                        "updated_at": func.now(),
                    }
                    if style_name is not None:
                        set_clause["style_name"] = style_name
                    if character_key is not None:
                        set_clause["character_key"] = character_key
                    if skill_id is not None:
                        set_clause["skill_id"] = skill_id

                    upsert = stmt.on_conflict_do_update(
                        index_elements=[ConversationStateORM.conversation_id],
                        set_=set_clause,
                    ).returning(ConversationStateORM)
                    result = await db_sess.execute(upsert)
                    row = result.scalar_one()
                    await db_sess.commit()
                    return self._from_row(row)

                try:
                    stmt = (
                        select(ConversationStateORM)
                        .where(ConversationStateORM.conversation_id == conversation_id)
                        .with_for_update()
                    )
                    row = (await db_sess.execute(stmt)).scalar_one_or_none()
                    if row is None:
                        row = ConversationStateORM(
                            conversation_id=conversation_id,
                            style_name=DEFAULT_STYLE,
                            character_key="",
                            skill_id="",
                            payload={},
                        )
                        db_sess.add(row)

                    if style_name is not None:
                        row.style_name = style_name
                    if character_key is not None:
                        row.character_key = character_key
                    if skill_id is not None:
                        row.skill_id = skill_id

                    merged = dict(row.payload or {})
                    merged.update(encoded_patch)
                    row.payload = merged

                    await db_sess.commit()
                    return self._from_row(row)
                except IntegrityError:
                    rollback = getattr(db_sess, "rollback", None)
                    if callable(rollback):
                        await rollback()
                    if attempt + 1 < _PK_RETRY_ATTEMPTS:
                        log.info(
                            "[state] PK conflict on insert for %s (attempt %d/%d), retrying",
                            conversation_id,
                            attempt + 1,
                            _PK_RETRY_ATTEMPTS,
                        )
                        continue
                    raise
        raise RuntimeError(f"Unreachable retry exhaustion for {conversation_id}")

    def _after_review_commit(self, state: ConversationData, keys) -> None:
        conversation_id = state.conversation_id
        if not conversation_id.startswith("web:"):
            return
        try:
            from config.settings import get_settings
            from services.generation import graph_store

            if get_settings().graph_dual_write and any(key in keys for key in graph_store.REVIEW_KEYS):
                graph_store.enqueue(conversation_id[4:], self._factory(), graph_store.review_of(state.payload))
        except Exception as exc:
            log.warning("graph enqueue failed for %s: %s", conversation_id, type(exc).__name__)

    async def save(
        self,
        conversation_id: str,
        *,
        style_name: str | None = None,
        character_key: str | None = None,
        skill_id: str | None = None,
        **payload_updates: Any,
    ) -> ConversationData:
        require_mutable_conversation(conversation_id)
        # Allow callers to pass legacy aliases style_name/current_skill/current_character via kwargs
        if "current_skill" in payload_updates and skill_id is None:
            skill_id = str(payload_updates.pop("current_skill") or "")
        if "current_character" in payload_updates and character_key is None:
            character_key = str(payload_updates.pop("current_character") or "")

        encoded_patch = {str(key): _encode_value(val) for key, val in payload_updates.items()}
        # Fail fast on non-JSON-serializable payloads instead of silently dropping writes
        _validate_json_serializable(encoded_patch)

        try:
            state = await asyncio.wait_for(
                self._save_in_db(
                    conversation_id,
                    style_name=style_name,
                    character_key=character_key,
                    skill_id=skill_id,
                    encoded_patch=encoded_patch,
                ),
                timeout=self._db_timeout_sec,
            )
            self._fallback_set(conversation_id, state)
            self._after_review_commit(state, encoded_patch)
            return state
        except Exception as exc:
            log.warning("[state] DB write failed/timed out for %s, using fallback cache: %s", conversation_id, exc)
            state = self._fallback_get(conversation_id) or ConversationData(conversation_id=conversation_id)
            if style_name is not None:
                state.style_name = style_name
            if character_key is not None:
                state.character_key = character_key
            if skill_id is not None:
                state.skill_id = skill_id
            for key, val in payload_updates.items():
                state.payload[key] = copy.deepcopy(val)
            self._fallback_set(conversation_id, state)
            return state

    async def pop_keys(self, conversation_id: str, *keys: str) -> ConversationData:
        require_mutable_conversation(conversation_id)

        async def _pop() -> ConversationData:
            async with self._factory()() as db_sess:
                stmt = (
                    select(ConversationStateORM)
                    .where(ConversationStateORM.conversation_id == conversation_id)
                    .with_for_update()
                )
                row = (await db_sess.execute(stmt)).scalar_one_or_none()
                if row is None:
                    return ConversationData(conversation_id=conversation_id)
                merged = dict(row.payload or {})
                for key in keys:
                    merged.pop(key, None)
                row.payload = merged
                await db_sess.commit()
                return self._from_row(row)

        try:
            state = await asyncio.wait_for(_pop(), timeout=self._db_timeout_sec)
            self._fallback_set(conversation_id, state)
            self._after_review_commit(state, keys)
            return state
        except Exception as exc:
            log.warning("[state] DB pop failed/timed out for %s, using fallback cache: %s", conversation_id, exc)
            state = self._fallback_get(conversation_id) or ConversationData(conversation_id=conversation_id)
            for key in keys:
                state.payload.pop(key, None)
            self._fallback_set(conversation_id, state)
            return state

    async def delete(self, conversation_id: str) -> None:
        require_mutable_conversation(conversation_id)
        self._fallback.pop(conversation_id, None)

        async def _del() -> None:
            async with self._factory()() as db_sess:
                await db_sess.execute(
                    sa_delete(ConversationStateORM).where(
                        ConversationStateORM.conversation_id == conversation_id
                    )
                )
                await db_sess.commit()

        try:
            await asyncio.wait_for(_del(), timeout=self._db_timeout_sec)
        except Exception as exc:
            log.warning("[state] DB delete failed/timed out for %s: %s", conversation_id, exc)

    def clear_fallback(self) -> None:
        self._fallback.clear()


_default_store = ConversationStateStore()


def get_state_store() -> ConversationStateStore:
    return _default_store
