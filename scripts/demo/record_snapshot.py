"""Record the data behind the online demo (the workbench in read-only demo mode).

Runs the real FastAPI routes in-process on an in-memory SQLite database with the zero-cost
fake pipeline (no API keys, no network, nothing paid), walks through a few typical jobs as a
signed-in customer, then saves every response the pages read:

    sl-vue/public/demo-data/snapshot.json        {"GET /api/v1/web/projects": {...}, ...}
    sl-vue/public/demo-data/demo-assets/*        images and videos those responses point to

The fake pipeline draws placeholder frames, so for a good-looking demo pass real material:
--images (jpg/png, used for character photos, product photos and every recorded image) and
--videos (mp4, used for every recorded video). They are assigned in turn, sorted by name.

    .venv/bin/python scripts/demo/record_snapshot.py --images media/stills --videos media/clips
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import itertools
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ["WEB_FAKE_PIPELINE"] = "1"
os.environ.pop("WEB_ACCESS_TOKEN", None)

import httpx
from fastapi import FastAPI

W = "/api/v1/web"
E = f"{W}/ecom"
OUT = ROOT / "sl-vue" / "public" / "demo-data"
URL_KEYS = ("url", "urls")
MEDIA_PREFIXES = ("/api/v1/web/assets/", "/api/v1/web/character-assets/", "/api/v1/web/ecom/")
DEMO_PASSWORD = "demo-only-" + base64.urlsafe_b64encode(os.urandom(9)).decode()

PROJECTS = [
    # (theme, how far to take it)
    ("一杯手冲咖啡是怎么做出来的", "done"),
    ("35 岁辞职去大理开咖啡馆，一年后她怎么样了", "reviewing"),
    ("城市夜跑：给自己的 30 分钟", "planned"),
]
CHARACTERS = [
    ("林知夏", "28岁女性，齐肩黑发，米白色西装，干练知性，财经主持人气质", "财经与科技栏目主持"),
    ("陈屿", "32岁男性，短发，深灰毛衣，温和沉稳，纪录片旁白气质", "人文纪录片讲述者"),
]
PRODUCT = {
    "title": "澜境 修护精华液 30ml",
    "details": "积雪草+神经酰胺双重修护，舒缓泛红；轻薄水润不黏腻；敏感肌可用",
    "price": "¥199",
    "price_note": "到手价",
    "cta": "点击下方链接",
    "category": "hard_goods",
}
BRAND = {"name": "澜境 LANJING", "slogan": "让肌肤回到平静", "color": "#1f3a5f", "end_card": True}


def _placeholder_png() -> bytes:
    from PIL import Image

    img = Image.new("RGB", (720, 1280), (31, 58, 95))
    from io import BytesIO

    buf = BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


class Media:
    """Real material to put in place of the fake pipeline's placeholder frames."""

    def __init__(self, images: Path | None, videos: Path | None) -> None:
        pick = lambda d, exts: sorted(p for p in d.iterdir() if p.suffix.lower() in exts) if d else []
        self.images = pick(images, {".jpg", ".jpeg", ".png", ".webp"})
        self.videos = pick(videos, {".mp4"})
        self._img = itertools.cycle(self.images) if self.images else None
        self._vid = itertools.cycle(self.videos) if self.videos else None

    def image(self) -> tuple[str, bytes]:
        if self._img is None:
            return "placeholder.png", _placeholder_png()
        p = next(self._img)
        return p.name, p.read_bytes()

    def data_url(self) -> dict[str, str]:
        name, raw = self.image()
        return {"filename": name, "data_base64": base64.b64encode(raw).decode()}

    def replace(self, kind: str) -> tuple[bytes, str] | None:
        cycle = self._img if kind == "image" else self._vid
        if cycle is None:
            return None
        p = next(cycle)
        return p.read_bytes(), p.suffix.lower()


def build_app(output_dir: Path):
    import db.connection as db_connection
    import services.generation.web_notifier as web_notifier_mod
    from api import account_api, clip_api, ecom_api, frames_api, materials_api, storyboard_api, web_api
    from config.settings import get_settings
    from services.generation import state as state_mod
    from services.generation.fakes import install_fake_pipeline
    from services.generation.state import ConversationStateStore
    from services.generation.web_notifier import InProcessEventBroadcaster
    from tests.test_web_api import _build_sqlite_session_factory

    sf, _engine = _build_sqlite_session_factory()
    store = ConversationStateStore(session_factory=sf)
    broadcaster = InProcessEventBroadcaster()
    db_connection.get_session_factory = lambda: sf
    for mod in (storyboard_api, clip_api):
        mod.get_session_factory = lambda: sf
    import layers.L2_creative.generation_session as gen_session_mod
    import layers.L2_creative.rating_service as rating_service_mod
    import layers.L3_visual.regenerate as regen_mod

    for mod in (gen_session_mod, rating_service_mod, regen_mod):
        mod.get_session_factory = lambda: sf
    state_mod._default_store = store
    web_api._get_state_store = lambda: store
    web_notifier_mod._default_broadcaster = broadcaster
    web_api.get_event_broadcaster = lambda: broadcaster
    get_settings().output_dir = output_dir
    install_fake_pipeline(force=True)

    app = FastAPI()
    for r in (web_api.router, storyboard_api.router, clip_api.router, account_api.router, ecom_api.router,
              materials_api.router, frames_api.router):
        app.include_router(r)
    return app


async def ok(resp: httpx.Response, *codes: int) -> Any:
    if resp.status_code not in (codes or (200, 201, 202)):
        raise SystemExit(f"{resp.request.method} {resp.request.url.path} -> {resp.status_code}: {resp.text[:300]}")
    return resp.json() if resp.content else None


async def walk(client: httpx.AsyncClient, media: Media) -> dict[str, str]:
    """Create the demo customer's data; return the sign-in header."""
    from services.accounts import store as accounts

    ws = await ok(await client.post(f"{W}/admin/workspaces", json={"name": "星曜文化传媒", "monthly_budget_cny": 3000}))
    await accounts.create_user("demo", DEMO_PASSWORD, workspace_id=ws["id"], display_name="林岚", is_admin=True)
    login = await ok(await client.post(f"{W}/auth/login", json={"username": "demo", "password": DEMO_PASSWORD}))
    h = {"Authorization": f"Bearer {login['token']}"}

    for name, tags, desc in CHARACTERS:
        c = await ok(await client.post(f"{W}/characters", headers=h, json={"display_name": name, "visual_tags": tags, "description": desc}))
        for view in ("front", "three_quarter"):
            await ok(await client.post(f"{W}/characters/{c['key']}/assets", headers=h, json={"view": view, **media.data_url()}))

    for theme, until in PROJECTS:
        p = await ok(await client.post(f"{W}/projects", headers=h, json={"theme": theme, "mode": "vertical"}))
        pid = p["id"]
        if until == "planned":
            continue
        await ok(await client.post(f"{W}/projects/{pid}/plans/1/select", headers=h))
        await ok(await client.post(f"{W}/projects/{pid}/generate", headers=h))
        await ok(await client.post(f"{W}/projects/{pid}/clips/0/review", headers=h, json={"action": "regenerate", "note": "镜头推进更柔和，光线更暖", "hints": ["运镜太快"]}))
        await ok(await client.post(f"{W}/projects/{pid}/clips/0/review", headers=h, json={"action": "continue"}))
        if until == "reviewing":
            continue
        detail = await ok(await client.get(f"{W}/projects/{pid}", headers=h))
        for i in range(1, len(detail["shots"])):
            await ok(await client.post(f"{W}/projects/{pid}/clips/{i}/review", headers=h, json={"action": "continue"}))
        await ok(await client.post(f"{W}/projects/{pid}/score", headers=h, json={"score": 9}))

    kit = await ok(await client.post(f"{E}/brand-kits", headers=h, json={**BRAND, "is_default": True}))
    logo = media.data_url()
    await client.post(f"{E}/brand-kits/{kit['id']}/logo", headers=h, json=logo)
    prod = await ok(await client.post(f"{E}/products", headers=h, json={**PRODUCT, "images": [media.data_url(), media.data_url()]}))
    job = await ok(await client.post(f"{E}/jobs", headers=h, json={"product_id": prod["id"], "title": PRODUCT["title"], "budget_cny": 15, "brand_kit_id": kit["id"]}))
    for _ in range(600):
        st = await ok(await client.get(f"{E}/jobs/{job['job_id']}", headers=h))
        if st["status"] not in ("queued", "running"):
            break
        await asyncio.sleep(0.2)
    return h


async def record(client: httpx.AsyncClient, h: dict[str, str]) -> dict[str, Any]:
    snap: dict[str, Any] = {}

    async def get(path: str) -> Any:
        r = await client.get(path, headers=h)
        if r.status_code == 200:
            snap[f"GET {path}"] = r.json()
            return r.json()
        return None

    for path in (f"{W}/auth/me", f"{W}/usage", f"{W}/options", f"{W}/characters", f"{E}/options",
                 f"{E}/products", f"{E}/brand-kits", f"{W}/admin/users"):
        await get(path)
    for p in (await get(f"{W}/projects") or {}).get("items", []):
        detail = await get(f"{W}/projects/{p['id']}")
        await get(f"{W}/projects/{p['id']}/estimate")
        sb = (detail or {}).get("storyboard_id")
        if sb:
            await get(f"/api/v1/storyboards/{sb}")
            await get(f"/api/v1/storyboards/{sb}/events")
    for j in (await get(f"{E}/jobs") or {}).get("jobs", []):
        await get(f"{E}/jobs/{j['job_id']}")
    for w in (await get(f"{W}/admin/workspaces") or {}).get("workspaces", []):
        await get(f"{W}/admin/workspaces/{w['id']}/charges")
    return snap


async def localize_media(client: httpx.AsyncClient, h: dict[str, str], snap: dict[str, Any], media: Media) -> int:
    """Copy every image/video the snapshot points to into demo-assets/ and point the URLs there."""
    assets = OUT / "demo-assets"
    saved: dict[str, str] = {}

    async def fetch(url: str) -> str:
        path = url.split("?")[0]
        if path in saved:
            return saved[path]
        r = await client.get(path, headers=h)
        if r.status_code != 200:
            return url
        ctype = r.headers.get("content-type", "").split(";")[0]
        kind = "video" if ctype.startswith("video/") else "image" if ctype.startswith("image/") else ""
        body, ext = r.content, {"video/mp4": ".mp4", "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(ctype, "")
        if kind:
            swap = media.replace(kind)
            if swap:
                body, ext = swap
        name = hashlib.sha1(path.encode()).hexdigest()[:16] + ext
        (assets / name).write_bytes(body)
        saved[path] = f"demo-assets/{name}"
        return saved[path]

    async def visit(node: Any) -> Any:
        if isinstance(node, dict):
            for k, v in node.items():
                if isinstance(v, str) and k.endswith(URL_KEYS) and v.startswith(MEDIA_PREFIXES):
                    node[k] = await fetch(v)
                elif isinstance(v, list) and k.endswith(URL_KEYS):
                    node[k] = [await fetch(x) if isinstance(x, str) and x.startswith(MEDIA_PREFIXES) else x for x in v]
                else:
                    await visit(v)
        elif isinstance(node, list):
            for x in node:
                await visit(x)
        return node

    await visit(snap)
    return len(saved)


def tidy_titles(snap: dict[str, Any]) -> None:
    """The fake pipeline names projects after a template angle; show the customer's own topic instead."""
    by_storyboard: dict[str, str] = {}

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("theme") and "title" in node and "conversation_id" in node:
                node["title"] = node["theme"]
                if node.get("storyboard_id"):
                    by_storyboard[node["storyboard_id"]] = node["theme"]
            for v in node.values():
                visit(v)
        elif isinstance(node, list):
            for x in node:
                visit(x)

    visit(snap)
    for key, value in snap.items():
        sb = key.rsplit("/", 1)[-1]
        if key.startswith("GET /api/v1/storyboards/") and sb in by_storyboard and isinstance(value, dict):
            value["title"] = by_storyboard[sb]


async def main(args: argparse.Namespace) -> None:
    media = Media(args.images, args.videos)
    with tempfile.TemporaryDirectory() as tmp:
        app = build_app(Path(tmp))
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://demo") as client:
            h = await walk(client, media)
            snap = await record(client, h)
            tidy_titles(snap)
            if OUT.exists():
                shutil.rmtree(OUT)
            (OUT / "demo-assets").mkdir(parents=True)
            n = await localize_media(client, h, snap, media)
    text = json.dumps(snap, ensure_ascii=False, indent=1)
    text = text.replace(DEMO_PASSWORD, "")
    (OUT / "snapshot.json").write_text(text, encoding="utf-8")
    print(f"recorded {len(snap)} responses and {n} media files into {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--images", type=Path, help="folder of jpg/png stills to use instead of placeholders")
    ap.add_argument("--videos", type=Path, help="folder of mp4 clips to use instead of placeholders")
    asyncio.run(main(ap.parse_args()))
