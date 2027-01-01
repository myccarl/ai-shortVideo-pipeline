"""The product video pages and API, served to one window on this computer."""
from __future__ import annotations

import asyncio
import mimetypes
import time
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from desktop.key_check import check
from desktop.keys import NAMES, KeyStore

# Windows takes these from the registry, where other programs often break them;
# a script served as text/plain leaves the window blank.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")

APP_ID = "short-video-studio"


class KeysBody(BaseModel):
    keys: dict[str, str] = Field(..., max_length=10)


def create_app(web: Path, data: Path, port: int, open_window: Callable[[], bool] = lambda: True,
               *, store: KeyStore | None = None) -> FastAPI:
    import api.ecom_api as ecom
    from services.accounts import usage
    from services.accounts.context import SYSTEM
    from services.generation.fakes import is_fake_pipeline_enabled

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.last_seen = time.monotonic()
    app.state.offer_card_disabled_reason = "桌面版不支持价格卡"
    if store is None:
        store = KeyStore(data / "keys.dat")
        store.apply()
    key_lock = asyncio.Lock()
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origins = {f"http://{h}" for h in hosts}

    @app.middleware("http")
    async def only_this_window(request: Request, call_next):
        # Any website open in a browser here can send requests to this port, and they can
        # spend money. Refuse other sites, and other names pointed at this computer.
        origin = request.headers.get("origin")
        foreign = (request.headers.get("host") not in hosts or (origin is not None and origin not in origins)
                   or request.headers.get("sec-fetch-site") in ("cross-site", "same-site"))
        if foreign and not (request.method == "GET" and request.headers.get("host") in hosts
                            and request.headers.get("sec-fetch-mode") == "navigate"
                            and not request.url.path.startswith("/api/")):
            return JSONResponse({"detail": "只能从本机的窗口使用"}, status_code=403)
        app.state.last_seen = time.monotonic()
        if store.unavailable and request.method not in ("GET", "HEAD", "OPTIONS") and (
            request.url.path.startswith("/api/v1/web/") or request.url.path == "/api/v1/desktop/keys"
        ):
            return JSONResponse({"detail": "请先解锁钥匙串并重试读取"}, status_code=503)
        return await call_next(request)

    app.include_router(ecom.router)

    @app.get("/api/v1/web/auth/me")
    async def me():
        return {
            "me": {"user_id": None, "username": SYSTEM.username, "display_name": "本机", "is_admin": False,
                   "via_token": True, "workspace": {"id": SYSTEM.workspace_id, "name": "本机"}},
            "usage": await usage.summary(SYSTEM.workspace_id),
        }

    @app.get("/api/v1/desktop/ping")
    async def ping():
        return {"app": APP_ID}

    @app.post("/api/v1/desktop/open")
    async def show():
        return {"ok": await asyncio.to_thread(open_window)}

    @app.get("/api/v1/desktop/settings")
    async def settings():
        return {"keys": store.configured, "data_dir": str(data),
                "keychain_unavailable": store.unavailable, "fake_mode": is_fake_pipeline_enabled()}

    @app.post("/api/v1/desktop/keys/retry")
    async def retry_keys():
        async with key_lock:
            if store.unavailable:
                await asyncio.to_thread(store.apply)
            return await settings()

    @app.put("/api/v1/desktop/keys")
    async def save_keys(body: KeysBody):
        keys = {name: value.strip() for name, value in body.keys.items()}
        if not keys.keys() <= NAMES.keys():
            raise HTTPException(400, "没有这一项密钥")
        if any(len(v) > 500 or not v.isascii() or any(c.isspace() for c in v) for v in keys.values()):
            raise HTTPException(400, "密钥里不能有空格、换行或中文，请重新复制")
        new = [name for name, value in keys.items() if value]
        found = dict(zip(new, await asyncio.gather(*(check(name, keys[name]) for name in new))))
        try:
            # a wrong key never replaces one that may work
            accepted = {name: value for name, value in keys.items() if found.get(name) != "wrong"}
            if accepted:
                async with key_lock:
                    await asyncio.to_thread(store.save, accepted)
        except OSError:
            if store.unavailable:
                raise HTTPException(503, "请先解锁钥匙串并重试读取")
            if store.keychain is not None:
                raise HTTPException(500, "密钥没有存成功，请检查钥匙串权限后重试")
            raise HTTPException(500, "密钥没有存成功，请检查磁盘空间后重试")
        return {"keys": store.configured, "wrong": [n for n in new if found[n] == "wrong"],
                "unchecked": [n for n in new if found[n] == "unknown"]}

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def missing(path: str):
        raise HTTPException(404, "试验版还没有这个功能")

    app.mount("/assets", StaticFiles(directory=web / "assets"), name="assets")

    @app.get("/{path:path}")
    async def page(path: str):
        return FileResponse(web / "index.html", headers={"Cache-Control": "no-cache"})

    return app
