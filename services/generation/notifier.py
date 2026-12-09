"""Outbound notification abstraction for channel-agnostic generation orchestration."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import integrations.feishu as feishu


@runtime_checkable
class Notifier(Protocol):
    """Channel-agnostic outbound messaging interface."""

    async def send_text(self, conversation_id: str, text: str) -> None: ...

    async def send_long(self, conversation_id: str, text: str, chunk: int = 3000) -> None: ...

    async def send_file(
        self,
        conversation_id: str,
        file_path: str,
        title: str = "video.mp4",
        caption: str = "",
    ) -> None: ...

    async def emit_progress(
        self,
        conversation_id: str,
        stage: str,
        progress: int,
        message: str = "",
        data: dict[str, Any] | None = None,
    ) -> None: ...


class FeishuNotifier:
    """Notifier adapter backed by integrations.feishu."""

    async def send_text(self, conversation_id: str, text: str) -> None:
        await feishu.send_text(conversation_id, text)

    async def send_long(self, conversation_id: str, text: str, chunk: int = 3000) -> None:
        await feishu.send_long(conversation_id, text, chunk=chunk)

    async def send_file(
        self,
        conversation_id: str,
        file_path: str,
        title: str = "video.mp4",
        caption: str = "",
    ) -> None:
        await feishu.send_file(conversation_id, file_path, title=title, caption=caption)

    async def emit_progress(
        self,
        conversation_id: str,
        stage: str,
        progress: int,
        message: str = "",
        data: dict[str, Any] | None = None,
    ) -> None:
        # Feishu uses explicit chat text messages; structured progress events are no-op here.
        return None


@dataclass
class RecordedMessage:
    """One recorded outbound message or progress event for tests."""

    kind: str  # "text" | "long" | "file" | "progress"
    conversation_id: str
    text: str = ""
    file_path: str = ""
    title: str = ""
    caption: str = ""
    stage: str = ""
    progress: int = 0
    data: dict[str, Any] = field(default_factory=dict)


class RecordingNotifier:
    """In-memory notifier for unit and characterization tests."""

    def __init__(self) -> None:
        self.messages: list[RecordedMessage] = []
        self.progress_events: list[RecordedMessage] = []

    async def send_text(self, conversation_id: str, text: str) -> None:
        self.messages.append(
            RecordedMessage(kind="text", conversation_id=conversation_id, text=text)
        )

    async def send_long(self, conversation_id: str, text: str, chunk: int = 3000) -> None:
        self.messages.append(
            RecordedMessage(kind="long", conversation_id=conversation_id, text=text)
        )

    async def send_file(
        self,
        conversation_id: str,
        file_path: str,
        title: str = "video.mp4",
        caption: str = "",
    ) -> None:
        self.messages.append(
            RecordedMessage(
                kind="file",
                conversation_id=conversation_id,
                file_path=file_path,
                title=title,
                caption=caption,
            )
        )

    async def emit_progress(
        self,
        conversation_id: str,
        stage: str,
        progress: int,
        message: str = "",
        data: dict[str, Any] | None = None,
    ) -> None:
        evt = RecordedMessage(
            kind="progress",
            conversation_id=conversation_id,
            text=message,
            stage=stage,
            progress=progress,
            data=dict(data or {}),
        )
        self.progress_events.append(evt)

    def clear(self) -> None:
        self.messages.clear()
        self.progress_events.clear()


class RoutedNotifier:
    """Notifier wrapper that routes outbound messages to a fixed target conversation_id.

    Used by background/auto jobs so state storage can use an isolated key
    (e.g. ``{cid}#job:{job_id}``) while messages still deliver to ``cid``.
    """

    def __init__(self, inner: Notifier, target_conversation_id: str) -> None:
        self._inner = inner
        self._target = target_conversation_id

    async def send_text(self, conversation_id: str, text: str) -> None:
        await self._inner.send_text(self._target, text)

    async def send_long(self, conversation_id: str, text: str, chunk: int = 3000) -> None:
        await self._inner.send_long(self._target, text, chunk=chunk)

    async def send_file(
        self,
        conversation_id: str,
        file_path: str,
        title: str = "video.mp4",
        caption: str = "",
    ) -> None:
        await self._inner.send_file(self._target, file_path, title=title, caption=caption)

    async def emit_progress(
        self,
        conversation_id: str,
        stage: str,
        progress: int,
        message: str = "",
        data: dict[str, Any] | None = None,
    ) -> None:
        await self._inner.emit_progress(
            self._target, stage, progress, message=message, data=data
        )
