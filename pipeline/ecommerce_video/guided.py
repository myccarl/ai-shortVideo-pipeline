"""引导模式：开拍前给逐镜报价，镜头有问题时停下来等人决定，不自动重拍、不自动降级。

人的决定先写进 decisions.json，由流程自己在两步之间读取并写入 manifest，
所以 manifest 始终只有一个写入方；重复读取同一份决定，结果不变。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from core.files import replace_file
from pipeline.ecommerce_video import frames as F
from pipeline.ecommerce_video import video_tasks
from pipeline.ecommerce_video.compliance import sanitize
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.models import ProductScript, Shot
from pipeline.ecommerce_video.receipt import digest

DECISIONS = "decisions.json"
NARRATION_MAX = 60
FOOTAGE_MAX_SEC = 60
FOOTAGE_SOURCE_MAX_SEC = 600


class NeedsDecision(Exception):
    """流程停在这里等人：stage 为 quote（等确认报价）或 shots（有镜头等决定）。"""

    def __init__(self, stage: str):
        super().__init__(stage)
        self.stage = stage


# ── 决定的存取 ─────────────────────────────────────────────────────
def load_decisions(work_dir: Path) -> dict:
    try:
        data = json.loads((work_dir / DECISIONS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_decisions(work_dir: Path, *, shots: dict[int, dict] | None = None, approved_total: float | None = None) -> dict:
    data = load_decisions(work_dir)
    merged = data.setdefault("shots", {})
    for index, decision in (shots or {}).items():
        merged[str(index)] = {**({"narration": merged[str(index)]["narration"]}
                                 if merged.get(str(index), {}).get("narration") else {}), **decision}
    if approved_total is not None:
        data["approved"], data["total"] = True, approved_total
    tmp = work_dir / (DECISIONS + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    replace_file(tmp, work_dir / DECISIONS)
    return data


def ready(manifest: dict, decisions: dict) -> bool:
    """等的事情是否都有了答案。"""
    if not (manifest.get("approved") or decisions.get("approved")):
        return False
    decided = decisions.get("shots") or {}
    shots = (manifest.get("script") or {}).get("shots") or []
    return all(not s.get("needs") or str(s["index"]) in decided for s in shots)


# ── 应用决定 ───────────────────────────────────────────────────────
def _drop_selected(shot: Shot) -> None:
    for row in shot.video_tasks:
        if row["state"] == "received":
            row["state"] = "rejected"
    shot.clip_path, shot.clip_receipt = "", {}
    shot.needs = shot.needs_note = ""
    if not shot.fallback.endswith("_fit"):  # 生图失败改用真图的记录要保留
        shot.fallback = ""


_DRAWN = ("scene", "lifestyle")  # 首帧由 AI 画的镜头；其余镜头的首帧本来就是商品图


def _to_local(shot: Shot) -> None:
    _drop_selected(shot)
    if shot.type in _DRAWN:
        if shot.choice not in ("local", "footage"):
            shot.ai_frame = shot.frame_path
        if shot.choice != "local":
            shot.frame_path = ""  # 重新用真实商品图做首帧
    elif shot.choice == "footage":
        shot.frame_path, shot.ai_frame = shot.ai_frame, ""
    shot.choice = "local"


def _to_ai(shot: Shot) -> None:
    if shot.choice == "footage" or shot.choice == "local" and shot.type in _DRAWN:
        shot.frame_path, shot.ai_frame = shot.ai_frame, ""
    shot.choice = "ai"


def _use_take(shot: Shot, take: int, clips: Path) -> None:
    row = shot.video_tasks[take - 1]
    cand = video_tasks.candidate(clips, shot, take)
    if not row.get("clip_sha256") or not cand.is_file() or digest(cand) != row["clip_sha256"]:
        raise ValueError(f"镜头 {shot.index + 1} 的第 {take} 条片子缺失或变更，请核对原镜")
    _drop_selected(shot)
    _to_ai(shot)
    row["state"] = "received"
    out = clips / f"shot{shot.index:02d}.mp4"
    shutil.copyfile(cand, out)
    shot.clip_path = str(out)
    shot.clip_receipt = {**row["inputs"], "clip_sha256": row["clip_sha256"]} if row.get("inputs") else {}


def _use_footage(shot: Shot, name: str, work_dir: Path) -> None:
    source = work_dir / "footage" / Path(name).name
    if not source.is_file():
        raise ValueError(f"镜头 {shot.index + 1} 的实拍文件缺失，请重新上传")
    _drop_selected(shot)
    if shot.choice != "footage" and not (shot.choice == "local" and shot.type in _DRAWN):
        shot.ai_frame = shot.frame_path
    shot.choice = "footage"
    for folder in ("clips", "frames"):
        (work_dir / folder).mkdir(parents=True, exist_ok=True)
    out = work_dir / "clips" / f"shot{shot.index:02d}.mp4"
    shutil.copyfile(source, out)
    frame = work_dir / "frames" / f"shot{shot.index:02d}_footage.jpg"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(out), "-frames:v", "1", "-q:v", "2", str(frame)],
                   check=True, capture_output=True, timeout=60)
    shot.clip_path, shot.frame_path = str(out), str(frame)
    shot.frame_regenerated = False
    shot.clip_receipt = {"method": "footage", "clip_sha256": digest(out)}


def edit_narration(shot: Shot, text: str, *, filmed: bool = False) -> list[str]:
    """改台词，这一句随后重新配音。拍过的镜头只有收片时（filmed）才改：

    买来的片子和实拍原样留着，本机慢推的画面按新配音的长度免费重做。
    """
    if shot.voice_pending or not filmed and (shot.video_tasks or shot.clip_path):
        return []
    clean, hits = sanitize(text.strip()[:NARRATION_MAX])
    if not clean or clean == shot.narration:
        return hits
    if shot.audio_path:
        old = Path(shot.audio_path)
        if old.is_file():
            replace_file(old, old.with_name(f"{old.stem}.{digest(old)[:8]}{old.suffix}"))  # 花过钱的配音不删
        shot.audio_path, shot.audio_duration_ms = "", 0
        shot.word_timestamps, shot.voice_receipt = [], {}
    shot.narration = clean
    if shot.clip_receipt.get("method") == "ken_burns":
        shot.clip_path = ""  # 记录留着，重做时仍在本机做，不会去买
    return hits


def apply_decisions(script: ProductScript, manifest: dict, work_dir: Path) -> bool:
    """把已收到的决定写进分镜。调用方随后保存 manifest，再调用 clear_decisions。"""
    data = load_decisions(work_dir)
    if not data:
        return False
    for shot in script.shots:
        decision = (data.get("shots") or {}).get(str(shot.index))
        if not decision:
            continue
        if decision.get("narration"):
            hits = edit_narration(shot, decision["narration"], filmed=decision.get("action") == "line")
            script.compliance_flags = sorted({*script.compliance_flags, *hits})
        action = decision.get("action")
        if action == "local":
            _to_local(shot)
        elif action == "ai":
            _to_ai(shot)
        elif action == "retake":
            _drop_selected(shot)
            _to_ai(shot)
            shot.takes_allowed = len(shot.video_tasks) + 1
        elif action == "use":
            _use_take(shot, int(decision["take"]), work_dir / "clips")
        elif action == "footage":
            _use_footage(shot, decision["file"], work_dir)
    if data.get("approved"):
        manifest["approved"] = True
        manifest["approved_total"] = float(data.get("total") or 0)
        manifest.pop("requoted", None)
    return True


def clear_decisions(work_dir: Path) -> None:
    (work_dir / DECISIONS).unlink(missing_ok=True)


# ── 报价 ───────────────────────────────────────────────────────────
def speech_seconds(shot: Shot, text: str = "") -> float:
    """有配音用实测时长；改过还没重配的，按这一句原来的语速估。"""
    from pipeline.ecommerce_video.script import CHARS_PER_SEC

    text = text or shot.narration
    if shot.audio_duration_ms > 0:
        same = text == shot.narration
        return shot.audio_duration_ms / 1000 * (1 if same else len(text) / max(1, len(shot.narration)))
    return max(len(text) / CHARS_PER_SEC, 1.2)


def ai_price(shot: Shot, provider: str, text: str = "") -> float:
    """这一镜用 AI 拍一次要花多少（还没买场景图时含生图）。"""
    from pipeline.ecommerce_video.visual import clip_seconds

    price = CostLedger.video_cost(clip_seconds(provider, speech_seconds(shot, text) + 0.2), provider)
    needs_image = shot.type == "scene" or (shot.type == "lifestyle" and provider != "kling4_flash")
    if needs_image and not shot.image_receipt:
        price += CostLedger.image_cost()
    return round(price, 4)


def costs_more_than_agreed(shots: list[Shot], manifest: dict, spent: float, provider: str | None) -> bool:
    """改过台词重新配音后，若总价超过确认时看到的数，就要再确认一次。只在开拍前判断。"""
    from pipeline.ecommerce_video.visual import resolve_provider, wants_ai_motion

    if any(s.video_tasks or s.clip_path for s in shots):
        return False
    name = resolve_provider(provider)
    total = spent + sum(ai_price(s, name) for s in shots if wants_ai_motion(s))
    return total > float(manifest.get("approved_total") or 0) + 0.05


def can_use_ai(shot: Shot) -> bool:
    return shot.type not in ("cta", "part", "fit") and not shot.fallback.endswith("_fit")


def source_of(shot: Shot, producer_wants_ai: bool) -> str:
    if shot.choice == "footage":
        return "footage"
    return "ai" if producer_wants_ai else "local"


# ── 实拍 ───────────────────────────────────────────────────────────
def prepare_footage(src: Path, out: Path) -> float:
    """把上传的实拍统一成 1080x1920、30 帧、无声，最多取前 60 秒。返回时长。"""
    guard = ["-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
    bad = ValueError("读不了这个视频，请上传 MP4 或 MOV")
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", *guard, "-select_streams", "v:0", "-show_entries",
             "stream=nb_frames,width,height:stream_disposition=attached_pic:format=duration", "-of", "json", str(src)],
            capture_output=True, timeout=20, check=True)
        info = json.loads(probe.stdout)
        stream, seconds = info["streams"][0], float(info["format"]["duration"])
    except (subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise bad from exc
    if stream.get("disposition", {}).get("attached_pic") or not 0.5 <= seconds <= FOOTAGE_SOURCE_MAX_SEC:
        raise ValueError("实拍要在 0.5 秒到 10 分钟之间")
    if not 16 <= int(stream["width"]) <= 8192 or not 16 <= int(stream["height"]) <= 8192:
        raise bad
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".part.mp4")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", *guard, "-i", str(src), "-map", "0:v:0", "-an",
             "-t", str(FOOTAGE_MAX_SEC), "-vf",
             f"scale={F.W}:{F.H}:force_original_aspect_ratio=increase,crop={F.W}:{F.H},fps={F.FPS},setsar=1,format=yuv420p",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-map_metadata", "-1", str(tmp)],
            capture_output=True, timeout=300, check=True)
        replace_file(tmp, out)
    except subprocess.SubprocessError as exc:
        raise bad from exc
    finally:
        tmp.unlink(missing_ok=True)
    return min(seconds, float(FOOTAGE_MAX_SEC))


def plan_defaults(script: ProductScript) -> None:
    """细节特写默认在本机做：商品像素不变，也不花钱。报价页可以改成 AI 拍。"""
    for shot in script.shots:
        if shot.type == "detail" and not shot.choice:
            shot.choice = "local"


__all__ = [
    "NeedsDecision", "ai_price", "apply_decisions", "can_use_ai", "clear_decisions",
    "load_decisions", "plan_defaults", "prepare_footage", "ready", "save_decisions", "source_of", "speech_seconds",
]
