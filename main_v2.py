"""
myAiVideos v3 — 企业级重建入口
Phase 3: 数据驱动 + 基础设施 (PostgreSQL + Redis + 热搜)
"""
import logging
import uuid

from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from config.settings import get_settings
from core.langfuse_client import flush as langfuse_flush
from core.langfuse_client import get_langfuse_client
from core.logging_setup import setup_logging
from core.trace_context import reset_current_trace_id, set_current_trace_id
from api.webhooks import router as webhook_router
from api.storyboard_api import router as storyboard_router
from api.clip_api import router as clip_router
from api.web_api import router as web_router
from api.account_api import router as account_router
from api import client_review
from api.commercial_canvas import router as commercial_canvas_router
from api.merchant_api import router as merchant_router
from api.merchant_media import router as merchant_media_router
from api.ecom_api import router as ecom_router
from api.effects_api import router as effects_router
from api.frames_api import router as frames_router
from api.materials_api import router as materials_router
from services.generation.fakes import install_fake_pipeline, is_fake_pipeline_enabled
from services.generation.web_notifier import mark_interrupted_projects

setup_logging("orchestrator")
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── Startup ──
    cfg = get_settings()
    cfg.ensure_dirs()

    if is_fake_pipeline_enabled():
        install_fake_pipeline()

    from layers.L2_creative.style_engine import load_all_templates
    templates = load_all_templates()
    log.info("已加载 %d 个风格模板: %s", len(templates), list(templates.keys()))

    # Initialize PostgreSQL
    from db.connection import init_db
    await init_db()
    log.info("PostgreSQL 连接就绪")

    # Publish user-created characters to the pipeline (the yaml examples need no DB)
    from services.characters.store import refresh_if_stale
    await refresh_if_stale(ttl_sec=0)

    # Mark any in-flight Web workbench projects as interrupted after restart
    from services.generation import take_budget
    # Turning off new purchases must not strand an existing hold.
    await take_budget.recover()
    from services.generation import scene_render
    await scene_render.recover()
    from services.generation import experiment_batch
    await experiment_batch.recover()
    await mark_interrupted_projects()

    # Initialize Redis (non-fatal for local Web fake-pipeline dev)
    try:
        from core.scheduler import get_redis, enqueue_job
        redis = await get_redis()
        await redis.ping()
        log.info("Redis 连接就绪")

        await enqueue_job("task_fetch_trending", "weibo")
        await enqueue_job("task_fetch_trending", "douyin")
        await enqueue_job("task_fetch_trending", "bilibili")
        log.info("热搜抓取任务已入队")
    except Exception as exc:
        log.warning("Redis 不可用，跳过热搜入队（不影响 Web 工作台本地运行）: %s", exc)

    get_langfuse_client()

    yield

    # ── Shutdown ──
    from db.connection import close_db
    from core.scheduler import close_redis
    langfuse_flush()
    await close_redis()
    await close_db()
    log.info("连接已关闭")


app = FastAPI(title="myAiVideos", version="3.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def trace_id_propagation(request: Request, call_next):
    """部署日补：透传 Java gateway 注入的 X-Trace-Id 到 Python 日志 + 响应头。

    M5/M9 生产观测演示：让 `grep <trace_id>` 能跨 Java + Python 两边日志找到同一条请求。
    """
    trace_id = request.headers.get("X-Trace-Id", "") or uuid.uuid4().hex[:16]
    token = set_current_trace_id(trace_id)
    try:
        log.info("[trace=%s] %s %s", trace_id, request.method, request.url.path)
        response = await call_next(request)
        response.headers["X-Trace-Id"] = trace_id
        return response
    finally:
        reset_current_trace_id(token)


app.include_router(webhook_router)
app.include_router(storyboard_router)
app.include_router(clip_router)
app.include_router(web_router)
app.include_router(ecom_router)
app.include_router(effects_router)
app.include_router(materials_router)
app.include_router(frames_router)
app.include_router(account_router)
app.include_router(merchant_router)
app.include_router(merchant_media_router)
app.include_router(commercial_canvas_router)
app.include_router(client_review.router)


@app.get("/health")
async def health():
    from core.scheduler import get_redis
    from db.connection import get_engine
    try:
        redis = await get_redis()
        await redis.ping()
        redis_ok = True
    except Exception:
        redis_ok = False

    return {
        "status": "ok",
        "version": "3.0.0",
        "redis": "connected" if redis_ok else "disconnected",
        "database": "configured",
    }
