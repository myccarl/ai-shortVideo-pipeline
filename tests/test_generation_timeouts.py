"""Tests for Fix #3: DB call timeouts on webhook fast-path, state store, and persistence."""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi import BackgroundTasks

import api.webhooks as webhooks
from services.generation.notifier import RecordingNotifier
from services.generation.persistence import GenerationPersistence
from services.generation.state import ConversationStateStore


class _HangingSession:
    def __init__(self, delay_sec: float = 10.0) -> None:
        self._delay = delay_sec

    async def __aenter__(self):
        await asyncio.sleep(self._delay)
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, entity, ident):
        await asyncio.sleep(self._delay)
        return None

    async def execute(self, statement):
        await asyncio.sleep(self._delay)
        return None

    async def commit(self):
        await asyncio.sleep(self._delay)


class _HangingSessionFactory:
    def __init__(self, delay_sec: float = 10.0) -> None:
        self._delay = delay_sec

    def __call__(self):
        return _HangingSession(self._delay)


class _FakeRequest:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    async def json(self) -> dict:
        return self._payload


@pytest.mark.asyncio
async def test_webhook_returns_within_2s_when_db_hangs_10s(monkeypatch):
    """Inject a 10s-hanging session factory; webhook handler must return 200 payload in < 2s."""
    hanging_store = ConversationStateStore(session_factory=_HangingSessionFactory(10.0))
    monkeypatch.setattr(webhooks, "_state_store", hanging_store)
    monkeypatch.setattr(webhooks, "_notifier", RecordingNotifier())

    req = _FakeRequest(
        {
            "event": {
                "message": {
                    "message_type": "text",
                    "chat_id": "chat_slow_db",
                    "content": json.dumps({"text": "解说 超时测试"}, ensure_ascii=False),
                }
            }
        }
    )
    bg = BackgroundTasks()

    start = time.monotonic()
    resp = await webhooks.webhook(req, bg)
    elapsed = time.monotonic() - start

    assert resp == {"ok": True}
    assert elapsed < 2.0, f"webhook took {elapsed:.2f}s (expected < 2.0s)"
    assert len(bg.tasks) >= 1


@pytest.mark.asyncio
async def test_persistence_times_out_cleanly_without_blocking():
    """Hanging DB calls in GenerationPersistence must time out and return safe defaults."""
    persistence = GenerationPersistence(
        session_factory=_HangingSessionFactory(10.0),
        db_timeout_sec=0.2,
    )

    start = time.monotonic()
    sb_id, clip_map = await persistence.create_storyboard(
        conversation_id="conv_timeout",
        title="t",
        theme="th",
        style_name="hot_news_commentary",
        clips=[{"clip_no": 1, "image_prompt": "p", "kling_prompt": "k", "narration_segment": "n"}],
    )
    elapsed = time.monotonic() - start

    assert sb_id is None
    assert clip_map == {}
    assert elapsed < 1.0
