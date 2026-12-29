"""Local price-card rebuild on a frozen Web job, optionally using shots from the confirmed brief."""

import asyncio
import copy
import mimetypes
import subprocess
import tempfile
from pathlib import Path

from fastapi import HTTPException
from PIL import Image, ImageDraw
from pydantic import Field

from db import connection
from services.ecom import branding, offer_card
from services.merchant import (
    canvas,
    canvas_files,
    canvas_source,
    catalog,
    footage,
    refinement,
)


class Recut(canvas.WebInput):
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    parent_version: int = Field(ge=1, lt=2**31)
    request_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{8,64}$")
    replace_clips: bool


def _encode(out, *args):
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-filter_complex_threads",
            "1",
            *args,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-threads",
            "2",
            out,
        ],
        capture_output=True,
        check=True,
        timeout=240,
    )


def _card(out, source, seconds):
    w, h = source["width"], source["height"]
    meta = source["card"]
    image = Image.new("RGB", (w, h), "#143c37")
    draw = ImageDraw.Draw(image)
    for line, y, size, color in [
        (meta["name"], 0.32, 0.087, "white"),
        ("¥" + meta["price"], 0.46, 0.19, "#ffda8d"),
        (meta["note"], 0.585, 0.064, "white"),
        (meta["cta"], 0.79, 0.06, "#ffda8d"),
    ]:
        if not line:
            continue
        font = branding._font(round(size * w))
        if draw.textlength(line, font=font) > 0.9 * w:
            raise HTTPException(422, "价格卡文字过长，请缩短商品名、条件或引导")
        draw.text((w / 2, h * y), line, fill=color, font=font, anchor="mm")
    pic = out.with_suffix(".png")
    image.save(pic)
    _encode(out, "-loop", "1", "-framerate", "30", "-i", pic, "-t", str(seconds), "-an")


def _splice(files, source, replacements, folder):
    w, h = source["width"], source["height"]
    args = ["-i", files["original"]]
    graph = []
    video = "0:v"
    for n, (i, (spec, data)) in enumerate(replacements.items(), 1):
        shot = source["shots"][i]
        sid = shot["shot_id"]
        if shot["estimated"] or spec["keep_audio"] or spec["duration_ms"] != shot["duration_ms"]:
            raise HTTPException(422, "请核对实拍切点与时长，并关闭实拍原声")
        raw = folder / f"input{n}.mp4"
        raw.write_bytes(data)
        take = folder / f"take{n}.mp4"
        trim = spec["trim_start_ms"] / 1000
        seconds = shot["duration_ms"] / 1000
        length = (spec["trim_end_ms"] - spec["trim_start_ms"]) / 1000
        fit = (
            f"increase,crop={w}:{h}"
            if spec["framing"] == "crop"
            else f"decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"
        )
        _encode(
            take,
            "-ss",
            str(trim),
            "-t",
            str(length),
            "-i",
            raw,
            "-vf",
            f"scale={w}:{h}:force_original_aspect_ratio={fit},setsar=1,fps=30,tpad=stop_mode=clone:stop_duration={seconds}",
            "-an",
            "-t",
            str(seconds),
        )
        start, end = shot["start_ms"] / 1000, shot["end_ms"] / 1000
        args.extend(["-i", take])
        graph.extend(
            [
                f"[{n}:v]setpts=PTS-STARTPTS+{start}/TB[r{n}]",
                f"[{video}][r{n}]overlay=enable='gte(t,{start})*lt(t,{end})'[v{n}]",
            ]
        )
        video = f"v{n}"
        for suffix in ("part", "frame", "overlay"):
            files.pop(f"{sid}.{suffix}", None)
        files[f"{sid}.clip"] = take
        for labels in source.get("body_texts", []):
            if labels["shot_id"] == sid:
                for k in ("title", "sticker", "subtitle", "price", "note", "cta"):
                    labels.pop(k, None)
        shot.update(
            clip=f"{sid}.clip",
            frame=None,
            overlay=None,
            part=None,
            frame_role="unknown",
            missing=["frame"],
            onscreen_text=None,
            onscreen_status="unknown",
            source_verified=False,
            clip_method="footage",
            freeze_ms=shot["duration_ms"] - round(length * 1000),
            trim_ms=0,
            clip_duration_ms=shot["duration_ms"],
            replacement=spec,
            source_status={"clip": "verified", "audio": shot["source_status"].get("audio", "unknown")},
        )
    out = folder / "main.mp4"
    _encode(
        out,
        *args,
        "-filter_complex",
        ";".join(graph),
        "-map",
        f"[{video}]",
        "-map",
        "0:a?",
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
    )
    files["original"] = out


def _render(view, source, spec, replacements, folder):
    files = {}
    for i, (key, item) in enumerate(view["assets"].items()):
        if key in ("final", "card", "card_video", "cover", "original_cover", source.get("cover")):
            continue
        path = folder / (str(i) + (mimetypes.guess_extension(item["mime_type"]) or ".bin"))
        canvas_files.copy_asset(view, key, path)
        files[key] = path
    if replacements:
        _splice(files, source, replacements, folder)
    files["card"] = folder / "card.mp4"
    _card(files["card"], source, spec["card_ms"] / 1000)
    card = folder / "joined.mp4"
    duration = offer_card.join(files["original"], files["card"], card)
    files["final"] = card
    if source["brand"]:
        files["card_video"] = card
        files["final"] = folder / "brand.mp4"
        branding.brand_video(
            str(card),
            source["brand"]["config"],
            files["final"],
            logo_file=files.get("brand.logo"),
            end_file=files.get("brand.end"),
        )
    info, _ = canvas_source._final(files["final"], canvas_files.MAX_FILE)
    shots = source["shots"]
    if abs(info["duration_ms"] - source["duration_ms"]) > 42:
        raise ValueError
    source.update(
        info,
        dependencies=list(files),
        cover=None,
        timeline=canvas_source._timeline(
            shots, shots[-1]["end_ms"], round(duration * 1000), info["duration_ms"]
        ),
    )
    hashes = {k: canvas_source._sha(v) for k, v in files.items()}
    source["fingerprint"] = catalog.digest([view["fingerprint"], hashes, source["rebuild"]])
    return canvas_source.SourcePlan(source, files, hashes)


async def save(principal, oid, body):
    factory = connection.get_session_factory()
    digest = catalog.digest([oid, body.model_dump()])
    async with factory() as db:
        ctx = await canvas._context(db, principal, body)
        if prior := await canvas._replay(ctx, oid, body.request_id, digest):
            return prior
        live = await canvas._check(ctx, oid, body)
        row = await canvas._one(ctx, order_id=oid, job_id=body.job_id, fingerprint=body.fingerprint)
        order = await ctx.read_orders(oid, recheck_sources=True)
        view = canvas._version(ctx, row, order)
        source = copy.deepcopy(row[0].snapshot["source"])
        draft = live["draft"]
        brand = source["brand"]
        previous, _ = canvas._frozen_dependencies(row)
        missing_brand_layer = brand and (
            brand["has_logo"] is None
            or (brand["has_logo"] and "brand.logo" not in view["assets"])
            or (brand["config"].get("end_card") and "brand.end" not in view["assets"])
        )
        if (
            view["version"] != body.parent_version
            or source["variant"] != body.variant
            or not source["has_card"]
            or "original" not in view["assets"]
            or not source["shots"]
            or draft["path"] != "story"
            or not draft["price_card"]
            or draft["transition_ms"] != 400
            or not previous <= set(canvas._permissions(live, body, source))
            or missing_brand_layer
        ):
            raise HTTPException(409, "请核对原片、价格卡、品牌图层与制作许可")
        source.update(
            card=dict(
                name=draft["product"],
                price=live["facts"]["price_cny"],
                note=f"每{draft['unit']}"
                + (" · " + draft["conditions"] if draft["conditions"] != "无" else ""),
                cta=live["effective_cta"],
                points=[],
            ),
            card_status="verified",
            rebuild=dict(parent=body.parent_version, brief=body.brief_version, clips=body.replace_clips),
        )
        replacements = {}
        if body.replace_clips:
            for i, shot in enumerate(draft["shots"]):
                if shot["source"] != "clip":
                    continue
                if i >= len(source["shots"]) or source["shots"][i]["start_ms"] != sum(
                    s["duration_ms"] for s in draft["shots"][:i]
                ):
                    raise HTTPException(422, "请核对实拍切点与时长，并关闭实拍原声")
                data, _ = await asyncio.to_thread(
                    footage.preview, ctx.ws, order, shot["grant_id"], shot["media_id"]
                )
                replacements[i] = (shot, data)
            if not replacements:
                raise HTTPException(422, "请先在简报里选择实拍")
    try:
        with tempfile.TemporaryDirectory(prefix="merchant-recut-") as temp:
            async with refinement._RENDER:
                plan = await asyncio.to_thread(_render, view, source, draft, replacements, Path(temp))
            async with factory() as db:
                ctx = await canvas._context(db, principal, body)
                _, existing, parent, proof, checked = await canvas._binding(ctx, oid, body, plan, None)
                if parent != body.parent_version:
                    raise HTTPException(409, "请刷新工单并核对最新版本")
            confirm = canvas.Confirm(request_id=body.request_id, preview_hash=proof)
            return await canvas.commit_plan(principal, oid, body, confirm, digest, plan, existing, checked)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise HTTPException(503, "本机合成或帧数核验失败，请检查 FFmpeg 和存储空间") from None
