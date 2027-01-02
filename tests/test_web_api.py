"""Backend integration tests for Round W Web Workbench REST/SSE/Asset API."""
from __future__ import annotations

import asyncio
import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, Awaitable, Callable
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from openai import APIStatusError
from sqlalchemy import BigInteger, create_engine, event, select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import api.storyboard_api as storyboard_api
import api.web_api as web_api
import db.connection as db_connection
import layers.L2_creative.generation_session as gen_session_mod
import layers.L2_creative.rating_service as rating_service_mod
import layers.L3_visual.regenerate as regen_mod
import services.generation.state as state_mod
import services.generation.web_notifier as web_notifier_mod
from config.settings import get_settings
from db.models import Base, UsageCharge, WebAsset, WebProject, WebProjectEvent, Workspace
from services.generation.fakes import install_fake_pipeline, uninstall_fake_pipeline
from services.generation.gate import BUSY_MESSAGE, get_generation_queue
from services.generation.state import ConversationStateStore
from services.generation.web_notifier import (
    InProcessEventBroadcaster,
    append_project_event,
    mark_interrupted_projects,
    register_project_asset,
    update_project_fields,
)


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type, _compiler, **_kwargs):
    return "JSON"


@compiles(BigInteger, "sqlite")
def _compile_bigint_sqlite(_type, _compiler, **_kwargs):
    return "INTEGER"


@compiles(ARRAY, "sqlite")
def _compile_array_sqlite(_type, _compiler, **_kwargs):
    return "JSON"


def _build_sqlite_session_factory():
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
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

        async def refresh(self, obj):
            self._session.refresh(obj)

        async def flush(self):
            self._session.flush()

        def add(self, obj):
            self._session.add(obj)

        async def delete(self, obj):
            self._session.delete(obj)

    class _Factory:
        bind = engine

        def __call__(self):
            return _AsyncSessionWrapper()

    return _Factory(), engine


@pytest.fixture
def quota_db(monkeypatch):
    """Run real quota checks for API tests without the full project app."""
    sf, engine = _build_sqlite_session_factory()
    monkeypatch.setattr(db_connection, "get_session_factory", lambda: sf)
    try:
        yield sf
    finally:
        engine.dispose()


async def _collect_asgi_sse(
    app: FastAPI,
    path: str,
    *,
    query_string: str = "",
    headers: dict[str, str] | None = None,
    count: int = 1,
    on_start: Callable[[], Awaitable[None]] | None = None,
    timeout_sec: float = 5.0,
) -> tuple[int, dict[str, str], list[dict[str, Any]]]:
    """Drive FastAPI's ASGI interface directly so infinite SSE streams don't buffer forever."""
    status_code = 0
    resp_headers: dict[str, str] = {}
    events: list[dict[str, Any]] = []
    disconnected = asyncio.Event()
    buf = ""
    on_start_task: asyncio.Task | None = None

    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query_string.encode("utf-8"),
        "headers": raw_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    async def receive():
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]):
        nonlocal status_code, resp_headers, buf, on_start_task
        mtype = message["type"]
        if mtype == "http.response.start":
            status_code = int(message["status"])
            resp_headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in message.get("headers", [])
            }
            if status_code == 200 and on_start is not None:
                on_start_task = asyncio.create_task(on_start())
        elif mtype == "http.response.body":
            chunk = message.get("body", b"").decode("utf-8", errors="replace")
            if chunk:
                buf += chunk
                while "\n\n" in buf:
                    block, buf = buf.split("\n\n", 1)
                    for line in block.splitlines():
                        if line.startswith("data: "):
                            events.append(json.loads(line[6:]))
                            if len(events) >= count:
                                disconnected.set()
            if not message.get("more_body", False):
                disconnected.set()

    app_task = asyncio.create_task(app(scope, receive, send))
    try:
        await asyncio.wait_for(disconnected.wait(), timeout=timeout_sec)
        # Allow response generator to observe disconnect or cancel cleanly
        await asyncio.sleep(0.02)
    finally:
        disconnected.set()
        if on_start_task is not None:
            on_start_task.cancel()
            try:
                await on_start_task
            except (asyncio.CancelledError, Exception):
                pass
        if not app_task.done():
            app_task.cancel()
            try:
                await app_task
            except asyncio.CancelledError:
                pass
        else:
            await app_task

    return status_code, resp_headers, events


@pytest_asyncio.fixture
async def web_env(monkeypatch, tmp_path: Path):
    """Isolated FastAPI app + in-memory SQLite DB + temp output_dir + fake pipeline."""
    sf, engine = _build_sqlite_session_factory()
    store = ConversationStateStore(session_factory=sf)
    broadcaster = InProcessEventBroadcaster()

    monkeypatch.setattr(db_connection, "get_session_factory", lambda: sf)
    monkeypatch.setattr(storyboard_api, "get_session_factory", lambda: sf)
    monkeypatch.setattr(gen_session_mod, "get_session_factory", lambda: sf)
    monkeypatch.setattr(rating_service_mod, "get_session_factory", lambda: sf)
    monkeypatch.setattr(regen_mod, "get_session_factory", lambda: sf)
    monkeypatch.setattr(state_mod, "_default_store", store)
    monkeypatch.setattr(web_api, "_get_state_store", lambda: store)
    monkeypatch.setattr(web_notifier_mod, "_default_broadcaster", broadcaster)
    monkeypatch.setattr(web_api, "get_event_broadcaster", lambda: broadcaster)
    monkeypatch.delenv("WEB_ACCESS_TOKEN", raising=False)

    settings = get_settings()
    orig_output_dir = settings.output_dir
    settings.output_dir = tmp_path

    install_fake_pipeline(force=True)
    _reset_custom_characters()

    app = FastAPI()
    app.include_router(web_api.router)
    app.include_router(storyboard_api.router)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield {
            "app": app,
            "client": client,
            "session_factory": sf,
            "store": store,
            "broadcaster": broadcaster,
            "output_dir": tmp_path,
        }

    uninstall_fake_pipeline()
    _reset_custom_characters()
    settings.output_dir = orig_output_dir
    engine.dispose()


def _reset_custom_characters() -> None:
    """User-created characters live in a module-level cache; keep tests independent."""
    from layers.L2_creative import character_manager
    from services.characters import store as char_store

    character_manager.set_custom_characters([])
    char_store._last_refresh = 0.0


@pytest.mark.asyncio
async def test_options_response_contract(web_env):
    """Contract test: /options returns {value, label, description} matching frontend fixture keys."""
    client: httpx.AsyncClient = web_env["client"]
    resp = await client.get("/api/v1/web/options")
    assert resp.status_code == 200
    opts = resp.json()

    assert set(opts.keys()) == {
        "styles", "characters", "skills", "modes",
        "video_providers", "default_video_provider", "narration_chars_per_sec", "budget_cny", "shot_params",
    }
    assert opts["default_video_provider"] == "kling4_flash"
    names = {p["name"] for p in opts["video_providers"]}
    assert {"kling", "kling3", "kling4_flash", "atlascloud"} <= names
    for prov in opts["video_providers"]:
        assert prov["min_duration"] <= prov["max_duration"]
        assert isinstance(prov["available"], bool) and isinstance(prov["verified"], bool)
    assert len(opts["styles"]) > 0
    assert len(opts["characters"]) > 0
    assert len(opts["skills"]) > 0
    assert len(opts["modes"]) >= 5

    for group in ("styles", "characters", "skills"):
        for item in opts[group]:
            assert isinstance(item.get("value"), str) and item["value"].strip()
            assert isinstance(item.get("label"), str) and item["label"].strip()
            assert isinstance(item.get("description"), str)
            assert "name" not in item and "display_name" not in item and "id" not in item

    for mode in opts["modes"]:
        assert isinstance(mode.get("value"), str) and mode["value"].strip()
        assert isinstance(mode.get("label"), str) and mode["label"].strip()

    # Cross-check frontend fixture schema matches live backend schema
    fixture_path = Path(__file__).resolve().parents[1] / "sl-vue" / "src" / "fixtures" / "web_options_fixture.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    assert set(fixture.keys()) == set(opts.keys())
    for group in ("styles", "characters", "skills", "modes", "video_providers"):
        assert set(fixture[group][0].keys()) == set(opts[group][0].keys())


def test_clip_status_enum_matches_frontend():
    """Ensure backend ClipStatus enum & labels stay 1:1 with frontend sl-vue/src/types/web.ts."""
    import re
    from services.generation.clip_status import CLIP_STATUS_LABELS

    ts_path = Path(__file__).resolve().parents[1] / "sl-vue" / "src" / "types" / "web.ts"
    ts_text = ts_path.read_text(encoding="utf-8")
    match = re.search(
        r"export const CLIP_STATUS_LABELS: Record<ClipStatus, string> = \{([^}]+)\};",
        ts_text,
        re.S,
    )
    assert match is not None, "CLIP_STATUS_LABELS not found in sl-vue/src/types/web.ts"
    # Compare the Chinese source labels passed to the frontend translation helper.
    fe_map = dict(re.findall(r'(\w+):\s*tx\(\s*"([^"]+)"\s*\)', match.group(1)))
    assert fe_map == CLIP_STATUS_LABELS


ONE_CLICK = "/api/v1/web/one-click"
WRITE = f"{ONE_CLICK}/write"


@pytest.fixture
def writer(monkeypatch):
    draft = dict(title="Последний рейс", ratio="16:9", locked=False, cover=0, shots=[
        dict(media="window", seconds=14, text="Подождите!", visual="Автобус", zoom=1, hideText=False),
        dict(media="close-up", seconds=16, text="Я успел.", visual="Билет", zoom=1, hideText=False),
    ])
    write = AsyncMock(return_value=(draft, 2000, 1000, 1000))
    monkeypatch.setattr(web_api.one_click_writer, "enabled", lambda: True)
    monkeypatch.setattr(web_api.one_click_writer, "write_story", write)
    return write


def writing_request(**fields):
    if not fields:
        fields = dict(topic="Последний автобус", locale="ru", ratio="16:9", seconds=30)
    return dict(request_id=str(uuid.uuid4()), confirmed_cny=0.5, **fields)


async def writing_charges(web_env):
    async with web_env["session_factory"]() as db:
        rows = (await db.execute(select(UsageCharge).order_by(UsageCharge.id))).scalars().all()
        assert all(row.kind == "story_write" and row.workspace_id == "default" for row in rows)
        return [(row.status, row.amount_cny) for row in rows]


@pytest.mark.asyncio
async def test_one_click_writer_charges_once_and_rewrites_selected_version(web_env, writer):
    client = web_env["client"]
    options = (await client.get(f"{ONE_CLICK}/writer")).json()
    assert options == dict(enabled=True, model="deepseek-v4-pro", reserve_cny=0.5)
    body = writing_request()
    result = await client.post(WRITE, json=body)
    assert result.status_code == 201
    doc = result.json()
    url = f"{ONE_CLICK}/{doc['id']}"
    first = writer.return_value[0]
    assert doc["mode"] == "idea" and doc["locale"] == "ru" and doc["versions"] == [first]
    state = await web_env["store"].get(f"web:{doc['id']}")
    assert state.payload["scripts"] == "Подождите! Я успел."
    receipt = dict(model=options["model"], prompt_tokens=2000, completion_tokens=1000,
                   cache_hit_tokens=1000, cost_cny=0.0363, source=None)
    assert doc["writing"] == {"1": receipt}
    assert (await client.post(WRITE, json=body)).status_code == 409
    writer.assert_awaited_once()
    assert await writing_charges(web_env) == [("settled", Decimal("0.0363"))]
    [charge] = await web_api.usage.recent_charges("default")
    assert charge["amount_cny"] == receipt["cost_cny"]

    # A free manual V2 must not change which version the user chose as inspiration.
    second = dict(first, title="Ночная смена", ratio="1:1")
    assert (await client.post(f"{url}/versions", json=dict(base=1, draft=second))).status_code == 201
    rewrite = writing_request(project_id=doc["id"], base=2, source=1)
    assert (await client.post(WRITE, json=dict(rewrite, base=1))).status_code == 409
    assert (await client.post(WRITE, json=dict(rewrite, source=3))).status_code == 409
    writer.assert_awaited_once()
    assert len(await writing_charges(web_env)) == 1

    third = dict(first, title="Два билета")
    writer.return_value = (third, 2000, 1000, 1000)
    result = await client.post(WRITE, json=rewrite)
    assert result.status_code == 201
    call = writer.await_args.kwargs
    assert (call["ratio"], call["seconds"]) == ("16:9", 30)
    assert "Русский" in call["messages"][0]["content"]
    assert json.loads(call["messages"][-1]["content"]) == {
        "topic": body["topic"], "previous": "Последний рейс\nПодождите!\nЯ успел.",
    }
    saved = (await client.get(url)).json()
    assert saved == result.json()
    assert saved["versions"] == [first, second, third]
    assert saved["writing"] == {"1": receipt, "3": dict(receipt, source=1)}
    assert await writing_charges(web_env) == [("settled", Decimal("0.0363"))] * 2


@pytest.mark.asyncio
async def test_one_click_writer_requires_access_confirmation_and_quota(web_env, writer, monkeypatch):
    client = web_env["client"]
    body = writing_request()
    with monkeypatch.context() as m:
        m.setenv("WEB_ACCESS_TOKEN", "test")
        assert (await client.get(f"{ONE_CLICK}/writer")).status_code == 401
        assert (await client.post(WRITE, json=body)).status_code == 401
    with monkeypatch.context() as m:
        m.setattr(web_api.one_click_writer, "enabled", lambda: False)
        assert not (await client.get(f"{ONE_CLICK}/writer")).json()["enabled"]
        assert (await client.post(WRITE, json=body)).status_code == 403
    missing = body.copy()
    del missing["confirmed_cny"]
    assert (await client.post(WRITE, json=missing)).status_code == 422
    assert (await client.post(WRITE, json=dict(body, confirmed_cny=0.49))).status_code == 409
    async with web_env["session_factory"]() as db:
        db.add(Workspace(id="default", name="Test", monthly_budget_cny=Decimal("0.49")))
        await db.commit()
    assert (await client.post(WRITE, json=body)).status_code == 402
    writer.assert_not_awaited()
    assert not await writing_charges(web_env)


@pytest.mark.asyncio
async def test_one_click_writer_rejects_locked_or_foreign_project(web_env, story, writer, monkeypatch):
    client = web_env["client"]
    doc = (await client.post(ONE_CLICK, json=story)).json()
    rewrite = writing_request(project_id=doc["id"], base=1, source=1)
    with monkeypatch.context() as m:
        m.setattr(web_api, "current_workspace", lambda: "other")
        assert (await client.post(WRITE, json=rewrite)).status_code == 404
    assert (await client.post(WRITE, json=rewrite)).status_code == 409
    assert (await client.get(f"{ONE_CLICK}/{doc['id']}")).json() == doc
    writer.assert_not_awaited()
    assert not await writing_charges(web_env)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,status,amount", [
    ("rejected", "released", "0"),
    ("timeout", "unverified", "0.5"),
    ("overrun", "unverified", "0.5"),
    ("incomplete", "settled", "0.0363"),
])
async def test_one_click_writer_failure_does_not_create_or_retry(web_env, writer, failure, status, amount):
    client = web_env["client"]
    if failure == "rejected":
        response = httpx.Response(429, request=httpx.Request("POST", "https://example.test/"))
        writer.side_effect = APIStatusError("private upstream detail", response=response, body=None)
    elif failure == "timeout":
        writer.side_effect = TimeoutError("private upstream detail")
    elif failure == "overrun":
        writer.return_value = (writer.return_value[0], 2000, 20000, 0)
    else:
        writer.return_value = (None, 2000, 1000, 1000)
    body = writing_request()
    result = await client.post(WRITE, json=body)
    assert result.status_code == 502 and "private upstream detail" not in result.text
    assert (await client.post(WRITE, json=body)).status_code == 409
    writer.assert_awaited_once()
    assert await writing_charges(web_env) == [(status, Decimal(amount))]
    assert not (await client.get("/api/v1/web/projects")).json()["items"]


@pytest.fixture
def story(monkeypatch):
    # Saving, fetching and revising a draft must never schedule a provider or a charge.
    def unexpected(*args, **kwargs):
        pytest.fail("A local draft must not start production or reserve money")

    monkeypatch.setattr(web_api, "_build_orchestrator", unexpected)
    monkeypatch.setattr(web_api, "_reserve_or_402", unexpected)
    monkeypatch.delenv("WEB_FAKE_PIPELINE", raising=False)
    shots = [
        dict(media="window", seconds=4.25, text="  Дождь.\n", visual="Окно", zoom=1, hideText=False),
        dict(media="close-up", seconds=5.75, text="Тишина. ", visual="Улица", zoom=1.24, hideText=True),
    ]
    return dict(mode="copy", locale="ru", topic="  Дождь.\nТишина. ", reference="",
                draft=dict(title="Утро", ratio="9:16", locked=True, cover=1, shots=shots))


@pytest.mark.asyncio
async def test_one_click_project_revisions_and_professional_plan(web_env, story, monkeypatch):
    client = web_env["client"]
    res = await client.post(ONE_CLICK, json=story)
    assert res.status_code == 201
    pid = res.json()["id"]
    url = f"{ONE_CLICK}/{pid}"
    draft = story["draft"]
    assert res.json() == dict(id=pid, mode="copy", locale="ru", topic=story["topic"],
                              reference="", versions=[draft], editable=True, professional=True)
    assert (await client.get(url)).json() == res.json()
    [item] = (await client.get("/api/v1/web/projects")).json()["items"]
    assert (item["id"], item["mode"], item["status"], item["oneclick_cover"]) == (
        pid, "oneclick", "planned", "close-up")
    assert not item["cover_url"] and item["queue"] is None

    changed = dict(draft, title="Ночь", cover=0, locked=False,
                   shots=[dict(draft["shots"][0], text="Спит город.")])
    body = {"base": 1, "draft": changed}
    first, second = await asyncio.gather(*(client.post(f"{url}/versions", json=body) for _ in range(2)))
    assert sorted([first.status_code, second.status_code]) == [201, 409]
    saved = (await client.get(url)).json()
    assert saved["versions"] == [draft, changed]
    assert saved == (first if first.status_code == 201 else second).json()

    detail = (await client.get(f"/api/v1/web/projects/{pid}")).json()
    assert detail["oneclick_cover"] == "window"
    assert detail["preferences"]["style_name"] == "emotional_story"
    assert detail["shots"] == [] and detail["cost"]["spent_cny"] == 0
    [plan] = detail["plans"]
    assert plan["angle"] == detail["title"] == changed["title"]
    assert plan["clips"][0]["narration_segment"] == "Спит город."
    assert plan["clips"][0]["scene_summary"] == "Окно"
    assert plan["total_duration_sec"] == plan["clips"][0]["duration_sec"]
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    assert not (await client.get(url)).json()["professional"]


@pytest.mark.asyncio
async def test_one_click_lock_and_cover_checks(web_env, story):
    client = web_env["client"]
    assert (await client.post(ONE_CLICK, json=dict(story, mode="idea"))).status_code == 422
    assert (await client.post(ONE_CLICK, json=dict(story, topic=story["topic"].strip()))).status_code == 422
    draft = story["draft"]
    for invalid in [dict(draft, cover=2), dict(draft, shots=[dict(draft["shots"][0], media="../a")])]:
        assert (await client.post(ONE_CLICK, json=dict(story, draft=invalid))).status_code == 422
    assert (await client.get("/api/v1/web/projects")).json()["items"] == []

    pid = (await client.post(ONE_CLICK, json=story)).json()["id"]
    url = f"{ONE_CLICK}/{pid}"
    edited = dict(draft, shots=list(reversed(draft["shots"])))
    assert (await client.post(f"{url}/versions", json=dict(base=1, draft=edited))).status_code == 422
    assert (await client.get(url)).json()["versions"] == [draft]


@pytest.mark.asyncio
async def test_one_click_workspace_and_professional_handoff(web_env, story, monkeypatch):
    client = web_env["client"]
    monkeypatch.setenv("WEB_ACCESS_TOKEN", "test")
    assert (await client.post(ONE_CLICK, json=story)).status_code == 401
    client.headers["Authorization"] = "Bearer test"
    story.update(mode="reference", reference="only for the author")
    story["draft"]["locked"] = False
    pid = (await client.post(ONE_CLICK, json=story)).json()["id"]
    url = f"{ONE_CLICK}/{pid}"
    body = dict(base=1, draft=story["draft"])
    state = await web_env["store"].get(f"web:{pid}")
    assert story["reference"] not in str({k: v for k, v in state.payload.items() if k != "one_click"})
    with monkeypatch.context() as m:
        m.setattr(web_api, "current_workspace", lambda: "other")
        assert (await client.get(url)).status_code == 404
        assert (await client.post(f"{url}/versions", json=body)).status_code == 404
        assert (await client.get("/api/v1/web/projects")).json()["items"] == []

    async with get_generation_queue().slot(pid, uses_slot=False):
        assert (await client.post(f"{url}/versions", json=body)).status_code == 409
    await update_project_fields(pid, status="storyboard_ready", cover_path="job/private/file.jpg")
    assert (await client.post(f"{url}/versions", json=body)).status_code == 409
    doc = (await client.get(url)).json()
    assert not doc["editable"] and not doc["professional"] and doc["versions"] == [story["draft"]]
    assert "oneclick_cover" not in (await client.get("/api/v1/web/projects")).json()["items"][0]


@pytest.mark.asyncio
async def test_web_full_e2e_flow(web_env):
    """Cover full workflow: options -> create -> select -> edit shot -> generate -> regenerate -> continue x2 -> assets Range -> score."""
    client: httpx.AsyncClient = web_env["client"]
    output_dir: Path = web_env["output_dir"]

    # 1. GET /options
    resp = await client.get("/api/v1/web/options")
    assert resp.status_code == 200
    opts = resp.json()
    assert len(opts["styles"]) > 0
    assert len(opts["modes"]) >= 5
    assert "characters" in opts and "skills" in opts

    # 2. POST /projects -> background script completes -> status == planned
    resp = await client.post(
        "/api/v1/web/projects",
        json={"theme": "为什么越自律的人越容易焦虑", "mode": "vertical"},
    )
    assert resp.status_code == 201
    proj_id = resp.json()["id"]

    # Check list & detail
    list_resp = await client.get("/api/v1/web/projects")
    assert list_resp.status_code == 200
    assert any(item["id"] == proj_id for item in list_resp.json()["items"])

    detail_resp = await client.get(f"/api/v1/web/projects/{proj_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["status"] == "planned"
    assert len(detail["plans"]) >= 2

    # 3. Select plan 1 -> storyboard_ready
    sel_resp = await client.post(f"/api/v1/web/projects/{proj_id}/plans/1/select")
    assert sel_resp.status_code == 200
    detail = sel_resp.json()
    assert detail["status"] == "storyboard_ready"
    assert detail["storyboard_id"]
    assert len(detail["shots"]) == 2

    # 4. Edit shot 0: P2 char limit (> 40 chars on 5s shot) rejected with 400
    bad_edit = await client.patch(
        f"/api/v1/web/projects/{proj_id}/shots/0",
        json={
            "narration": "这是一段故意超过四十个字的口播测试文本用来验证五秒镜头字数上限拦截是否生效哈哈哈哈哈哈",
            "duration_sec": 5,
        },
    )
    assert bad_edit.status_code == 400

    # Valid edit persists
    new_narration = "你有没有发现，越自律越容易陷入内耗？"
    ok_edit = await client.patch(
        f"/api/v1/web/projects/{proj_id}/shots/0",
        json={"narration": new_narration, "visual_prompt": "深夜书桌特写，台灯暖光", "duration_sec": 5},
    )
    assert ok_edit.status_code == 200
    assert ok_edit.json()["project"]["shots"][0]["narration_segment"] == new_narration

    # 5. Start generation (202) -> clip 0 ready for review
    gen_resp = await client.post(f"/api/v1/web/projects/{proj_id}/generate")
    assert gen_resp.status_code == 202

    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "reviewing"
    assert detail["current_review_index"] == 0
    assert detail["shots"][0]["status"] == "waiting_review"
    assert detail["shots"][1]["status"] == "pending"
    assert detail["shots"][0]["preview_asset_id"]
    # canvas image node: the generated first frame is exposed as an opaque asset URL
    assert detail["shots"][0]["first_frame_url"].startswith("/api/v1/web/assets/")
    assert detail["shots"][0]["first_frame_source"] == "fresh"
    assert detail["shots"][1]["first_frame_url"] == ""
    frame_resp = await client.get(detail["shots"][0]["first_frame_url"])
    assert frame_resp.status_code == 200

    # 6. Regenerate clip 0 with hint
    regen_resp = await client.post(
        f"/api/v1/web/projects/{proj_id}/clips/0/review",
        json={"action": "regenerate", "note": "镜头推进更柔和", "hints": ["动作太僵硬"]},
    )
    assert regen_resp.status_code == 202

    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "reviewing"
    assert detail["current_review_index"] == 0
    assert detail["shots"][0]["status"] == "waiting_review"
    assert detail["shots"][0]["regen_count"] >= 1

    # 7. Continue clip 0 -> generates clip 1 -> reviewing clip 1
    c0_resp = await client.post(
        f"/api/v1/web/projects/{proj_id}/clips/0/review",
        json={"action": "continue"},
    )
    assert c0_resp.status_code == 202
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "reviewing"
    assert detail["current_review_index"] == 1
    assert detail["shots"][0]["status"] == "locked"
    assert detail["shots"][1]["status"] == "waiting_review"

    # 8. Continue clip 1 -> post-production -> completed
    c1_resp = await client.post(
        f"/api/v1/web/projects/{proj_id}/clips/1/review",
        json={"action": "continue"},
    )
    assert c1_resp.status_code == 202
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "completed"
    assert detail["final_video"] is not None
    final_asset_id = detail["final_video"]["asset_id"]
    cover_asset_id = detail["final_video"]["cover_asset_id"]
    assert final_asset_id
    assert cover_asset_id

    # No server filesystem path or Feishu-only chat prompt should leak in Web API responses
    serialized_detail = json.dumps(detail, ensure_ascii=False)
    assert str(output_dir) not in serialized_detail
    for feishu_phrase in (
        "回复：1.继续",
        "发「确认」",
        "发『确认』",
        "直接回数字",
        "评分 8",
        "请手动发布到各平台",
    ):
        assert feishu_phrase not in serialized_detail, f"Feishu-only cue leaked to web: {feishu_phrase}"

    # 9. Asset serving: full 200, HTTP Range 206, and download=1 header
    full_vid = await client.get(f"/api/v1/web/assets/{final_asset_id}")
    assert full_vid.status_code == 200
    assert full_vid.headers.get("accept-ranges") == "bytes"
    total_bytes = len(full_vid.content)
    assert total_bytes > 1000

    range_vid = await client.get(
        f"/api/v1/web/assets/{final_asset_id}",
        headers={"Range": "bytes=0-99"},
    )
    assert range_vid.status_code == 206
    assert range_vid.headers.get("content-range") == f"bytes 0-99/{total_bytes}"
    assert len(range_vid.content) == 100
    assert range_vid.content == full_vid.content[:100]

    dl_vid = await client.get(f"/api/v1/web/assets/{final_asset_id}?download=1")
    assert dl_vid.status_code == 200
    assert "attachment;" in (dl_vid.headers.get("content-disposition") or "")

    # 10. Score final video (1-10)
    score_resp = await client.post(
        f"/api/v1/web/projects/{proj_id}/score",
        json={"score": 8},
    )
    assert score_resp.status_code == 200
    score_data = score_resp.json()
    assert score_data["score"] == 8
    assert score_data["project_id"] == proj_id

    # 11. Canvas / Grid storyboard API: real web asset URLs, non-zero regen cost, real review events
    sb_id = detail["storyboard_id"]
    sb_resp = await client.get(f"/api/v1/storyboards/{sb_id}")
    assert sb_resp.status_code == 200
    sb_data = sb_resp.json()
    assert sb_data["cost_summary"]["regen_total_cny"] > 0
    assert sb_data["clip_nodes"][0]["cost"]["regen_count"] >= 1
    assert sb_data["clip_nodes"][0]["cost"]["regen_total_cny"] > 0
    assert sb_data["clip_nodes"][0]["preview"]["video_url"].startswith("/api/v1/web/assets/")
    assert str(output_dir) not in json.dumps(sb_data, ensure_ascii=False)

    ev_resp = await client.get(f"/api/v1/storyboards/{sb_id}/events")
    assert ev_resp.status_code == 200
    sb_events = ev_resp.json()
    assert len(sb_events) >= 3
    assert any(e["decision"] == "regen" for e in sb_events)
    assert any(e["decision"] == "continue" for e in sb_events)


@pytest.mark.asyncio
async def test_sse_replay_after_disconnect_and_last_event_id(web_env):
    """SSE endpoint replays missed events via ?after= and Last-Event-ID in order with no duplicates."""
    app: FastAPI = web_env["app"]
    sf = web_env["session_factory"]

    proj_id = f"proj-{uuid.uuid4().hex[:8]}"
    async with sf() as db_sess:
        db_sess.add(
            WebProject(
                id=proj_id,
                title="SSE测试项目",
                theme="SSE测试主题",
                mode="vertical",
                status="planned",
                conversation_id=f"web:{proj_id}",
            )
        )
        await db_sess.commit()

    ev1 = await append_project_event(proj_id, "text", {"text": "事件一"})
    ev2 = await append_project_event(proj_id, "text", {"text": "事件二"})
    ev3 = await append_project_event(proj_id, "progress", {"step": "clip", "done": 1, "total": 2})

    async def _push_live():
        await asyncio.sleep(0.05)
        await append_project_event(proj_id, "text", {"text": "实时事件四"})

    # Replay via ?after=ev1.id + receive 1 live event
    status, hdrs, got_after = await _collect_asgi_sse(
        app,
        f"/api/v1/web/projects/{proj_id}/events",
        query_string=f"after={ev1['id']}",
        count=3,
        on_start=_push_live,
    )
    assert status == 200
    assert "text/event-stream" in hdrs.get("content-type", "")
    ids_after = [e["id"] for e in got_after]
    assert ids_after[0] == ev2["id"]
    assert ids_after[1] == ev3["id"]
    assert got_after[2]["payload"]["text"] == "实时事件四"
    assert len(set(ids_after)) == len(ids_after)

    # Replay via Last-Event-ID header
    status2, _, got_header = await _collect_asgi_sse(
        app,
        f"/api/v1/web/projects/{proj_id}/events",
        headers={"Last-Event-ID": str(ev2["id"])},
        count=2,
    )
    assert status2 == 200
    assert [e["id"] for e in got_header] == [ev3["id"], ids_after[2]]


@pytest.mark.asyncio
async def test_web_auth_and_asset_path_traversal(web_env, monkeypatch):
    """When WEB_ACCESS_TOKEN is set, endpoints require Bearer (or ?token= for SSE/assets), and path traversal is blocked."""
    app: FastAPI = web_env["app"]
    client: httpx.AsyncClient = web_env["client"]
    sf = web_env["session_factory"]
    output_dir: Path = web_env["output_dir"]

    token = "roundw-secret-token-123"
    monkeypatch.setenv("WEB_ACCESS_TOKEN", token)
    auth_headers = {"Authorization": f"Bearer {token}"}

    # Options requires Bearer
    assert (await client.get("/api/v1/web/options")).status_code == 401
    assert (
        await client.get("/api/v1/web/options", headers={"Authorization": "Bearer wrong"})
    ).status_code == 401
    assert (await client.get("/api/v1/web/options", headers=auth_headers)).status_code == 200

    # Create project + real file inside output_dir
    proj_id = f"proj-{uuid.uuid4().hex[:8]}"
    sample_file = output_dir / "job_auth" / "sample.jpg"
    sample_file.parent.mkdir(parents=True, exist_ok=True)
    sample_file.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg-data")

    async with sf() as db_sess:
        db_sess.add(
            WebProject(
                id=proj_id,
                title="鉴权测试",
                theme="鉴权测试",
                mode="vertical",
                status="completed",
                conversation_id=f"web:{proj_id}",
            )
        )
        await db_sess.commit()

    asset = await register_project_asset(proj_id, str(sample_file), title="sample.jpg", kind="image")
    assert asset is not None

    # Asset endpoint rejects missing token, accepts ?token= and Bearer
    assert (await client.get(f"/api/v1/web/assets/{asset.id}")).status_code == 401
    assert (await client.get(f"/api/v1/web/assets/{asset.id}?token=wrong")).status_code == 401
    ok_q = await client.get(f"/api/v1/web/assets/{asset.id}?token={token}")
    assert ok_q.status_code == 200
    assert ok_q.content == b"\xff\xd8\xff\xe0fake-jpeg-data"

    # SSE endpoint rejects missing token, accepts ?token=
    status_unauth, _, _ = await _collect_asgi_sse(
        app, f"/api/v1/web/projects/{proj_id}/events", count=1
    )
    assert status_unauth == 401

    await append_project_event(proj_id, "text", {"text": "鉴权SSE消息"})
    status_ok, _, evs_ok = await _collect_asgi_sse(
        app,
        f"/api/v1/web/projects/{proj_id}/events",
        query_string=f"token={token}",
        count=1,
    )
    assert status_ok == 200
    assert evs_ok[0]["payload"]["text"] == "鉴权SSE消息"

    # Path traversal in URL asset_id is rejected
    assert (
        await client.get("/api/v1/web/assets/..%2Fetc%2Fpasswd", headers=auth_headers)
    ).status_code == 400
    assert (
        await client.get("/api/v1/web/assets/nested/file.mp4", headers=auth_headers)
    ).status_code == 400

    # Tampered DB rel_path escaping output_dir is rejected with 403
    evil_id = f"evil-{uuid.uuid4().hex[:8]}"
    async with sf() as db_sess:
        db_sess.add(
            WebAsset(
                id=evil_id,
                project_id=proj_id,
                kind="file",
                title="passwd",
                rel_path="../../etc/passwd",
                mime_type="text/plain",
            )
        )
        await db_sess.commit()

    evil_resp = await client.get(f"/api/v1/web/assets/{evil_id}", headers=auth_headers)
    assert evil_resp.status_code == 403


@pytest.mark.asyncio
async def test_unauth_mode_only_allows_loopback(web_env, monkeypatch):
    """When WEB_ACCESS_TOKEN is unset, only 127.0.0.1 / ::1 loopback requests are allowed."""
    app: FastAPI = web_env["app"]
    monkeypatch.delenv("WEB_ACCESS_TOKEN", raising=False)

    # Loopback IPv4 & IPv6 allowed
    for host in ("127.0.0.1", "::1"):
        transport = httpx.ASGITransport(app=app, client=(host, 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            resp = await c.get("/api/v1/web/options")
            assert resp.status_code == 200

    # Non-loopback remote IP rejected with 401 and clear reason
    remote_transport = httpx.ASGITransport(app=app, client=("192.168.1.88", 54321))
    async with httpx.AsyncClient(transport=remote_transport, base_url="http://testserver") as c:
        resp = await c.get("/api/v1/web/options")
        assert resp.status_code == 401
        assert "WEB_ACCESS_TOKEN" in resp.json()["detail"]

    # Reverse-proxied non-loopback via X-Forwarded-For also rejected
    loopback_transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(transport=loopback_transport, base_url="http://testserver") as c:
        resp = await c.get("/api/v1/web/options", headers={"X-Forwarded-For": "203.0.113.10"})
        assert resp.status_code == 401
        assert "WEB_ACCESS_TOKEN" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_busy_project_returns_409_but_other_projects_go_ahead(web_env):
    """Work queued or running for one project blocks only that project, not the others."""
    client: httpx.AsyncClient = web_env["client"]

    create_resp = await client.post(
        "/api/v1/web/projects",
        json={"theme": "并发门控测试", "mode": "vertical"},
    )
    assert create_resp.status_code == 201
    proj_id = create_resp.json()["id"]

    queue = get_generation_queue()
    # held under another workspace, so the second project's own run is not stuck behind it
    # (the test client waits for background work)
    ticket = queue.claim(proj_id, "another-ws", "in flight")
    try:
        assert (await client.get(f"/api/v1/web/projects/{proj_id}")).json()["queue"]["state"] in ("running", "waiting")

        r_create = await client.post(
            "/api/v1/web/projects",
            json={"theme": "另一个项目", "mode": "vertical"},
        )
        assert r_create.status_code == 201

        r_select = await client.post(f"/api/v1/web/projects/{proj_id}/plans/1/select")
        assert r_select.status_code == 409
        assert BUSY_MESSAGE in r_select.json()["detail"]

        r_gen = await client.post(f"/api/v1/web/projects/{proj_id}/generate")
        assert r_gen.status_code == 409

        r_rev = await client.post(
            f"/api/v1/web/projects/{proj_id}/clips/0/review",
            json={"action": "continue"},
        )
        assert r_rev.status_code == 409

        await update_project_fields(proj_id, status="interrupted")
        r_res = await client.post(f"/api/v1/web/projects/{proj_id}/resume")
        assert r_res.status_code == 409
    finally:
        queue.drop(ticket)
    assert (await client.get(f"/api/v1/web/projects/{proj_id}")).json()["queue"] is None


@pytest.mark.asyncio
async def test_interrupted_recovery_and_resume(web_env):
    """Projects stuck in generating are marked interrupted on restart and can resume from next ungenerated clip."""
    client: httpx.AsyncClient = web_env["client"]
    sf = web_env["session_factory"]

    # Create -> select -> generate clip 0 -> lock clip 0 (leaving clip 1 pending/interrupted)
    proj_id = (
        await client.post(
            "/api/v1/web/projects",
            json={"theme": "断点续跑测试", "mode": "vertical"},
        )
    ).json()["id"]
    await client.post(f"/api/v1/web/projects/{proj_id}/plans/1/select")
    await client.post(f"/api/v1/web/projects/{proj_id}/generate")

    # Simulate clip 0 already locked & process killed while generating clip 1
    store = web_env["store"]
    conv_id = f"web:{proj_id}"
    state = await store.get(conv_id)
    review = dict(state.payload["pending_visual_clip_review"])
    clips = [dict(c) for c in review["enriched_clips"]]
    clips[0]["status"] = "locked"
    clips[1]["status"] = "pending"
    review["enriched_clips"] = clips
    review["current_index"] = 1
    await store.save(conv_id, pending_visual_clip_review=review)
    await update_project_fields(proj_id, status="generating")

    # Startup recovery marks it interrupted
    interrupted_ids = await mark_interrupted_projects()
    assert proj_id in interrupted_ids

    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "interrupted"

    # Verify interrupted event was recorded
    async with sf() as db_sess:
        evs = (
            await db_sess.execute(
                select(WebProjectEvent).where(WebProjectEvent.project_id == proj_id)
            )
        ).scalars().all()
        assert any(
            e.type == "status" and (e.payload or {}).get("status") == "interrupted"
            for e in evs
        )

    # Resume from clip 1
    resume_resp = await client.post(f"/api/v1/web/projects/{proj_id}/resume")
    assert resume_resp.status_code == 202
    assert resume_resp.json()["resume_index"] == 1

    # Clip 1 should now be ready for review, and continuing finishes the video
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "reviewing"
    assert detail["current_review_index"] == 1

    fin_resp = await client.post(
        f"/api/v1/web/projects/{proj_id}/clips/1/review",
        json={"action": "continue"},
    )
    assert fin_resp.status_code == 202

    final_detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert final_detail["status"] == "completed"
    assert final_detail["final_video"] is not None
    assert final_detail["final_video"]["asset_id"]


async def _interrupted_after_shot(web_env, shots: int, *, during: str) -> str:
    """A project whose last filmed shot still says "waiting for review" when the server restarts.

    That is what is stored while the next shot is filmed (or the final video is made): the review
    is only saved again once that work succeeds.
    """
    client: httpx.AsyncClient = web_env["client"]
    project = (await client.post("/api/v1/web/projects", json={"theme": "续跑不重拍", "mode": "vertical"})).json()["id"]
    await client.post(f"/api/v1/web/projects/{project}/plans/1/select")
    await client.post(f"/api/v1/web/projects/{project}/generate")
    for index in range(shots - 1):
        await client.post(f"/api/v1/web/projects/{project}/clips/{index}/review", json={"action": "continue"})
    await update_project_fields(project, status=during)
    assert project in await mark_interrupted_projects()
    return project


@pytest.mark.asyncio
@pytest.mark.parametrize("shots,during", [(1, "generating"), (2, "postprod")])
async def test_resume_does_not_film_a_finished_shot_again(web_env, shots, during):
    client: httpx.AsyncClient = web_env["client"]
    project = await _interrupted_after_shot(web_env, shots, during=during)
    url, index = f"/api/v1/web/projects/{project}", shots - 1
    before = (await client.get(url)).json()
    assert len(before["shots"][index]["versions"]) == 1

    resumed = await client.post(f"{url}/resume")
    assert resumed.status_code == 202
    after = (await client.get(url)).json()
    assert (len(after["shots"][index]["versions"]), after["cost"]["spent_cny"]) == (1, before["cost"]["spent_cny"])
    assert (after["status"], after["current_review_index"], after["error"]) == ("reviewing", index, "")
    assert resumed.json() == {"project_id": project, "status": "reviewing", "resume_index": index}

    # Continuing from there finishes the video with one take per shot.
    for i in range(index, len(after["shots"])):
        assert (await client.post(f"{url}/clips/{i}/review", json={"action": "continue"})).status_code == 202
    done = (await client.get(url)).json()
    assert done["status"] == "completed"
    assert [len(s["versions"]) for s in done["shots"]] == [1] * len(done["shots"])


@pytest.mark.asyncio
async def test_resume_still_collects_a_video_that_is_running(web_env, monkeypatch):
    """A retake the provider has taken but not returned is collected, not left behind."""
    client: httpx.AsyncClient = web_env["client"]
    project = await _interrupted_after_shot(web_env, 1, during="generating")
    started = []

    async def collect(self, conversation_id, review, *, start_index=0, **_):
        started.append(start_index)

    monkeypatch.setattr(web_api.GenerationOrchestrator, "open_video", classmethod(lambda *_: {"task_id": "t1"}))
    monkeypatch.setattr(web_api.GenerationOrchestrator, "generate_next_clip", collect)
    assert (await client.post(f"/api/v1/web/projects/{project}/resume")).json()["status"] == "generating"
    assert started == [0]


@pytest.mark.asyncio
async def test_resume_films_a_shot_again_when_its_take_is_lost(web_env):
    client: httpx.AsyncClient = web_env["client"]
    project = await _interrupted_after_shot(web_env, 1, during="generating")
    store, conv = web_env["store"], f"web:{project}"
    review = (await store.get(conv)).payload["pending_visual_clip_review"]
    for take in review["enriched_clips"][0]["versions"]:
        take["path"] += ".gone"
    review["current_clip_path"] += ".gone"
    await store.save(conv, pending_visual_clip_review=review)

    assert (await client.post(f"/api/v1/web/projects/{project}/resume")).json()["status"] == "generating"
    detail = (await client.get(f"/api/v1/web/projects/{project}")).json()
    assert detail["status"] == "reviewing" and detail["shots"][0]["versions"][-1]["n"] == 2


@pytest.mark.asyncio
async def test_regenerate_with_several_candidates_keeps_every_take(web_env):
    """Canvas side-by-side pick: one regenerate request shoots N takes, all kept as one batch."""
    client: httpx.AsyncClient = web_env["client"]
    proj_id = (
        await client.post("/api/v1/web/projects", json={"theme": "多候选并排挑", "mode": "vertical"})
    ).json()["id"]
    await client.post(f"/api/v1/web/projects/{proj_id}/plans/1/select")
    assert (await client.post(f"/api/v1/web/projects/{proj_id}/generate")).status_code == 202
    shot = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()["shots"][0]
    assert len(shot["versions"]) == 1
    assert shot["versions"][0]["batch"] == ""

    too_many = await client.post(
        f"/api/v1/web/projects/{proj_id}/clips/0/review",
        json={"action": "regenerate", "note": "光线暖一点", "candidates": 5},
    )
    assert too_many.status_code == 422

    base = f"/api/v1/web/projects/{proj_id}/clips/0"
    order = {"action": "regenerate", "note": "光线暖一点", "candidates": 3}
    assert (await client.post(base+"/review", json=order)).status_code == 409
    quote = (await client.post(base+"/take-quote", json=order)).json()
    resp = await client.post(base+"/review", json={
        **order, "request_id": "regen-3", "quote_id": quote["quote_id"], "max_cost_cny": quote["total_cny"]})
    assert resp.status_code == 202

    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "reviewing"
    assert detail["current_review_index"] == 0
    shot = detail["shots"][0]
    assert [v["n"] for v in shot["versions"]] == [1, 2, 3, 4]
    batches = {v["batch"] for v in shot["versions"][1:]}
    assert len(batches) == 1 and "" not in batches
    assert shot["current_version"] == 4
    assert shot["regen_count"] >= 3

    # picking an earlier take of the batch is free and sticks
    pick = await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/versions/2/select")
    assert pick.status_code == 200
    assert (await client.get(f"/api/v1/web/projects/{proj_id}")).json()["shots"][0]["current_version"] == 2


async def _project_reviewing_second_shot(client: httpx.AsyncClient, theme: str) -> str:
    proj_id = (await client.post("/api/v1/web/projects", json={"theme": theme, "mode": "vertical"})).json()["id"]
    await client.post(f"/api/v1/web/projects/{proj_id}/plans/1/select")
    assert (await client.post(f"/api/v1/web/projects/{proj_id}/generate")).status_code == 202
    resp = await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/review", json={"action": "continue"})
    assert resp.status_code == 202
    return proj_id


@pytest.mark.asyncio
async def test_reshoot_locked_shot_during_review_keeps_review_position(web_env):
    client: httpx.AsyncClient = web_env["client"]
    output_dir: Path = web_env["output_dir"]
    proj_id = await _project_reviewing_second_shot(client, "锁定镜头单独重拍")
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["current_review_index"] == 1
    assert [s["reshootable"] for s in detail["shots"]] == [True, False]
    locked_v = detail["shots"][0]["current_version"]

    # the shot under review is regenerated the normal way, not re-shot
    bad = await client.post(f"/api/v1/web/projects/{proj_id}/clips/1/reshoot", json={"note": "近一点"})
    assert bad.status_code == 400

    base = f"/api/v1/web/projects/{proj_id}/clips/0"
    order = {"note": "光线暖一点", "candidates": 2}
    quote = (await client.post(base+"/take-quote", json={**order, "action": "reshoot"})).json()
    resp = await client.post(base+"/reshoot", json={
        **order, "request_id": "reshoot-2", "quote_id": quote["quote_id"], "max_cost_cny": quote["total_cny"]})
    assert resp.status_code == 202
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "reviewing"
    assert detail["current_review_index"] == 1
    shot0, shot1 = detail["shots"]
    assert shot0["status"] == "locked"
    assert len(shot0["versions"]) == locked_v + 2
    assert shot0["current_version"] == locked_v  # the locked take stays until one is picked
    assert len({v["batch"] for v in shot0["versions"][-2:]}) == 1
    assert shot1["status"] == "waiting_review"

    # picking a new take of the locked shot puts that file in place, free of charge
    new_v = shot0["versions"][-1]["n"]
    pick = await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/versions/{new_v}/select")
    assert pick.status_code == 200
    assert pick.json()["shots"][0]["current_version"] == new_v
    clip_files = sorted(output_dir.rglob("clip_01.mp4"))
    version_files = sorted(output_dir.rglob(f"clip_01_v{new_v}.mp4"))
    assert clip_files and version_files
    assert clip_files[0].read_bytes() == version_files[0].read_bytes()

    # review carries on where it was
    cont = await client.post(f"/api/v1/web/projects/{proj_id}/clips/1/review", json={"action": "continue"})
    assert cont.status_code == 202
    assert (await client.get(f"/api/v1/web/projects/{proj_id}")).json()["status"] == "completed"


@pytest.mark.asyncio
async def test_reshoot_after_final_video_then_recompose(web_env):
    client: httpx.AsyncClient = web_env["client"]
    proj_id = await _project_reviewing_second_shot(client, "成片后改镜头")
    await client.post(f"/api/v1/web/projects/{proj_id}/clips/1/review", json={"action": "continue"})
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "completed"
    # the shots and their takes survive the final video
    assert all(s["versions"] for s in detail["shots"])
    assert [s["reshootable"] for s in detail["shots"]] == [True, True]
    assert detail["final_stale"] is False
    assert detail["recompose_cost_cny"] >= 0
    first_video = detail["final_video"]["video_id"]

    # nothing changed yet: recompose is allowed but switching to the same take keeps it fresh
    resp = await client.post(f"/api/v1/web/projects/{proj_id}/clips/1/reshoot", json={"note": "镜头远一点"})
    assert resp.status_code == 202
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "completed"
    shot1 = detail["shots"][1]
    assert len(shot1["versions"]) == 2
    assert shot1["current_version"] == 1
    assert detail["final_stale"] is False

    pick = await client.post(f"/api/v1/web/projects/{proj_id}/clips/1/versions/2/select")
    assert pick.status_code == 200
    assert pick.json()["final_stale"] is True

    rec = await client.post(f"/api/v1/web/projects/{proj_id}/recompose")
    assert rec.status_code == 202
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "completed"
    assert detail["final_stale"] is False
    assert detail["shots"][1]["current_version"] == 2
    assert detail["final_video"]["video_id"] and detail["final_video"]["video_id"] != first_video


@pytest.mark.asyncio
async def test_switching_a_take_flags_the_chained_next_shot_and_rechain_fixes_it(web_env, monkeypatch):
    client: httpx.AsyncClient = web_env["client"]
    monkeypatch.setattr(get_settings(), "first_frame_strategy", "chain")
    proj_id = await _project_reviewing_second_shot(client, "下一镜接新尾帧")
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    shot0, shot1 = detail["shots"]
    assert shot1["first_frame_source"] == "chain"
    assert shot1["versions"][0]["chained_from"] == 1
    assert shot1["chain_stale"] is False

    # rechain is only for a shot that continues the previous one, and never for shot 1
    bad = await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/reshoot", json={"rechain": True})
    assert bad.status_code == 400
    # a plain re-shoot still needs a note
    assert (await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/reshoot", json={})).status_code == 422

    await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/reshoot", json={"note": "暖一点"})
    pick = await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/versions/2/select")
    assert pick.status_code == 200
    detail = pick.json()
    # shot 2 is under review and still starts from v1's last frame
    assert detail["shots"][1]["chain_stale"] is True

    # regenerating the shot under review chains from the new last frame
    resp = await client.post(
        f"/api/v1/web/projects/{proj_id}/clips/1/review", json={"action": "regenerate", "note": "接上一段新的结尾画面"}
    )
    assert resp.status_code == 202
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    shot1 = detail["shots"][1]
    assert shot1["current_version"] == 2
    assert shot1["versions"][-1]["chained_from"] == 2
    assert shot1["chain_stale"] is False

    # after the final video: switch shot 1 back, shot 2 no longer lines up; rechain shoots a new take
    await client.post(f"/api/v1/web/projects/{proj_id}/clips/1/review", json={"action": "continue"})
    await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/versions/1/select")
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "completed"
    assert detail["shots"][1]["chain_stale"] is True
    prompt_before = detail["shots"][1]["kling_prompt"]

    resp = await client.post(f"/api/v1/web/projects/{proj_id}/clips/1/reshoot", json={"rechain": True})
    assert resp.status_code == 202
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    shot1 = detail["shots"][1]
    new_take = shot1["versions"][-1]
    assert new_take["chained_from"] == 1 and new_take["note"] == "接上一段新的结尾画面"
    assert shot1["kling_prompt"] == prompt_before  # prompts are left alone
    assert shot1["chain_stale"] is True  # still on the old take until it is picked
    pick = await client.post(f"/api/v1/web/projects/{proj_id}/clips/1/versions/{new_take['n']}/select")
    assert pick.json()["shots"][1]["chain_stale"] is False
    assert pick.json()["final_stale"] is True


def test_chained_shots_get_hard_cuts_and_scene_changes_keep_the_style_transition():
    from services.generation.orchestrator import GenerationOrchestrator as GO

    def clip(no: int, src: str, chained_from=None, current=1) -> dict:
        return {
            "clip_no": no,
            "first_frame_source": src,
            "current_version": current,
            "versions": [{"n": 1, "first_frame_source": src, "chained_from": chained_from}]
            + ([{"n": 2, "first_frame_source": "fresh"}] if current == 2 else []),
        }

    clips = [clip(1, "fresh"), clip(2, "chain", 1), clip(3, "fresh"), clip(4, "chain", 1)]
    paths = [f"/o/clip_{i:02d}.mp4" for i in (1, 2, 3, 4)]
    kinds = [t["type"] for t in GO._boundary_transitions(clips, paths, "fade", 0.3)]
    assert kinds == ["cut", "fade", "cut"]

    # shot 2 failed and is missing: shot 3 is not glued to shot 1 by a cut
    kinds = [t["type"] for t in GO._boundary_transitions(clips, [paths[0], paths[2], paths[3]], "fade", 0.3)]
    assert kinds == ["fade", "cut"]

    # shot 1 switched to v2 after shot 2 chained from v1: frames differ, keep the fade
    clips[0] = clip(1, "fresh", current=2)
    kinds = [t["type"] for t in GO._boundary_transitions(clips, paths, "fade", 0.3)]
    assert kinds == ["fade", "fade", "cut"]


@pytest.mark.asyncio
async def test_pick_first_frame_before_shooting_the_video(web_env):
    """Phase 1: make several opening images for a shot, pick one, then the video starts from it."""
    client: httpx.AsyncClient = web_env["client"]
    store = web_env["store"]
    proj_id = (await client.post("/api/v1/web/projects", json={"theme": "先挑图再拍视频", "mode": "vertical"})).json()["id"]
    detail = (await client.post(f"/api/v1/web/projects/{proj_id}/plans/1/select")).json()
    assert detail["status"] == "storyboard_ready"
    assert [s["frame_pickable"] for s in detail["shots"]] == [True, True]
    assert detail["shots"][0]["frame_options"] == [] and detail["shots"][0]["frame_pick"] == 0

    assert (await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/frames", json={"n": 5})).status_code == 422
    resp = await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/frames", json={"n": 3})
    assert resp.status_code == 202
    assert resp.json()["estimated_cost_cny"] > 0
    more = await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/frames", json={"n": 1, "note": "暖色"})
    assert more.status_code == 202

    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "storyboard_ready"  # back where it was
    opts = detail["shots"][0]["frame_options"]
    assert [o["n"] for o in opts] == [1, 2, 3, 4]
    assert opts[3]["note"] == "暖色"
    assert all(o["url"].startswith("/api/v1/web/assets/") for o in opts)

    assert (await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/frames/pick", json={"n": 9})).status_code == 400
    assert (await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/frames/pick", json={"n": 2})).status_code == 200
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    shot0 = detail["shots"][0]
    assert shot0["frame_pick"] == 2
    assert shot0["first_frame_url"] == opts[1]["url"]

    # the video of shot 1 is shot from the picked image
    assert (await client.post(f"/api/v1/web/projects/{proj_id}/generate")).status_code == 202
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    shot0 = detail["shots"][0]
    assert shot0["status"] == "waiting_review"
    assert shot0["first_frame_source"] == "picked"
    assert shot0["versions"][0]["first_frame_source"] == "picked"
    assert shot0["first_frame_url"] == opts[1]["url"]
    assert [s["frame_pickable"] for s in detail["shots"]] == [True, True]

    # every pick is kept with the scores shown, for checking automatic scoring later
    proj = await web_api._load_project_or_404(proj_id)
    picks = (await store.get(proj.conversation_id)).payload["pending_visual_clip_review"]["frame_picks"]
    assert picks[-1]["picked"] == 2 and len(picks[-1]["shown"]) == 4

    # once a shot has passed, its opening image is changed by re-shooting instead
    assert (await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/review", json={"action": "continue"})).status_code == 202
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["status"] == "reviewing"
    assert [s["frame_pickable"] for s in detail["shots"]] == [False, True]
    late = await client.post(f"/api/v1/web/projects/{proj_id}/clips/0/frames", json={"n": 1})
    assert late.status_code == 400


@pytest.mark.asyncio
async def test_shot_params_are_saved_and_used_when_shooting(web_env):
    client: httpx.AsyncClient = web_env["client"]
    opts = (await client.get("/api/v1/web/options")).json()
    assert {o["value"] for o in opts["shot_params"]["size"]} >= {"close", "detail"}

    proj_id = (await client.post("/api/v1/web/projects", json={"theme": "镜头参数", "mode": "vertical"})).json()["id"]
    await client.post(f"/api/v1/web/projects/{proj_id}/plans/1/select")
    bad = await client.patch(f"/api/v1/web/projects/{proj_id}/shots/0", json={"shot_params": {"size": "huge"}})
    assert bad.status_code == 400
    ok = await client.patch(
        f"/api/v1/web/projects/{proj_id}/shots/0", json={"shot_params": {"size": "detail", "move": "push_in"}}
    )
    assert ok.status_code == 200
    detail = (await client.get(f"/api/v1/web/projects/{proj_id}")).json()
    assert detail["shots"][0]["shot_params"] == {"size": "detail", "move": "push_in"}
    assert detail["shots"][1]["shot_params"] == {}

    seen: list[dict] = []
    import layers.L3_visual.image_to_video as i2v_mod

    orig = i2v_mod.generate_clip

    async def spy(**kwargs):
        seen.append(kwargs)
        return await orig(**kwargs)

    # Restore the spy before web_env uninstalls the fake generator.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(i2v_mod, "generate_clip", spy)
        assert (await client.post(f"/api/v1/web/projects/{proj_id}/generate")).status_code == 202
    assert "macro" in seen[0]["image_prompt"] and "push-in" in seen[0]["kling_prompt"]
    assert seen[0]["camera_control"]["type"] == "push_in"

    # clearing them is allowed while the shot is not shot yet
    cleared = await client.patch(f"/api/v1/web/projects/{proj_id}/shots/1", json={"shot_params": {}})
    assert cleared.status_code == 200
