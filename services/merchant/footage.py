"""Private, local-only shot sources. An approved manual grant binds at most one clip.

Never accept a filesystem path or an image-library field for a video. Files and
their receipts are staged together and made visible by one directory rename.
Every use (including recovery) requires a fresh order + live production grant.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from PIL import Image
from sqlalchemy import select

from config.settings import get_settings
from db.models import BriefVersion, CommercialSource, DeliveryVersion
from services.merchant import catalog, intake

MAX_BYTES = 100 * 1024 * 1024
MAX_SECONDS = 600
_INVALID = "请上传可完整解码的 MP4 或 MOV 实拍片，H.264 画面，可选 AAC 音轨，时长不超过 10 分钟"


def _probe(path: Path, *, allow_444: bool = False) -> dict:
    """Use video time, not container/audio length. Reject stills and incomplete streams."""
    common = ["-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0",
              "-use_absolute_path", "0"]
    fields = ("format=duration:format_tags=major_brand:stream=codec_name,codec_type,width,height,pix_fmt,nb_frames,"
              "sample_aspect_ratio,duration_ts,time_base:stream_tags=rotate:stream_side_data=rotation:"
              "stream_disposition=attached_pic")
    result = subprocess.run(["ffprobe", *common, "-show_entries", fields, "-of", "json", str(path)],
                            capture_output=True, timeout=15, check=True)
    info = json.loads(result.stdout)
    brand = info["format"]["tags"]["major_brand"].strip()
    videos = [s for s in info["streams"] if s["codec_type"] == "video"]
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    if (not 0 < Fraction(info["format"]["duration"]) <= MAX_SECONDS
            or brand not in {"isom", "iso2", "iso4", "iso5", "iso6", "mp41", "mp42", "avc1", "M4V", "qt"}
            or len(videos) != 1 or len(audio) > 1
            or any(s["codec_type"] not in ("video", "audio", "data") for s in info["streams"])
            or any(a["codec_name"] != "aac" or not 0 < int(a["duration_ts"]) * Fraction(a["time_base"]) <= MAX_SECONDS
                   for a in audio)):
        raise ValueError
    video = videos[0]
    seconds = int(video["duration_ts"]) * Fraction(video["time_base"])
    w, h = video["width"], video["height"]
    rotate = next((r["rotation"] for r in video.get("side_data_list", []) if "rotation" in r),
                  video.get("tags", {}).get("rotate", 0))
    rotation = int(rotate) % 360
    # Older locally rendered price-card joins can be High 4:4:4. Retain
    # their bytes for the canvas without loosening manual upload validation.
    formats = {"yuv420p", "yuvj420p"}
    if allow_444:
        formats.update({"yuv444p", "yuvj444p"})
    if (video["codec_name"] != "h264" or video["pix_fmt"] not in formats
            or video["disposition"].get("attached_pic") or rotation % 90
            or video.get("sample_aspect_ratio", "1:1") not in ("1:1", "N/A")
            or not 0 < min(w, h) <= 2160 or max(w, h) > 4096
            or not 0 < seconds <= MAX_SECONDS or int(seconds * 1000) == 0):
        raise ValueError
    # -xerror verifies both streams all the way through. Count frames as well:
    # some truncated MOV files present clean EOF before the last indexed sample.
    decoded = subprocess.run([
        "ffmpeg", *common, "-nostdin", "-xerror", "-err_detect", "explode", "-threads", "2",
        "-i", str(path), "-map", "0:v:0", "-map", "0:a:0?", "-progress", "pipe:1", "-f", "null", "-",
    ], capture_output=True, check=True, timeout=120)
    progress = dict(s.split("=", 1) for s in decoded.stdout.decode().splitlines() if "=" in s)
    frames = int(progress["frame"])
    if frames < 2 or ("nb_frames" in video and frames != int(video["nb_frames"])):
        raise ValueError
    if rotation in (90, 270):
        w, h = h, w
    return dict(width=w, height=h, duration_ms=int(seconds * 1000), has_audio=bool(audio),
                **({"pixel_format": video["pix_fmt"]} if allow_444 else {}),
                rotation=rotation, mime="video/quicktime" if brand == "qt" else "video/mp4")


def _identity(info, limit):
    # Private uploads and receipts are regular files with no other names.
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
        raise ValueError
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@contextmanager
def _private_file(path: Path, limit: int):
    before = _identity(path.lstat(), limit)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as f:
        if _identity(os.fstat(f.fileno()), limit) != before:
            raise ValueError
        yield f
        if _identity(path.lstat(), limit) != before:
            raise ValueError


def inspect_clip(path: Path, media_id: str) -> dict:
    try:
        # Keep the decoded object bound to the upload digest even if someone
        # replaces a staged file while FFmpeg is running.
        with _private_file(path, MAX_BYTES) as stream:
            result = _probe(path)
            if hashlib.file_digest(stream, "sha256").hexdigest() != media_id:
                raise ValueError
        return result
    except FileNotFoundError:
        raise HTTPException(503, "本机缺少 FFmpeg 或 FFprobe，暂不能核验实拍片") from None
    except (ValueError, KeyError, TypeError, ArithmeticError, subprocess.SubprocessError):
        raise HTTPException(422, _INVALID) from None


def _root(ws: str, create=False) -> Path:
    base = Path(get_settings().data_dir) / "merchant-footage"
    folder = base / catalog.digest(ws)
    if base.is_symlink() or folder.is_symlink():
        raise HTTPException(409, "实拍目录不可用")
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def staging(workspace_id: str):
    # Keep temporary bytes on the same private filesystem as the final binding.
    return tempfile.TemporaryDirectory(prefix=".upload-", dir=_root(workspace_id, create=True))


def _binding(ws: str, oid: str, gid: str) -> Path:
    return _root(ws) / catalog.digest([oid, gid])


def has_binding(ws, oid, gid):
    binding = _binding(ws, oid, gid)
    return binding.exists() or binding.is_symlink()


async def recorded_bindings(db, order):
    """A removed receipt directory must not reset a previously bound grant.

    Before the order carried its own binding index, immutable brief snapshots
    were the only database record of a verified clip. Never infer a binding
    from an arbitrary user-entered shot or the duration of a delivered MP4.
    """
    known = dict(order.fields.get(intake.CLIP_BINDINGS, {}))
    query = select(BriefVersion.snapshot["media"]).filter_by(
        workspace_id=order.workspace_id, order_id=order.id)
    for media in (await db.execute(query)).scalars():
        for item in media or ():
            if item.get("kind") == "clip":
                gid, sha = item["grant_id"], item["media_id"]
                if known.setdefault(gid, sha) != sha:
                    # Conflicting legacy receipts cannot be resolved by recency.
                    known[gid] = ""
    return known


def film_grants(brief: dict, *, grant_id="", job_id="") -> set[str]:
    """Resolve only permissions for the actual film. Never bind a voice or an extra shot."""
    if grant_id:
        return {grant_id}
    draft = brief["draft"]
    if draft["path"] == "existing":
        return {draft["existing_grant_id"]}
    return {g["id"] for g in brief["scope"] if job_id and g["kind"] == "manual"
            and g["source_id"] == job_id and "production" in g["effective"]}


async def remember_clips(ctx, oid, live):
    """Index verified legacy receipts while the writer still sees the originals.

    New uploads already write this index. An old clip can have arrived *after*
    the last brief. Never infer its existence from a film or a matching length.
    """
    clips = {m["grant_id"]: m["media_id"] for m in live["media"] if m["kind"] == "clip"}
    if clips:
        record = await ctx.order(oid)
        known = record.fields.get(intake.CLIP_BINDINGS, {})
        if any(known.get(g, sha) != sha for g, sha in clips.items()):
            raise HTTPException(409, "实拍绑定与原件不符，请核对原始登记")
        if clips.keys() - known.keys():
            record.fields = {**record.fields, intake.CLIP_BINDINGS: {**known, **clips}}


async def check_new_binding(db, order, gid, digest):
    """Check the same immutable grant selection used by the forward import."""
    query = select(CommercialSource.snapshot["import"], CommercialSource.snapshot["film_grants"],
                   BriefVersion.snapshot["draft"], BriefVersion.snapshot["scope"]).select_from(
        CommercialSource).join(DeliveryVersion, DeliveryVersion.source_id == CommercialSource.id).join(
        BriefVersion, (BriefVersion.workspace_id == CommercialSource.workspace_id)
        & (BriefVersion.order_id == CommercialSource.order_id)
        & (BriefVersion.version == CommercialSource.brief_version)).where(
            CommercialSource.workspace_id == order["workspace_id"], CommercialSource.order_id == order["id"],
            DeliveryVersion.media_sha256 != digest)
    for target, frozen, draft, scope in (await db.execute(query)):
        grants = frozen or film_grants({"draft": draft, "scope": scope}, grant_id=target.get("grant_id"),
                                        job_id=target.get("job_id"))
        if gid in grants:
            raise HTTPException(409, "该凭证已用于其他成片，请另行登记实拍许可")


def _request_name(actor: str, request_id: str) -> str:
    return catalog.digest([actor, request_id]) + ".json"


def _receipt(ws, oid, grant, *, with_bytes=False):
    folder = _binding(ws, oid, grant["id"])
    if folder.is_symlink() or not folder.is_dir():
        return None
    try:
        (manifest,) = folder.glob("*.json")
        with _private_file(manifest, 8192) as file:
            row = json.loads(file.read(8192))
        checksum = row.pop("checksum")
        if (checksum != catalog.digest(row)
                or manifest.name != _request_name(row["actor_id"], row["request_id"])
                or row["workspace_id"] != ws or row["order_id"] != oid
                or row["grant_id"] != grant["id"] or row["source_id"] != grant["source_id"]):
            return None
        if not re.fullmatch("[a-f0-9]{64}", row["media_id"]):
            return None
        path = folder / row["media_id"]
        with _private_file(path, MAX_BYTES) as f:
            data = f.read(MAX_BYTES + 1) if with_bytes else None
            digest = hashlib.sha256(data) if with_bytes else hashlib.file_digest(f, "sha256")
        if digest.hexdigest() == row["media_id"]:
            return row, data
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def _clip(row, actor_id=None):
    item = {k: row[k] for k in ("grant_id", "media_id", "width", "height", "duration_ms", "has_audio", "rotation")}
    if actor_id and row["actor_id"] == actor_id:
        item["request_id"] = row["request_id"]
    return dict(item, name=row["source_id"], kind="clip")


def _assets(ws, order, actor_id=None, target=None):
    if order["workspace_id"] != ws:
        return
    for g in order["grants"]:
        if not g["selected"] or "production" not in g["effective"] or (target and g["id"] != target):
            continue
        if g["kind"] == "manual":
            found = _receipt(ws, order["id"], g, with_bytes=bool(target))
            if found:
                row, data = found
                if order.get("clip_bindings", {}).get(g["id"], row["media_id"]) == row["media_id"]:
                    yield _clip(row, actor_id), data, row["mime"]
            continue
        seen = set()
        for idx, data in enumerate(catalog.pictures(ws, g), 1):
            media_id = hashlib.sha256(data).hexdigest()
            if media_id in seen:
                continue
            seen.add(media_id)
            try:
                with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as image:
                    w, h = image.size
                    if image.getexif().get(274) in (5, 6, 7, 8):
                        w, h = h, w
                    mime = Image.MIME[image.format]
                    image.load()
            except (OSError, ValueError, Image.DecompressionBombError, SyntaxError):
                continue
            yield dict(grant_id=g["id"], media_id=media_id, name=f"{g['name']} · 图 {idx}",
                       kind="image", width=w, height=h, duration_ms=0, has_audio=False), data, mime


def _expired(grant, now):
    return now.astimezone(ZoneInfo(grant["timezone"])).date().isoformat() > grant["expires_on"]


def items(workspace_id: str, order: dict, actor_id=None) -> list[dict]:
    """No actor-specific fields in the default projection used by brief digests."""
    rows = [item for item, _, _ in _assets(workspace_id, order, actor_id)]
    # Grant dates follow the store timezone. Hashing clips can span midnight.
    now = datetime.now(timezone.utc)
    grants = {g["id"]: g for g in order["grants"]}
    return [item for item in rows if not _expired(grants[item["grant_id"]], now)]


def preview(ws, order, grant_id, media_id):
    for item, data, mime in _assets(ws, order, target=grant_id):
        if item["media_id"] == media_id and not _expired(
                next(g for g in order["grants"] if g["id"] == grant_id), datetime.now(timezone.utc)):
            return data, mime
    raise HTTPException(404, "素材不可用")


def publish(ws, order, grant, cmd, stage, media_id, metadata):
    """Called under the existing workspace write lock after rechecking the grant."""
    oid = order["id"]
    root = _root(ws, create=True)
    binding = _binding(ws, oid, grant["id"])
    name = _request_name(cmd.actor_id, cmd.request_id)
    if has_binding(ws, oid, grant["id"]):
        found = _receipt(ws, oid, grant)
        if found and all(found[0][k] == v for k, v in {**cmd.model_dump(), "media_id": media_id}.items()):
            if _expired(grant, datetime.now(timezone.utc)):
                raise HTTPException(422, "实拍许可已过期")
            return _clip(found[0], cmd.actor_id)
        raise HTTPException(409, "该授权已经绑定实拍，换片请重新登记许可")
    if metadata is None or cmd.expected_revision != order["revision"]:
        raise HTTPException(409, "工单版本已更新，请刷新后核对")
    for folder in root.iterdir():
        if not folder.name.startswith(".") and not folder.is_symlink() and (folder / name).is_file():
            raise HTTPException(409, "该请求号已用于其他实拍导入")
    now = datetime.now(timezone.utc)
    if _expired(grant, now):
        raise HTTPException(422, "实拍许可已过期")
    (stage / "original").rename(stage / media_id)
    row = {**cmd.model_dump(), **metadata, "order_id": oid, "source_id": grant["source_id"],
           "media_id": media_id, "created_at": now.isoformat()}
    (stage / name).write_text(json.dumps({**row, "checksum": catalog.digest(row)}), encoding="utf-8")
    stage.rename(binding)
    return _clip(row, cmd.actor_id)
