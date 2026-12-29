"""Final packages are derived only from the frozen cut. No exported copy survives the request."""

import asyncio
import base64
import hashlib
import io
import json
import secrets
import shutil
import subprocess
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from PIL import Image, ImageOps
from pydantic import Field

from services.merchant import canvas, canvas_checks, canvas_files, catalog, intake
from services.merchant.contracts import Command, Form, Target, Text, Title


class Copy(Form):
    title: str = Field(min_length=1, max_length=120)
    caption: str = Field(max_length=2000)
    topics: list[Title] = Field(max_length=30)
    disclosure: Target
    checklist: str = Field(min_length=1, max_length=1000)
    frame_ms: int = Field(ge=0)
    fit: Literal["crop", "pad"] = "pad"
    changes: Text = ""


class Preview(Form):
    version: int
    content: Copy


class Final(Preview):
    digest: str
    replace_id: str = ""


class Approval(Form):
    request_id: str = Field(pattern="^[A-Za-z0-9_.-]{8,64}$")
    digest: str
    code: str = Field(max_length=64)


class Action(Command):
    digest: str
    action: Literal["offline", "allow", "stop", "withdraw", "delivered"]
    evidence: Target


class Download(Form):
    code: str = Field(max_length=64)
    digest: str
    file: Literal["film.mp4", "portrait.jpg", "landscape.jpg", "post.txt", "manifest.json", "package.zip"]


def secret(code):
    if not 24 <= len(code) <= 64:
        raise intake._not_found()
    return hashlib.sha256(code.encode()).hexdigest()


def conflict():
    return HTTPException(409, "请刷新并核对终审版本、许可和交付包")


@contextmanager
def _movie(src):
    data = src.snapshot
    key = data["source"]["final"]
    item = data["assets"][key]
    with canvas_files.read_asset(
        src.workspace_id, src.order_id, src.fingerprint, key, item, 0, item["size"]
    ) as f:
        yield f


def _covers(src, copy):
    with tempfile.TemporaryDirectory() as folder:
        video = Path(folder) / "film.mp4"
        with _movie(src) as f, video.open("wb") as target:
            shutil.copyfileobj(f, target)
        try:
            cmd = [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-ss",
                f"{copy.frame_ms / 1000:.3f}",
                "-i",
                str(video),
                "-an",
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ]
            frame = Image.open(
                io.BytesIO(subprocess.run(cmd, capture_output=True, check=True, timeout=60).stdout)
            ).convert("RGB")
        except (OSError, subprocess.SubprocessError):
            raise HTTPException(422, "无法提取封面，请另选时间") from None
    result = {}
    fit = ImageOps.fit if copy.fit == "crop" else ImageOps.pad
    for name, size in (("portrait.jpg", (900, 1200)), ("landscape.jpg", (1200, 900))):
        out = io.BytesIO()
        fit(frame, size, method=Image.Resampling.LANCZOS).save(out, "JPEG", quality=92)
        result[name] = out.getvalue()
    return result


def _post(copy):
    return "\n\n".join(
        [
            copy.title,
            copy.caption,
            " ".join("#" + v.lstrip("#") for v in copy.topics),
            copy.disclosure,
            copy.checklist,
        ]
    ).encode()


def _files(src, copy):
    return {**_covers(src, copy), "post.txt": _post(copy)}


def _manifest(row, order, copy, files):
    src, version, _ = row
    fields = order["fields"]
    assets = {
        "film.mp4": version.media_sha256,
        **{k: hashlib.sha256(v).hexdigest() for k, v in files.items()},
    }
    if assets["film.mp4"] != src.snapshot["assets"][src.snapshot["source"]["final"]]["sha256"]:
        raise conflict()
    return dict(
        version=version.version,
        product=fields["product"],
        price=fields["price_cny"],
        channel=fields["channel"],
        start=fields["promo_start"],
        end=fields["promo_end"],
        timezone=fields["timezone"],
        content=copy.model_dump(),
        files=assets,
    )


def unfinished(rounds):
    return sum(
        (r.feedback.get("handling", {}).get(str(i), {}).get("status") not in ("done", "skipped"))
        for r in rounds
        if r.feedback
        for i in range(len(r.feedback["comments"]))
    )


async def prepare(ctx, order, row, draft):
    from services.merchant import reviews

    person = order["fields"]["approver_code"]
    if not person or person not in reviews._permissions(order, row)[0]:
        raise intake._not_found()
    version, status, live = await canvas._brief(ctx, order["id"])
    # Reconfirming only the review permissions must not require rendering an identical MP4.
    if (
        status != "confirmed"
        or any(row[2][k] != live[k] for k in ("facts_hash", "visual_hash", "draft"))
        or draft.version != row[1].version
        or draft.content.frame_ms >= row[0].snapshot["source"]["duration_ms"]
    ):
        raise conflict()
    rounds = (await ctx.db.execute(reviews._rounds(ctx.ws, order["id"]))).scalars().all()
    if unfinished(rounds):
        raise HTTPException(409, "请先处理本单全部批注")
    # Reuse the price, promotion and CTA checks on public copy and edited captions.
    text = [draft.content.title, draft.content.caption, *draft.content.topics]
    text.extend(s["onscreen_text"] for s in row[0].snapshot["source"]["shots"] if s.get("onscreen_text"))
    canvas_checks._offer(dict(has_card=False, body_lines=text, warnings=[]), live, ctx.now)
    files = await asyncio.to_thread(_files, row[0], draft.content)
    info = _manifest(row, order, draft.content, files)
    info.update(
        brief_version=version,
        unit=live["draft"]["unit"],
        conditions=live["draft"]["conditions"],
        store=order["profile"]["name"],
        timeline_digest=row[1].timeline_digest,
    )
    return dict(manifest=info, digest=catalog.digest(info)), files


def images(files):
    return {
        k: "data:image/jpeg;base64," + base64.b64encode(v).decode()
        for k, v in files.items()
        if k.endswith(".jpg")
    }


def current(r):
    return r.snapshot.get("approval") if not r.snapshot.get("withdrawal") else None


def summary(r, *, staff=False):
    s = r.snapshot
    if "package" not in s:
        return {}
    info = {
        **s["package"],
        "approved_at": (current(r) or {}).get("at"),
        "offline": (current(r) or {}).get("offline", False),
        "allowed": bool(s.get("download_key") and current(r)),
        "delivered_at": s.get("delivered_at"),
    }
    if staff:
        info["events"] = [
            {k: v for k, v in e.items() if k not in ("input", "request_id")} for e in s.get("events", [])
        ]
        info["withdrawn"] = bool(s.get("withdrawal"))
    return {"package": info}


async def verify(ctx, order, row, r):
    s = r.snapshot
    if (
        r.reviewer != order["fields"]["approver_code"]
        or order["revision"] != s["order_revision"]
        or ctx.profile.revision != s["profile_revision"]
        or order["source_changed"]
        or order["missing"]
    ):
        raise intake._not_found()
    head, status, _ = await canvas._brief(ctx, r.order_id)
    if status != "confirmed" or head != s["package"]["manifest"]["brief_version"]:
        raise conflict()


def _check(r, body):
    if r.snapshot.get("package", {}).get("digest") != body.digest:
        raise conflict()


def _approve(r, now, offline):
    if r.feedback or current(r):
        raise conflict()
    return dict(at=now.isoformat(), offline=offline)


async def approve(ctx, r, row, body):
    _check(r, body)
    s = r.snapshot
    if not secrets.compare_digest(secret(body.code), s["approval_key"]):
        raise intake._not_found()
    if current(r):
        if current(r).get("request_id") != body.request_id:
            raise conflict()
    else:
        decision = _approve(r, ctx.now, False)
        await asyncio.to_thread(verified_files, row, s["package"])
        from services.merchant import reviews

        await reviews._authorized(ctx, r)
        r.snapshot = {**s, "approval": {**decision, "request_id": body.request_id}}
    return dict(request_id=body.request_id, **summary(r))


def verified_files(row, package):
    info = package["manifest"]
    files = _files(row[0], Copy.model_validate(info["content"]))
    if (
        catalog.digest(info) != package["digest"]
        or info["files"]["film.mp4"] != row[1].media_sha256
        or any(hashlib.sha256(v).hexdigest() != info["files"][k] for k, v in files.items())
    ):
        raise conflict()
    files["manifest.json"] = json.dumps(info, ensure_ascii=False, indent=2).encode()
    return files


async def change(ctx, r, body, code):
    from services.merchant import reviews

    _check(r, body)
    s = dict(r.snapshot)
    action = body.action
    digest = catalog.digest([body.model_dump(), secret(code) if action == "allow" else None])
    events = s.get("events", [])
    for event in events:
        if event.get("request_id") == body.request_id:
            if event["input"] != digest:
                raise conflict()
            return
    now = ctx.now.isoformat()
    if action in ("allow", "offline", "delivered"):
        row, _ = await reviews._authorized(ctx, r)
        await asyncio.to_thread(verified_files, row, s["package"])
        await reviews._authorized(ctx, r)
    if action == "offline":
        s["approval"] = _approve(r, ctx.now, True)
    elif not current(r):
        raise conflict()
    elif action == "allow":
        if secret(code) in (s["approval_key"], r.invite_hash):
            raise conflict()
        s["download_key"] = secret(code)
    elif action == "withdraw":
        s["withdrawal"] = now
        s.pop("download_key", None)
        if not r.revoked_at:
            r.revoked_at, r.revoked_by = ctx.now, ctx.actor
    elif action == "stop":
        s.pop("download_key", None)
    elif action == "delivered":
        if not s.get("download_key") or s.get("delivered_at"):
            raise conflict()
        s["delivered_at"] = now
    event = dict(
        action=action,
        evidence=body.evidence,
        actor=ctx.actor,
        at=now,
        request_id=body.request_id,
        input=digest,
    )
    r.snapshot = {**s, "events": [*events, event]}


def export(r, row, body):
    _check(r, body)
    if not current(r) or not secrets.compare_digest(secret(body.code), r.snapshot.get("download_key", "")):
        raise intake._not_found()
    files = verified_files(row, r.snapshot["package"])
    if body.file == "film.mp4":
        src = row[0]
        key = src.snapshot["source"]["final"]
        item = src.snapshot["assets"][key]
        return canvas_files.read_asset(
            src.workspace_id, src.order_id, src.fingerprint, key, item, 0, item["size"]
        )
    if body.file != "package.zip":
        return io.BytesIO(files[body.file])
    out = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        with archive.open("film.mp4", "w") as dest, _movie(row[0]) as movie:
            shutil.copyfileobj(movie, dest)
    out.seek(0)
    return out
