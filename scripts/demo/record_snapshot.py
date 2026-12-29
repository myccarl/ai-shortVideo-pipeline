"""Record the data behind the online demo (the workbench in read-only demo mode).

Runs the real FastAPI routes in-process on an in-memory SQLite database with the zero-cost
fake pipeline (no API keys, no network, nothing paid), walks through a few typical jobs as a
signed-in customer, then saves every response the pages read:

    sl-vue/public/demo-data/snapshot.json        {"GET /api/v1/web/projects": {...}, ...}
    sl-vue/public/demo-data/demo-assets/*        images and videos those responses point to

The fake pipeline draws placeholder frames, so the shots of the scripted projects below show the
stills and clips in scripts/demo/media/ instead (samples this pipeline made earlier). Everything
else, such as the product video and its price card, is what the pipeline really rendered.
The price card needs Node, Chrome and `cd motion && npm ci --ignore-scripts`.

    .venv/bin/python scripts/demo/record_snapshot.py
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import subprocess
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
MEDIA = Path(__file__).resolve().parent / "media"
URL_KEYS = ("url", "urls")
MEDIA_PREFIXES = ("/api/v1/web/assets/", "/api/v1/web/character-assets/", "/api/v1/web/ecom/")
DEMO_PASSWORD = "demo-only-" + base64.urlsafe_b64encode(os.urandom(9)).decode()

CAFE = "35 岁辞职去大理开咖啡馆，一年后她怎么样了"
COFFEE = "一杯手冲咖啡是怎么做出来的"
PROJECTS = [
    # (theme, how far to take it, lead character)
    (COFFEE, "reviewing", None),
    ("城市夜跑：给自己的 30 分钟", "planned", None),
    (CAFE, "done", "林知秋"),
]
# theme -> shots: (place, what we see, narration, media file)
SCRIPTS = {
    CAFE: [
        ("深夜公寓", "台灯下，她低头看着手机，迟迟没有拨出去", "辞职那天深夜，她给妈妈打了一个电话。", "night-phone"),
        ("湖边露台", "云层很低，她系着围裙站在露台上", "电话那头很久才说：想好了，就去吧。", "terrace"),
        ("湖边露台", "夕阳落在脸上，镜头慢慢推近", "35 岁，她一个人去了大理。", "close-up"),
        ("咖啡馆", "细水流绕圈注入滤杯，咖啡粉慢慢鼓起", "开店第一天，磨豆、烧水、手冲，全靠自己。", "pour"),
        ("咖啡馆", "傍晚的窗边，她望着空荡荡的店", "第一个月，一天只卖出三杯。", "window"),
        ("咖啡馆", "晨光里，一杯刚做好的咖啡放在木桌上", "一年后，这杯咖啡有了每天都来的人。", "cup"),
    ],
    COFFEE: [
        ("深色台面", "手冲壶和温度计在一束光里", "一杯好咖啡，先从水温开始。", "kettle"),
        ("吧台", "滤杯放在电子秤上，数字慢慢跳动", "粉和水的比例，差一克味道就不同。", "scale"),
        ("吧台", "水流绕圈注入，粉层鼓起气泡", "第一次注水只要三十秒，让它先醒一醒。", "pour"),
        ("窗边", "晨光里，一杯刚做好的咖啡", "最后这一口，就是你的早晨。", "cup"),
    ],
}
# theme -> places and props on the canvas: (kind, title, appearance, media file, shots)
MATERIALS = {
    CAFE: [
        ("place", "湖边露台", "傍晚的湖面，远山，旧木桌", "lake", [1, 2]),
        ("place", "窗边咖啡馆", "木窗、绿植、暖色晨光", "cup", [3, 4, 5]),
        ("prop", "手冲壶", "哑光黑，细长壶嘴", "kettle", [3]),
    ],
}
CHARACTERS = [
    ("林知秋", "35岁女性，黑色短发微乱，米白衬衫，深蓝围裙，安静坚定", "大理咖啡馆店主", "linzhiqiu"),
    ("林晚", "33岁女性，黑色长发低马尾，白衬衫，牛仔围裙，温和从容", "湖边小店主理人", "linwan"),
]
PRODUCT = {
    "title": "云岭手冲壶 600ml",
    "details": "304 不锈钢壶身；细长壶嘴，水流稳定；600ml 容量，一次冲两杯",
    "price": "¥199",
    "price_note": "到手价",
    "cta": "点击下方链接",
    "category": "hard_goods",
}
# the product video's lines: (what is said, short text on screen)
PRODUCT_LINES = [
    ("手冲总是忽浓忽淡？先看看你的水流。", "水流稳了吗"),
    ("细长壶嘴，水流又细又稳，新手也好控制。", "细长壶嘴"),
    ("304 不锈钢壶身，结实耐用。", "304 不锈钢"),
    ("早上在家冲一杯，周末带去露营也合适。", "在家露营都能用"),
    ("600 毫升容量，一次刚好冲两杯。", "一次冲两杯"),
    ("喜欢的话，点击下方链接带走。", ""),
]
OFFER = {
    "points": [{"key": "304 不锈钢", "text": "壶身结实耐用"}, {"key": "细长壶嘴", "text": "水流稳，好控制"}, {"key": "600ml", "text": "一次冲两杯"}],
    "price": "199", "note": "到手价", "cta": "点击下方链接",
}
BRAND = {"name": "云岭 YUNLING", "slogan": "慢一点，刚刚好", "color": "#17213a", "end_card": True}


def upload(name: str) -> dict[str, str]:
    path = next(p for p in (MEDIA / f"{name}.jpg", MEDIA / f"{name}.png") if p.is_file())
    return {"filename": path.name, "data_base64": base64.b64encode(path.read_bytes()).decode()}


def use_scripts() -> None:
    """Let the fake writer hand out the scripted storyboards for the topics that have one."""
    import layers.L2_creative.chains as chains

    fallback = chains.lobster_evaluate

    async def evaluate(review: str) -> dict[str, Any]:
        result = await fallback(review)
        for theme, shots in SCRIPTS.items():
            if theme in review:
                clips = [{"clip_no": i, "duration_sec": 5, "scene_id": f"scene_{i}", "location": place, "scene_summary": scene,
                          "narration_segment": line, "reason": ""} for i, (place, scene, line, _) in enumerate(shots, 1)]
                result["plans"][0].update(clips=clips, total_duration_sec=5 * len(clips), angle=f"{theme} · 一个人的故事" if theme == CAFE else f"{theme} · 四步讲清楚")
        return result

    chains.lobster_evaluate = evaluate

    import pipeline.ecommerce_video.fakes as product_fakes

    generic = product_fakes._fake_script_json

    def script(prompt: str) -> str:
        data = json.loads(generic(prompt))
        data["hook_title"] = "手冲好喝的秘密"
        for shot, (said, shown) in zip(data["shots"], PRODUCT_LINES, strict=True):
            shot.update(narration=said, onscreen_text=shown)
        return json.dumps(data, ensure_ascii=False)

    product_fakes._fake_script_json = script


def build_app(output_dir: Path):
    import db.connection as db_connection
    import services.generation.web_notifier as web_notifier_mod
    from api import account_api, clip_api, ecom_api, effects_api, frames_api, materials_api, storyboard_api, web_api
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
    use_scripts()

    app = FastAPI()
    for r in (web_api.router, storyboard_api.router, clip_api.router, account_api.router, ecom_api.router,
              materials_api.router, frames_api.router, effects_api.router):
        app.include_router(r)
    return app


async def ok(resp: httpx.Response, *codes: int) -> Any:
    if resp.status_code not in (codes or (200, 201, 202)):
        raise SystemExit(f"{resp.request.method} {resp.request.url.path} -> {resp.status_code}: {resp.text[:300]}")
    return resp.json() if resp.content else None


async def walk(client: httpx.AsyncClient) -> dict[str, str]:
    """Create the demo customer's data; return the sign-in header."""
    from services.accounts import store as accounts

    ws = await ok(await client.post(f"{W}/admin/workspaces", json={"name": "星曜文化传媒", "monthly_budget_cny": 3000}))
    await accounts.create_user("demo", DEMO_PASSWORD, workspace_id=ws["id"], display_name="林岚", is_admin=True)
    login = await ok(await client.post(f"{W}/auth/login", json={"username": "demo", "password": DEMO_PASSWORD}))
    h = {"Authorization": f"Bearer {login['token']}"}

    leads: dict[str, str] = {}
    for name, tags, desc, picture in CHARACTERS:
        c = await ok(await client.post(f"{W}/characters", headers=h, json={"display_name": name, "visual_tags": tags, "description": desc}))
        leads[name] = c["key"]
        await ok(await client.post(f"{W}/characters/{c['key']}/assets", headers=h, json={"view": "front", **upload(picture)}))

    for theme, until, lead in PROJECTS:
        p = await ok(await client.post(f"{W}/projects", headers=h, json={"theme": theme, "mode": "vertical", "character": leads.get(lead or "")}))
        pid = p["id"]
        if until == "planned":
            continue
        await ok(await client.post(f"{W}/projects/{pid}/plans/1/select", headers=h))
        for kind, title, look, picture, shots in MATERIALS.get(theme, []):
            m = await ok(await client.post(f"{W}/materials", headers=h, json={"kind": kind, "title": title, "appearance": look, "images": [upload(picture)]}))
            await ok(await client.put(f"{W}/projects/{pid}/materials/{m['id']}", headers=h, json={"shots": shots}))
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
    await ok(await client.post(f"{E}/brand-kits/{kit['id']}/logo", headers=h, json=upload("logo")))
    prod = await ok(await client.post(f"{E}/products", headers=h, json={**PRODUCT, "images": [upload("kettle"), upload("pour")]}))
    job = await ok(await client.post(f"{E}/jobs", headers=h, json={"product_id": prod["id"], "title": PRODUCT["title"], "budget_cny": 5, "brand_kit_id": kit["id"], "offer_card": OFFER}))
    for _ in range(600):
        st = await ok(await client.get(f"{E}/jobs/{job['job_id']}", headers=h))
        if st["status"] not in ("queued", "running"):
            break
        await asyncio.sleep(0.2)
    if st["status"] != "done" or (st["offer_card"] or {}).get("status") != "done" or not st["branded"]:
        raise SystemExit(f"product video not finished: {st['status']} {st['error']} {st['offer_card']} {st['branded']}")
    return h


async def record(client: httpx.AsyncClient, h: dict[str, str]) -> dict[str, Any]:
    snap: dict[str, Any] = {}

    async def get(path: str) -> Any:
        r = await client.get(path, headers=h)
        if r.status_code == 200:
            snap[f"GET {path}"] = r.json()
            return r.json()
        return None

    for path in (f"{W}/auth/me", f"{W}/usage", f"{W}/options", f"{W}/characters", f"{W}/materials", f"{E}/options",
                 f"{E}/products", f"{E}/brand-kits", f"{W}/effects/templates", f"{W}/effects/jobs",
                 f"{W}/effects/stories", f"{W}/admin/users"):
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


def scripted_media(snap: dict[str, Any]) -> dict[str, Path]:
    """Which file in scripts/demo/media stands in for each placeholder of a scripted project."""
    use: dict[str, Path] = {}

    def put(url: str | None, name: str) -> None:
        if url:
            use[url.split("?")[0]] = MEDIA / name

    for key, detail in snap.items():
        shots = SCRIPTS.get(detail.get("theme", "")) if isinstance(detail, dict) and "shots" in detail else None
        if not shots:
            continue
        for shot, (*_, name) in zip(detail["shots"], shots):
            put(shot.get("preview_url"), f"{name}.mp4")
            put(shot.get("first_frame_url"), f"{name}.jpg")
            for v in shot.get("versions") or []:
                put(v.get("url"), f"{name}.mp4")
            for f in shot.get("frame_options") or []:
                put(f.get("url"), f"{name}.jpg")
        if detail.get("final_video"):
            for field, name in (("url", "final-dali.mp4"), ("download_url", "final-dali.mp4"), ("cover_url", "close-up.jpg")):
                put(detail["final_video"].get(field), name)
            put(detail.get("cover_url"), "close-up.jpg")
    return use


def shrink(body: bytes, ext: str) -> tuple[bytes, str]:
    """Rendered videos and frames are far larger than a web demo needs."""
    args = {".mp4": ["-vf", "scale=540:-2", "-c:v", "libx264", "-preset", "slow", "-crf", "28", "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart"],
            ".png": ["-vf", "scale='min(540,iw)':-2", "-q:v", "4"]}.get(ext)
    if not args or (ext == ".png" and len(body) < 60_000):
        return body, ext
    out_ext = ".jpg" if ext == ".png" else ext
    with tempfile.TemporaryDirectory() as tmp:
        src, out = Path(tmp) / f"in{ext}", Path(tmp) / f"out{out_ext}"
        src.write_bytes(body)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), *args, str(out)], check=True)
        return out.read_bytes(), out_ext


async def localize_media(client: httpx.AsyncClient, h: dict[str, str], snap: dict[str, Any]) -> int:
    """Copy every image/video the snapshot points to into demo-assets/ and point the URLs there."""
    assets = OUT / "demo-assets"
    saved: dict[str, str] = {}
    scripted = scripted_media(snap)

    async def fetch(url: str) -> str:
        path = url.split("?")[0]
        if path in saved:
            return saved[path]
        if path in scripted:
            body, ext = scripted[path].read_bytes(), scripted[path].suffix
        else:
            r = await client.get(path, headers=h)
            if r.status_code != 200:
                return url
            ctype = r.headers.get("content-type", "").split(";")[0]
            ext = {"video/mp4": ".mp4", "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(ctype, "")
            body, ext = await asyncio.to_thread(shrink, r.content, ext)
        name = hashlib.sha1(body).hexdigest()[:16] + ext  # named by content: the same picture is stored once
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
    # The canvas builds these addresses itself, so they are looked up by path (sl-vue/src/demo/mode.ts).
    built = []
    for key, detail in snap.items():
        if isinstance(detail, dict) and "subjects" in detail:
            if (detail.get("character") or {}).get("has_image"):
                built.append(f"{W}/projects/{detail['id']}/character/image")
            for s in detail["subjects"]:
                built.append(f"{W}/materials/{s['id']}/images/0" if s["id"].startswith("m_") else f"{E}/products/{s['id']}/images/0")
        elif key == f"GET {W}/materials":
            built += [f"{W}/materials/{m['id']}/images/0" for m in detail["materials"]]
        elif key == f"GET {E}/products":
            built += [f"{E}/products/{p['id']}/images/0" for p in detail["products"]]
    snap["media"] = {path: await fetch(path) for path in built}
    if missing := [p for p, to in snap["media"].items() if p == to]:
        raise SystemExit(f"no picture for {missing}")
    return len({*saved.values()})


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


async def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = build_app(Path(tmp))
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://demo") as client:
            h = await walk(client)
            snap = await record(client, h)
            tidy_titles(snap)
            if OUT.exists():
                shutil.rmtree(OUT)
            (OUT / "demo-assets").mkdir(parents=True)
            n = await localize_media(client, h, snap)
    text = json.dumps(snap, ensure_ascii=False, indent=1)
    text = text.replace(DEMO_PASSWORD, "")
    (OUT / "snapshot.json").write_text(text, encoding="utf-8")
    print(f"recorded {len(snap)} responses and {n} media files into {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    asyncio.run(main())
