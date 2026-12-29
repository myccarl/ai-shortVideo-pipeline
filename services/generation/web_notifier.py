"""Web workbench notifier, opaque asset registration, and in-process SSE event broadcaster.

Designed with an explicit `EventBroadcaster` protocol so the in-process
broadcaster can be swapped for Redis Pub/Sub in a later round without
changing `WebNotifier` or `api/web_api.py`.
"""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Protocol, runtime_checkable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import config.settings as settings_mod
import db.connection as db_connection
from db.models import WebAsset, WebProject, WebProjectEvent
from services.generation.project_scope import is_commercial, is_commercial_id

log = logging.getLogger(__name__)

DEFAULT_WEB_DB_TIMEOUT_SEC = 3.0


@runtime_checkable
class EventBroadcaster(Protocol):
    """Pub/sub interface for pushing WebProjectEvent dicts to live SSE subscribers."""

    def publish(self, project_id: str, event: dict[str, Any]) -> None: ...

    @asynccontextmanager
    def subscribe(self, project_id: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]: ...


class InProcessEventBroadcaster:
    """In-process fan-out queue broadcaster for MVP SSE streaming."""

    def __init__(self, max_queue_size: int = 256) -> None:
        self._max_queue_size = max_queue_size
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}

    def publish(self, project_id: str, event: dict[str, Any]) -> None:
        queues = list(self._subscribers.get(project_id, ()))
        for queue in queues:
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    @asynccontextmanager
    async def subscribe(self, project_id: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        bucket = self._subscribers.setdefault(project_id, set())
        bucket.add(queue)
        try:
            yield queue
        finally:
            bucket.discard(queue)
            if not bucket:
                self._subscribers.pop(project_id, None)


_default_broadcaster = InProcessEventBroadcaster()


def get_event_broadcaster() -> InProcessEventBroadcaster:
    return _default_broadcaster


def _reject_private_copy(path: Path) -> None:
    # Deployments can put data_dir under output_dir. Never serve a delivery copy
    # via an ordinary asset (including one resolving through a symlink).
    private = settings_mod.get_settings().data_dir / "merchant-canvas"
    if path.is_relative_to(private.resolve()):
        raise ValueError("private merchant media")


def resolve_output_relative_path(file_path: str | Path) -> str:
    """Validate that ``file_path`` resides under ``settings.output_dir`` and return POSIX relative path."""
    output_root = settings_mod.get_settings().output_dir.resolve()
    target = Path(file_path).resolve()
    try:
        rel = target.relative_to(output_root)
    except ValueError as exc:
        raise ValueError(f"asset path outside output_dir is forbidden: {file_path}") from exc
    _reject_private_copy(target)
    return rel.as_posix()


def resolve_safe_asset_path(rel_path: str) -> Path:
    """Resolve a stored relative path under ``settings.output_dir``, preventing traversal."""
    if not rel_path or rel_path.startswith("/") or ".." in Path(rel_path).parts:
        raise ValueError("invalid asset path")
    output_root = settings_mod.get_settings().output_dir.resolve()
    candidate = (output_root / rel_path).resolve()
    try:
        candidate.relative_to(output_root)
    except ValueError as exc:
        raise ValueError("asset path traversal rejected") from exc
    _reject_private_copy(candidate)
    return candidate


def _guess_mime_and_kind(file_path: str, title: str) -> tuple[str, str]:
    mime, _ = mimetypes.guess_type(title or file_path)
    if not mime:
        mime, _ = mimetypes.guess_type(file_path)
    if not mime:
        suffix = Path(title or file_path).suffix.lower()
        if suffix in (".mp4", ".mov", ".webm"):
            mime = "video/mp4"
        elif suffix in (".jpg", ".jpeg"):
            mime = "image/jpeg"
        elif suffix == ".png":
            mime = "image/png"
        else:
            mime = "application/octet-stream"
    kind = "video" if mime.startswith("video/") else ("image" if mime.startswith("image/") else "file")
    return mime, kind


def _map_progress_stage_to_status(stage: str, progress: int) -> str | None:
    if stage == "script":
        return "planned" if progress >= 100 else "scripting"
    if stage == "confirm":
        return "scripting"
    if stage == "storyboard_ready":
        return "storyboard_ready"
    if stage == "generating":
        return "generating"
    if stage == "clip":
        return "reviewing"
    if stage == "postprod":
        return "postprod"
    if stage == "completed":
        return "completed"
    if stage == "cancelled":
        return "cancelled"
    if stage == "failed":
        return "failed"
    return None


def _sanitize_progress_data(data: dict[str, Any] | None) -> dict[str, Any]:
    """Strip raw server paths from progress payloads pushed to browsers."""
    if not data:
        return {}
    hidden_keys = {"clip_path", "video_path", "cover_path", "file_path", "output_dir"}
    return {k: v for k, v in data.items() if k not in hidden_keys}


def _sanitize_text_for_web(text: str) -> str:
    """Sanitize outbound text for the Web workbench: strip server paths and adapt Feishu-only cues."""
    if not text:
        return text
    import re

    out_dir = settings_mod.get_settings().output_dir
    prefixes = {str(out_dir), str(out_dir.resolve())}
    cleaned = text
    for prefix in sorted(prefixes, key=len, reverse=True):
        if prefix and prefix in cleaned:
            pattern = re.compile(re.escape(prefix) + r"[^\s\"'<>]*")
            cleaned = pattern.sub(lambda m: Path(m.group(0)).name, cleaned)

    # Adapt Feishu chat reply instructions into Web workbench UI guidance
    replacements: list[tuple[str, str]] = [
        (
            r"回复：1\.继续\s*\n或：2\.重新生成[^\n]*\n或：3\.取消",
            "请在左侧审核面板点击「1.继续」「2.重新生成」或「3.取消」。",
        ),
        (
            r"发[「『]确认[」』]开始一键生成推荐方案\s*(?:\n也可发[「『]确认[^\n]*)?",
            "请在左侧方案卡片中点击「选用此方案」进入分镜编辑。",
        ),
        (
            r"发[「『]确认[」』]时系统自动使用推荐 Hook[。.]?",
            "选用方案时系统将自动应用推荐 Hook。",
        ),
        (
            r"视频已完成。请给本次效果打 1-10 分（10 最好）：\s*\n\s*-\s*直接回数字[^\n]*\n\s*-\s*或\s*`?评分 8`?\s*\n\s*-\s*>=6 分自动写入偏好库[^\n]*",
            "视频已完成，请在左侧评分栏为本次效果打 1–10 分（≥6 分将自动沉淀到创作偏好库）。",
        ),
        (
            r"请手动发布到各平台[。.]?",
            "可在左侧成片区直接播放或下载成片 MP4。",
        ),
        (
            r"请用「2\.重新生成: 你的改动意见」告诉我怎么改[。.]?",
            "重新生成时请在左侧审核面板选择快捷标签或填写改动意见。",
        ),
    ]
    for pat, repl in replacements:
        cleaned = re.sub(pat, repl, cleaned)

    return cleaned


async def register_project_asset(
    project_id: str,
    file_path: str | Path,
    *,
    title: str = "",
    kind: str | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    db_timeout_sec: float = DEFAULT_WEB_DB_TIMEOUT_SEC,
) -> WebAsset | None:
    """Register or reuse an opaque WebAsset record for a file inside output_dir."""
    if is_commercial_id(project_id):
        return None
    try:
        rel_path = resolve_output_relative_path(file_path)
    except ValueError as exc:
        log.warning("[web_notifier] skip asset outside output_dir: %s", exc)
        return None

    mime_type, guessed_kind = _guess_mime_and_kind(str(file_path), title)
    final_kind = kind or guessed_kind
    factory = session_factory or db_connection.get_session_factory()

    async def _op() -> WebAsset:
        async with factory() as db_sess:
            existing = (
                await db_sess.execute(
                    select(WebAsset)
                    .where(WebAsset.project_id == project_id, WebAsset.rel_path == rel_path)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if existing is not None:
                if title and existing.title != title:
                    existing.title = title
                    await db_sess.commit()
                return existing

            asset = WebAsset(
                id=uuid.uuid4().hex[:16].upper(),
                project_id=project_id,
                kind=final_kind,
                title=title or Path(rel_path).name,
                rel_path=rel_path,
                mime_type=mime_type,
            )
            db_sess.add(asset)
            await db_sess.commit()
            return asset

    try:
        return await asyncio.wait_for(_op(), timeout=db_timeout_sec)
    except Exception as exc:
        log.warning("[web_notifier] register_project_asset failed: %s", exc)
        return None


async def append_project_event(
    project_id: str,
    event_type: str,
    payload: dict[str, Any],
    *,
    broadcaster: EventBroadcaster | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    db_timeout_sec: float = DEFAULT_WEB_DB_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Persist one WebProjectEvent row and fan out to SSE subscribers."""
    factory = session_factory or db_connection.get_session_factory()
    hub = broadcaster or _default_broadcaster
    if is_commercial_id(project_id):
        return {}

    async def _op() -> dict[str, Any]:
        async with factory() as db_sess:
            row = WebProjectEvent(
                project_id=project_id,
                type=event_type,
                payload=payload,
            )
            db_sess.add(row)
            await db_sess.flush()
            await db_sess.commit()
            return {
                "id": int(row.id),
                "project_id": project_id,
                "type": event_type,
                "payload": payload,
                "created_at": row.created_at.isoformat() if row.created_at else "",
            }

    try:
        event_dict = await asyncio.wait_for(_op(), timeout=db_timeout_sec)
    except Exception as exc:
        log.warning("[web_notifier] append_project_event failed: %s", exc)
        event_dict = {
            "id": 0,
            "project_id": project_id,
            "type": event_type,
            "payload": payload,
            "created_at": "",
        }
    hub.publish(project_id, event_dict)
    return event_dict


async def update_project_fields(
    project_id: str,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    db_timeout_sec: float = DEFAULT_WEB_DB_TIMEOUT_SEC,
    **fields: Any,
) -> WebProject | None:
    """Update fields on a WebProject row with timeout guard."""
    factory = session_factory or db_connection.get_session_factory()

    async def _op() -> WebProject | None:
        async with factory() as db_sess:
            proj = await db_sess.get(WebProject, project_id)
            if proj is None or is_commercial(proj):
                return None
            for key, val in fields.items():
                if hasattr(proj, key):
                    setattr(proj, key, val)
            await db_sess.commit()
            return proj

    try:
        return await asyncio.wait_for(_op(), timeout=db_timeout_sec)
    except Exception as exc:
        log.warning("[web_notifier] update_project_fields failed for %s: %s", project_id, exc)
        return None


async def mark_interrupted_projects(
    *,
    broadcaster: EventBroadcaster | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> list[str]:
    """On service startup, mark any in-flight generating/postprod projects as interrupted."""
    factory = session_factory or db_connection.get_session_factory()
    interrupted_ids: list[str] = []
    try:
        async with factory() as db_sess:
            rows = (
                await db_sess.execute(
                    select(WebProject).where(WebProject.status.in_(["generating", "postprod"]))
                )
            ).scalars().all()
            for proj in rows:
                if is_commercial(proj):
                    continue
                proj.status = "interrupted"
                interrupted_ids.append(proj.id)
            if interrupted_ids:
                await db_sess.commit()
    except Exception as exc:
        log.warning("[web_notifier] mark_interrupted_projects failed: %s", exc)
        return []

    for pid in interrupted_ids:
        await append_project_event(
            pid,
            "status",
            {"status": "interrupted", "message": "服务重启导致任务中断，可点击续跑继续生成"},
            broadcaster=broadcaster,
            session_factory=session_factory,
        )
    if interrupted_ids:
        log.warning("[web_notifier] marked %d in-flight projects as interrupted: %s", len(interrupted_ids), interrupted_ids)
    return interrupted_ids


class WebNotifier:
    """Notifier implementation for the Web workbench (persists events + pushes SSE)."""

    def __init__(
        self,
        project_id: str,
        *,
        broadcaster: EventBroadcaster | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        db_timeout_sec: float = DEFAULT_WEB_DB_TIMEOUT_SEC,
    ) -> None:
        self.project_id = project_id
        self.broadcaster = broadcaster or _default_broadcaster
        self._explicit_factory = session_factory
        self._db_timeout_sec = float(db_timeout_sec)

    async def send_text(self, conversation_id: str, text: str) -> None:
        await append_project_event(
            self.project_id,
            "message",
            {"text": _sanitize_text_for_web(text)},
            broadcaster=self.broadcaster,
            session_factory=self._explicit_factory,
            db_timeout_sec=self._db_timeout_sec,
        )

    async def send_long(self, conversation_id: str, text: str, chunk: int = 3000) -> None:
        await append_project_event(
            self.project_id,
            "message",
            {"text": _sanitize_text_for_web(text), "long": True},
            broadcaster=self.broadcaster,
            session_factory=self._explicit_factory,
            db_timeout_sec=self._db_timeout_sec,
        )

    async def send_file(
        self,
        conversation_id: str,
        file_path: str,
        title: str = "video.mp4",
        caption: str = "",
    ) -> None:
        asset = await register_project_asset(
            self.project_id,
            file_path,
            title=title,
            session_factory=self._explicit_factory,
            db_timeout_sec=self._db_timeout_sec,
        )
        payload: dict[str, Any] = {
            "asset_id": asset.id if asset else "",
            "url": f"/api/v1/web/assets/{asset.id}" if asset else "",
            "kind": asset.kind if asset else "file",
            "title": title,
            "caption": _sanitize_text_for_web(caption),
            "mime_type": asset.mime_type if asset else "application/octet-stream",
        }
        await append_project_event(
            self.project_id,
            "file",
            payload,
            broadcaster=self.broadcaster,
            session_factory=self._explicit_factory,
            db_timeout_sec=self._db_timeout_sec,
        )

    async def emit_progress(
        self,
        conversation_id: str,
        stage: str,
        progress: int,
        message: str = "",
        data: dict[str, Any] | None = None,
    ) -> None:
        next_status = _map_progress_stage_to_status(stage, progress)
        project_updates: dict[str, Any] = {}
        if next_status:
            project_updates["status"] = next_status
        if data:
            if data.get("storyboard_id"):
                project_updates["storyboard_id"] = str(data["storyboard_id"])[:16]
            if data.get("video_id"):
                project_updates["last_video_id"] = str(data["video_id"])[:16]
            if data.get("cover_path"):
                try:
                    project_updates["cover_path"] = resolve_output_relative_path(data["cover_path"])
                except ValueError:
                    pass
        if project_updates:
            await update_project_fields(
                self.project_id,
                session_factory=self._explicit_factory,
                db_timeout_sec=self._db_timeout_sec,
                **project_updates,
            )

        await append_project_event(
            self.project_id,
            "progress",
            {
                "stage": stage,
                "progress": int(progress),
                "message": message,
                "status": next_status or stage,
                "data": _sanitize_progress_data(data),
            },
            broadcaster=self.broadcaster,
            session_factory=self._explicit_factory,
            db_timeout_sec=self._db_timeout_sec,
        )
        if next_status:
            await append_project_event(
                self.project_id,
                "status",
                {"status": next_status, "message": message},
                broadcaster=self.broadcaster,
                session_factory=self._explicit_factory,
                db_timeout_sec=self._db_timeout_sec,
            )
