"""The 5-second selling-point and price card that closes an e-commerce video.

The card is a web page (``motion/offer-card``) drawn frame by frame by HyperFrames with a local
Chrome, then joined to the finished video with a short dissolve. Nothing here calls a paid model
except ``draft_points`` (one small text call).

Rendering is CPU-heavy (about 30 s on an idle machine, minutes on a busy one), so one card is
drawn at a time and a stuck render is stopped together with the browser it started.
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from integrations.llm_client import call_deepseek
from pipeline.ecommerce_video.compliance import COMPLIANCE_RULES_PROMPT, find_violations, sanitize
from pipeline.ecommerce_video.guidance import Mode, action_text

log = logging.getLogger(__name__)

MOTION_DIR = Path(__file__).resolve().parents[2] / "motion"
CARD_SEC = 5
FADE_SEC = 0.4
RENDER_TIMEOUT_SEC = 300
MIN_NODE = (22, 19)
MAX_POINTS = 3
NAME_MAX, KEY_MAX, TEXT_MAX, LINE_MAX = 16, 8, 12, 20

_RENDER_LOCK = asyncio.Lock()


class OfferCardError(ValueError):
    """The card cannot be made; the message is shown to the user."""


@dataclass
class OfferCard:
    points: list[dict]   # [{"key": "92–96℃", "text": "水温看得见"}]
    price: str           # digits only, "199" or "1299.50"
    name: str = ""       # empty: the name the pipeline understood
    note: str = ""       # small line above the price
    cta: str = ""


# ── content ──────────────────────────────────────────────────────────────────


def _line(value: object) -> str:
    # "|" and line breaks separate the points in the template
    return re.sub(r"\s+", " ", str(value or "").replace("|", "/")).strip()


def validate(raw: dict, *, mode: Mode = "commerce") -> dict:
    """Check what the user typed. Wording is never changed silently: problems are reported."""
    points = []
    for p in raw.get("points") or []:
        key, text = _line(p.get("key")), _line(p.get("text"))
        if not key and not text:
            continue
        if not key:
            raise OfferCardError(f"卖点「{text}」还缺重点词")
        if len(key) > KEY_MAX or len(text) > TEXT_MAX:
            raise OfferCardError(f"卖点「{key}」太长：重点最多 {KEY_MAX} 个字，说明最多 {TEXT_MAX} 个字")
        points.append({"key": key, "text": text})
    if not points:
        raise OfferCardError("价格卡至少要写一条卖点")
    if len(points) > MAX_POINTS:
        raise OfferCardError(f"价格卡最多 {MAX_POINTS} 条卖点")

    price = re.sub(r"^[¥￥]\s*|\s*元$", "", _line(raw.get("price")))
    if not re.fullmatch(r"\d{1,6}(\.\d{1,2})?", price):
        raise OfferCardError("价格卡的价格要填数字，例如 199 或 59.9")

    name, note, cta = _line(raw.get("name")), _line(raw.get("note")), _line(raw.get("cta"))
    if len(name) > NAME_MAX:
        raise OfferCardError(f"价格卡上的商品名最多 {NAME_MAX} 个字")
    if len(note) > LINE_MAX or len(cta) > LINE_MAX:
        raise OfferCardError(f"价格说明和引导语最多 {LINE_MAX} 个字")

    words = [w for t in (name, note, cta, *(f"{p['key']} {p['text']}" for p in points)) for w in find_violations(t)]
    if words:
        raise OfferCardError(f"价格卡里有广告法不允许的说法：{'、'.join(dict.fromkeys(words))}")
    try:
        cta = action_text(mode, cta)
    except ValueError as exc:
        raise OfferCardError(str(exc)) from exc
    return asdict(OfferCard(points=points, price=price, name=name, note=note, cta=cta))


_DRAFT_SYSTEM = "你是带货视频的文案编辑。只输出 JSON。\n" + COMPLIANCE_RULES_PROMPT
_DRAFT_USER = """\
【商品标题】{title}
【商品详情】
{details}

为结尾的卖点价格卡起草文案，输出 JSON：
{{"name": "商品短名，不超过 12 个字", "points": [{{"key": "重点，2~6 个字，优先用具体参数", "text": "它的好处，4~9 个字"}}]}}
写 3 条互不重复的卖点。每一条都必须能在标题或详情里找到依据；依据不够就少写，不要编。不要写价格。"""


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", text))


def _grounded_points(raw: list, source: str) -> list[dict]:
    """Drop drafts that are too long, or that state a number the seller never gave."""
    points = []
    for p in raw:
        if not isinstance(p, dict):
            continue
        key, text = (sanitize(_line(p.get(k)))[0] for k in ("key", "text"))
        if not key or len(key) > KEY_MAX or len(text) > TEXT_MAX or not _numbers(key + " " + text) <= _numbers(source):
            continue
        points.append({"key": key, "text": text})
    return points[:MAX_POINTS]


async def draft_points(title: str, details: str) -> dict:
    """Suggest a short name and up to three selling points from what the seller wrote."""
    from core.parsers import parse_json_object
    from services.generation.fakes import is_fake_pipeline_enabled

    source = f"{title}\n{details}"
    if is_fake_pipeline_enabled():
        parts = [w for w in re.split(r"[\s，,。；;、]+", details or title) if w]
        data = {"name": title, "points": [{"key": w[:KEY_MAX], "text": ""} for w in parts]}
    else:
        raw = await call_deepseek(_DRAFT_SYSTEM, _DRAFT_USER.format(title=title, details=details or "（无）"), temperature=0.4)
        data = parse_json_object(raw) or {}
    points = _grounded_points(data.get("points") or [], source)
    if not points:
        raise OfferCardError("没有起草出有依据的卖点，请把商品详情写具体一点，或自己填写")
    return {"name": sanitize(_line(data.get("name")) or title)[0][:NAME_MAX], "points": points}


# ── can this machine draw it? ────────────────────────────────────────────────


def _chrome() -> str | None:
    if chosen := os.environ.get("HYPERFRAMES_BROWSER_PATH"):  # set in the Docker image
        return chosen if Path(chosen).is_file() else None
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        if found := shutil.which(name):
            return found
    roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    options = [Path(r) / "Google/Chrome/Application/chrome.exe" for r in roots if r]
    options.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    return next((str(p) for p in options if p.is_file()), None)


@functools.lru_cache(maxsize=1)
def _node_version(node: str) -> tuple[int, ...]:
    out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=20, check=False).stdout
    return tuple(int(n) for n in re.findall(r"\d+", out)[:2])


def unavailable_reason() -> str:
    """Empty when cards can be rendered here."""
    node = shutil.which("node")
    if not node or _node_version(node) < MIN_NODE:
        return "价格卡需要服务器装有 Node 22.19 或更新版本"
    if not (MOTION_DIR / "node_modules/hyperframes").is_dir():
        return "价格卡的渲染组件还没安装：在 motion 文件夹运行 npm ci --ignore-scripts"
    if not _chrome():
        return "价格卡需要服务器装有 Chrome"
    return ""


# ── render and join ──────────────────────────────────────────────────────────


def _prepare_image(src: Path, out: Path) -> None:
    from PIL import Image, ImageEnhance, ImageOps, ImageStat

    img = ImageOps.exif_transpose(Image.open(src))
    if img.mode in ("RGBA", "LA", "P"):  # cut-outs get a white ground, not black
        img = img.convert("RGBA")
        ground = Image.new("RGBA", img.size, "white")
        ground.alpha_composite(img)
        img = ground
    img = img.convert("RGB")
    img.thumbnail((2160, 2160))
    if ImageStat.Stat(img.convert("L")).mean[0] < 70:
        img = ImageEnhance.Brightness(img).enhance(1.28)
    img.save(out, quality=93)


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
    else:
        os.killpg(proc.pid, signal.SIGKILL)


async def render_card(card: dict, name: str, image: Path, work: Path) -> Path:
    """Draw the card into ``work/card.mp4`` (one at a time in this process)."""
    if reason := unavailable_reason():
        raise OfferCardError(reason)
    async with _RENDER_LOCK:
        project, out = work / "page", work / "card.mp4"
        await asyncio.to_thread(shutil.rmtree, work, True)
        try:
            await asyncio.to_thread(shutil.copytree, MOTION_DIR / "offer-card", project)
            await asyncio.to_thread(_prepare_image, image, project / "assets/item.jpg")
            values = {
                "name": card.get("name") or name[:NAME_MAX],
                "points": "\n".join(f"{p['key']}|{p['text']}" for p in card["points"]),
                "price": card["price"],
                "note": card.get("note", ""),
                "cta": card.get("cta", ""),
                "image": "assets/item.jpg",
            }
            (work / "values.json").write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
            with open(work / "render.log", "wb") as logfile:
                proc = subprocess.Popen(
                    [shutil.which("node"), str(MOTION_DIR / "render.mjs"), str(project.resolve()),
                     str(out.resolve()), str((work / "values.json").resolve())],
                    cwd=MOTION_DIR, stdin=subprocess.DEVNULL, stdout=logfile, stderr=subprocess.STDOUT,
                    start_new_session=sys.platform != "win32",
                )
                try:
                    code = await asyncio.to_thread(proc.wait, RENDER_TIMEOUT_SEC)
                except subprocess.TimeoutExpired as exc:
                    raise OfferCardError("渲染超时，电脑可能太忙，请稍后重试") from exc
                finally:
                    _kill_tree(proc)
            if code != 0 or not out.is_file():
                tail = (work / "render.log").read_text(encoding="utf-8", errors="replace")[-1500:]
                log.error("[价格卡] 渲染失败 code=%s\n%s", code, tail)
                raise OfferCardError("渲染失败，请重试")
        finally:
            await asyncio.to_thread(shutil.rmtree, project, True)
        return out


def _probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                         capture_output=True, text=True, encoding="utf-8", check=True).stdout
    info = json.loads(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    return {"w": v["width"], "h": v["height"], "fps": v["r_frame_rate"],
            "sec": float(v.get("duration") or info["format"]["duration"]),
            "audio": any(s["codec_type"] == "audio" for s in info["streams"])}


def join(main: Path, card: Path, out: Path) -> float:
    """The card after the video: same size and frame rate, a short dissolve. Returns the new length."""
    a, b = _probe(main), _probe(card)
    at = a["sec"] - FADE_SEC
    if at <= 0:
        raise OfferCardError("成片太短，接不上价格卡")
    # fps goes last: ffmpeg 7.1 (Debian) forgets the frame rate after setpts, and xfade needs it
    norm = (f"scale={a['w']}:{a['h']}:flags=lanczos:force_original_aspect_ratio=increase,crop={a['w']}:{a['h']},"
            f"setsar=1,format=yuv420p,setpts=PTS-STARTPTS,fps={a['fps']}")
    sound = "aresample=44100,aformat=channel_layouts=stereo,apad,atrim=0:{:.3f},asetpts=PTS-STARTPTS"
    # Few threads on purpose: ffmpeg otherwise opens one set per host core, and 1080p on a 16-core host
    # then needs more than the 2 GB the Docker container has (measured: 0.7 GB like this).
    inputs = ["-threads", "1", "-i", str(main), "-threads", "1", "-i", str(card)]
    graph = [f"[0:v]{norm}[a]", f"[1:v]{norm}[b]",
             f"[a][b]xfade=transition=fade:duration={FADE_SEC}:offset={at:.3f}[v]"]
    for i, clip in enumerate((a, b)):
        source = f"[{i}:a]"
        if not clip["audio"]:
            inputs += ["-f", "lavfi", "-t", f"{clip['sec']:.3f}", "-i", "anullsrc=r=44100:cl=stereo"]
            source = f"[{inputs.count('-i') - 1}:a]"
        graph.append(f"{source}{sound.format(clip['sec'])}[s{i}]")
    graph.append(f"[s0][s1]acrossfade=d={FADE_SEC}:c1=tri:c2=tri[s]")
    proc = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex_threads", "1", "-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[s]",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
         "-threads", "2", "-c:a", "aac", "-b:a", "160k",
         "-movflags", "+faststart", str(out)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if proc.returncode != 0:
        log.error("[价格卡] 拼接失败：%s", proc.stderr[-800:])
        raise OfferCardError("价格卡接到成片时出错，请重试")
    return round(a["sec"] + b["sec"] - FADE_SEC, 2)
