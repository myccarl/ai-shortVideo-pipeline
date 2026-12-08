"""Unit tests for services.generation.notifier."""
from __future__ import annotations

import pytest

import integrations.feishu as feishu
from services.generation.notifier import FeishuNotifier, Notifier, RecordingNotifier


@pytest.mark.asyncio
async def test_recording_notifier_implements_protocol_and_records():
    notifier = RecordingNotifier()
    assert isinstance(notifier, Notifier)

    await notifier.send_text("conv-1", "hello")
    await notifier.send_long("conv-1", "long-body", chunk=100)
    await notifier.send_file("conv-1", "/tmp/a.mp4", title="a.mp4", caption="preview")
    await notifier.emit_progress("conv-1", "clip", 50, "clip 1 done", {"clip_no": 1})

    assert [(m.kind, m.conversation_id, m.text, m.title, m.caption) for m in notifier.messages] == [
        ("text", "conv-1", "hello", "", ""),
        ("long", "conv-1", "long-body", "", ""),
        ("file", "conv-1", "", "a.mp4", "preview"),
    ]
    assert len(notifier.progress_events) == 1
    assert notifier.progress_events[0].stage == "clip"
    assert notifier.progress_events[0].progress == 50
    assert notifier.progress_events[0].data == {"clip_no": 1}


@pytest.mark.asyncio
async def test_feishu_notifier_delegates_to_integrations_feishu(monkeypatch):
    calls = []

    async def fake_text(cid, text):
        calls.append(("text", cid, text))

    async def fake_long(cid, text, chunk=3000):
        calls.append(("long", cid, text, chunk))

    async def fake_file(cid, file_path, title="video.mp4", caption=""):
        calls.append(("file", cid, file_path, title, caption))

    monkeypatch.setattr(feishu, "send_text", fake_text)
    monkeypatch.setattr(feishu, "send_long", fake_long)
    monkeypatch.setattr(feishu, "send_file", fake_file)

    notifier = FeishuNotifier()
    assert isinstance(notifier, Notifier)

    await notifier.send_text("chat-1", "hi")
    await notifier.send_long("chat-1", "body", chunk=500)
    await notifier.send_file("chat-1", "/tmp/x.mp4", title="x.mp4", caption="cap")
    await notifier.emit_progress("chat-1", "clip", 10)

    assert calls == [
        ("text", "chat-1", "hi"),
        ("long", "chat-1", "body", 500),
        ("file", "chat-1", "/tmp/x.mp4", "x.mp4", "cap"),
    ]
