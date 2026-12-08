"""Per-conversation persistent state store for video generation.

Replaces module-level in-memory session dictionaries and global style/character/skill
variables with PostgreSQL-backed per-conversation records (`conversation_states`),
using a process-local fallback only when the database is unavailable.
"""
from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import db.connection as db_connection
from db.models import ConversationState as ConversationStateORM
from layers.L2_creative.rhythm_engine import AttentionPoint, RhythmPlan
from layers.L5_postprod.captions import CaptionItem

log = logging.getLogger(__name__)

DEFAULT_STYLE = "hot_news_commentary"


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


class ConversationStateStore:
    """PostgreSQL-backed per-conversation state store with graceful fallback."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self._explicit_factory = session_factory
        self._fallback: dict[str, ConversationData] = {}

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
        try:
            async with self._factory()() as db_sess:
                row = await db_sess.get(ConversationStateORM, conversation_id)
                if row is not None:
                    return self._from_row(row)
                return ConversationData(conversation_id=conversation_id)
        except Exception as exc:
            log.warning("[state] DB read failed for %s, using fallback cache: %s", conversation_id, exc)
            cached = self._fallback.get(conversation_id)
            if cached is not None:
                return copy.deepcopy(cached)
            return ConversationData(conversation_id=conversation_id)

    async def save(
        self,
        conversation_id: str,
        *,
        style_name: str | None = None,
        character_key: str | None = None,
        skill_id: str | None = None,
        **payload_updates: Any,
    ) -> ConversationData:
        # Allow callers to pass legacy aliases style_name/current_skill/current_character via kwargs
        if "current_skill" in payload_updates and skill_id is None:
            skill_id = str(payload_updates.pop("current_skill") or "")
        if "current_character" in payload_updates and character_key is None:
            character_key = str(payload_updates.pop("current_character") or "")

        try:
            async with self._factory()() as db_sess:
                row = await db_sess.get(ConversationStateORM, conversation_id)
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
                for key, val in payload_updates.items():
                    merged[key] = _encode_value(val)
                row.payload = merged

                await db_sess.commit()
                state = self._from_row(row)
                self._fallback[conversation_id] = copy.deepcopy(state)
                return state
        except Exception as exc:
            log.warning("[state] DB write failed for %s, using fallback cache: %s", conversation_id, exc)
            state = self._fallback.get(conversation_id) or ConversationData(conversation_id=conversation_id)
            if style_name is not None:
                state.style_name = style_name
            if character_key is not None:
                state.character_key = character_key
            if skill_id is not None:
                state.skill_id = skill_id
            for key, val in payload_updates.items():
                state.payload[key] = copy.deepcopy(val)
            self._fallback[conversation_id] = copy.deepcopy(state)
            return state

    async def pop_keys(self, conversation_id: str, *keys: str) -> ConversationData:
        try:
            async with self._factory()() as db_sess:
                row = await db_sess.get(ConversationStateORM, conversation_id)
                if row is None:
                    return ConversationData(conversation_id=conversation_id)
                merged = dict(row.payload or {})
                for key in keys:
                    merged.pop(key, None)
                row.payload = merged
                await db_sess.commit()
                state = self._from_row(row)
                self._fallback[conversation_id] = copy.deepcopy(state)
                return state
        except Exception as exc:
            log.warning("[state] DB pop failed for %s, using fallback cache: %s", conversation_id, exc)
            state = self._fallback.get(conversation_id) or ConversationData(conversation_id=conversation_id)
            for key in keys:
                state.payload.pop(key, None)
            self._fallback[conversation_id] = copy.deepcopy(state)
            return state

    async def delete(self, conversation_id: str) -> None:
        self._fallback.pop(conversation_id, None)
        try:
            async with self._factory()() as db_sess:
                row = await db_sess.get(ConversationStateORM, conversation_id)
                if row is not None:
                    await db_sess.delete(row)
                    await db_sess.commit()
        except Exception as exc:
            log.warning("[state] DB delete failed for %s: %s", conversation_id, exc)

    def clear_fallback(self) -> None:
        self._fallback.clear()


_default_store = ConversationStateStore()


def get_state_store() -> ConversationStateStore:
    return _default_store
