"""Reproducible offline 12-second Blue Pour-Over Cup seed script for Stage 6b.

Creates a dedicated main-case project with:
- Scene 1: shot 1 (4s cup body close-up, "手冲总是又苦又涩？") + shot 2 (4s pouring water, INDEPENDENT frame source!)
- Scene 2: shot 3 (4s cup finish, INDEPENDENT frame source!)
- Real per-shot dry voice MP3 files (voice-0.mp3, voice-1.mp3, voice-2.mp3) with is_dry=True receipts
- Real FFmpeg-composed 12s baseline R final MP4 (no background music)
- Pre-created Stage 6a Experiment deriving:
  - A (hook): first sentence -> "手冲总发苦？"  (expected new video actions: 0)
  - B (opening_shot): overhead shot 1, same first frame/duration/narration (expected new video actions: 1)
  - C (bgm): none -> authorized local chill_warm_pad.mp3 (expected new video actions: 0)

Usage:
    DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:55459/exp6b_demo \
    OUTPUT_DIR=/tmp/out6b \
    WEB_FAKE_PIPELINE=1 \
    SCENE_GRAPH_WORKSPACES=default \
    SCENE_STUDIO_WORKSPACES=default \
    SCENE_RENDER_WORKSPACES=default \
    EXPERIMENT_WORKSPACES=default \
    python -m scripts.experiment_batch_demo CUP6BDEMO
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image
from sqlalchemy import select

FORBIDDEN_DB_NAMES = frozenset({"myaivideos", "postgres", "template0", "template1"})
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,16}$")

SHOT1_NARRATION = "手冲总是又苦又涩？"
SHOT2_NARRATION = "水温稳在九十二度。"
SHOT3_NARRATION = "釉面蓝杯一杯到位。"
A_HOOK_NARRATION = "手冲总发苦？"
B_OPENING_VISUAL = "俯拍蓝色手冲杯，保留首帧光影展示釉面"
C_BGM_FILENAME = "chill_warm_pad.mp3"


def _det_id(project_id: str, suffix: str) -> str:
    return hashlib.sha256(f"demo6b:{project_id}:{suffix}".encode()).hexdigest()[:16].upper()


def _sha_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _validate_env(project_id: str) -> tuple[str, Path, str]:
    if not PROJECT_ID_RE.match(project_id):
        raise SystemExit(f"Invalid project_id: {project_id!r}")
    if os.getenv("WEB_FAKE_PIPELINE") != "1":
        raise SystemExit("Refusing to run without WEB_FAKE_PIPELINE=1.")
    db_url = (os.getenv("DATABASE_URL") or "").strip()
    out_raw = (os.getenv("OUTPUT_DIR") or "").strip()
    if not db_url or not out_raw:
        raise SystemExit("Explicit DATABASE_URL and OUTPUT_DIR are required.")
    if db_url.startswith("postgres"):
        db_name = (urlparse(db_url.replace("postgresql+asyncpg://", "postgresql://")).path or "").lstrip("/")
        if not db_name or db_name.lower() in FORBIDDEN_DB_NAMES:
            raise SystemExit(f"Refusing to touch protected database: {db_name!r}")
    ws = (os.getenv("DEMO_WORKSPACE_ID") or "default").strip()
    return db_url, Path(out_raw).resolve(), ws


def _make_video(path: Path, seconds: int, color: str) -> None:
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s=720x1280:r=24:d={seconds}",
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(path),
        ],
        timeout=60,
        check=True,
    )


def _extract_tail(video_path: Path, tail_path: Path) -> str:
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-sseof", "-0.1", "-i", str(video_path),
            "-frames:v", "1", "-q:v", "2", str(tail_path),
        ],
        timeout=30,
        check=True,
    )
    return _sha_file(tail_path)


async def seed(project_id: str) -> dict:
    _, out_root, ws = _validate_env(project_id)
    from config.settings import get_settings
    from db import connection
    from db.models import SceneBranch, SceneBranchEvent, SceneOrder, SceneRevision, UsageCharge, WebAsset, WebProject, Workspace
    from layers.L3_visual.scene_contract import fingerprint
    from services.accounts import context
    from services.generation import experiments as exp_mod, graph, scene_budget as budget, scene_composition as comp, scene_graph as sg
    from services.generation.fakes import _synthesize_speech_like_tts

    cfg = get_settings()
    for attr in ("scene_graph_workspaces", "scene_studio_workspaces", "scene_render_workspaces", "experiment_workspaces"):
        allowed = {x.strip() for x in getattr(cfg, attr, "").split(",") if x.strip()}
        if ws not in allowed:
            raise SystemExit(f"Workspace {ws!r} must be enabled in {attr.upper()}.")

    proj_dir = out_root / project_id
    proj_dir.mkdir(parents=True, exist_ok=True)
    sf = connection.get_session_factory()
    principal = context.Principal(workspace_id=ws, user_id="demo6b", username="demo6b", is_admin=True)
    from contextlib import contextmanager

    @contextmanager
    def _as_principal(p):
        tok = context.set_current(p)
        try:
            yield
        finally:
            context.reset_current(tok)

    with _as_principal(principal):
        async with sf() as db:
            existing_proj = await db.get(WebProject, project_id)
            if existing_proj:
                exps = (await db.execute(select(exp_mod.Experiment).filter_by(workspace_id=ws, project_id=project_id))).scalars().all()
                brs = (await db.execute(select(SceneBranch).filter_by(workspace_id=ws, project_id=project_id))).scalars().all()
                r_br = next((b for b in brs if b.chosen), None) or brs[0]
                return {
                    "ok": True,
                    "reused": True,
                    "project_id": project_id,
                    "branch_r": r_br.id,
                    "experiment_id": exps[0].id if exps else None,
                }

            ws_row = await db.get(Workspace, ws)
            if not ws_row:
                db.add(Workspace(id=ws, name=f"Workspace {ws}", monthly_budget_cny=Decimal("500.00"), disabled=False))
                await db.flush()

            # Generate real PNG first frames, 3 independent 4s silent MP4s, 3 dry MP3 voices, and composed 12s R MP4
            s1_id = _det_id(project_id, "scene1").lower()
            s2_id = _det_id(project_id, "scene2").lower()
            k1 = _det_id(project_id, "shot1").lower()
            k2 = _det_id(project_id, "shot2").lower()
            k3 = _det_id(project_id, "shot3").lower()

            f1 = proj_dir / "f1.png"
            f2 = proj_dir / "f2.png"
            f3 = proj_dir / "f3.png"
            Image.new("RGB", (720, 1280), "#194f89").save(f1)
            Image.new("RGB", (720, 1280), "#3f9eac").save(f2)
            Image.new("RGB", (720, 1280), "#e5c981").save(f3)

            v1 = proj_dir / "s1_1.mp4"
            v2 = proj_dir / "s1_2.mp4"
            v3 = proj_dir / "s2_3.mp4"
            _make_video(v1, 4, "0x194f89")
            _make_video(v2, 4, "0x3f9eac")
            _make_video(v3, 4, "0xe5c981")
            t1 = _extract_tail(v1, proj_dir / "s1_1_tail.jpg")
            t2 = _extract_tail(v2, proj_dir / "s1_2_tail.jpg")
            t3 = _extract_tail(v3, proj_dir / "s2_3_tail.jpg")

            # Real per-shot dry voice MP3 files (4s windows)
            voice_id = "demo_zh_female"
            a1 = proj_dir / "dry_voice_1.mp3"
            a2 = proj_dir / "dry_voice_2.mp3"
            a3 = proj_dir / "dry_voice_3.mp3"
            for mp3, txt in ((a1, SHOT1_NARRATION), (a2, SHOT2_NARRATION), (a3, SHOT3_NARRATION)):
                _synthesize_speech_like_tts(txt, str(mp3), target_duration_sec=4.0)

            db.add(WebProject(
                id=project_id,
                workspace_id=ws,
                conversation_id=f"conv-{project_id}",
                title="蓝色手冲杯 12 秒（6b 主案例）",
                status="storyboard_ready",
            ))
            await db.flush()

            asset_specs = [
                ("F1", f1, "scene_image", "image/png"),
                ("F2", f2, "scene_image", "image/png"),
                ("F3", f3, "scene_image", "image/png"),
                ("V1", v1, "scene_video", "video/mp4"),
                ("V2", v2, "scene_video", "video/mp4"),
                ("V3", v3, "scene_video", "video/mp4"),
                ("DV1", a1, "scene_audio", "audio/mpeg"),
                ("DV2", a2, "scene_audio", "audio/mpeg"),
                ("DV3", a3, "scene_audio", "audio/mpeg"),
            ]
            asset_objs: dict[str, WebAsset] = {}
            for key, path, kind, mime in asset_specs:
                aid = _det_id(project_id, key)
                obj = WebAsset(
                    id=aid,
                    project_id=project_id,
                    kind=kind,
                    rel_path=path.resolve().relative_to(out_root).as_posix(),
                    title=path.name,
                    mime_type=mime,
                )
                db.add(obj)
                asset_objs[key] = obj
            await db.flush()

            def _take_obj(v_key: str, tail_sha: str, f_key: str, visual: str) -> dict:
                v_path = {"V1": v1, "V2": v2, "V3": v3}[v_key]
                f_path = {"F1": f1, "F2": f2, "F3": f3}[f_key]
                aid = asset_objs[v_key].id
                fid = asset_objs[f_key].id
                return {
                    "selected": "1",
                    "takes": {
                        "1": {
                            "media": {"asset_id": aid, "sha256": _sha_file(v_path), "tail": tail_sha, "measured": 4.0},
                            "script": graph.script_version({"scene_summary": visual}),
                            "subjects": {},
                            "source": {"frame": fid},
                            "used_source": {"frame": {"asset_id": fid, "sha256": _sha_file(f_path)}},
                            "render_id": f"seed-{v_key.lower()}",
                        }
                    },
                }

            doc = {
                "voice": voice_id,
                "subjects": {},
                "scenes": [
                    {"id": s1_id, "name": "第一场：杯身与注水", "included": True, "whole": None, "members": [k1, k2]},
                    {"id": s2_id, "name": "第二场：独立收尾", "included": True, "whole": None, "members": [k3]},
                ],
                "shots": {
                    k1: {
                        "clip_no": 1,
                        "seconds": 4,
                        "visual": "推近蓝色手冲杯，展现釉面纹理",
                        "narration": SHOT1_NARRATION,
                        "hint": "咖啡吧台",
                        "location": "工作室吧台",
                        "character": "",
                        "refs": [],
                        "source": {"frame": asset_objs["F1"].id},
                        "frames": {asset_objs["F1"].id: {"asset_id": asset_objs["F1"].id, "sha256": _sha_file(f1)}},
                        **_take_obj("V1", t1, "F1", "推近蓝色手冲杯，展现釉面纹理"),
                    },
                    k2: {
                        "clip_no": 2,
                        "seconds": 4,
                        "visual": "热水缓缓注入蓝色手冲杯，独立来源",
                        "narration": SHOT2_NARRATION,
                        "hint": "咖啡吧台",
                        "location": "工作室吧台",
                        "character": "",
                        "refs": [],
                        "source": {"frame": asset_objs["F2"].id},
                        "frames": {asset_objs["F2"].id: {"asset_id": asset_objs["F2"].id, "sha256": _sha_file(f2)}},
                        **_take_obj("V2", t2, "F2", "热水缓缓注入蓝色手冲杯，独立来源"),
                    },
                    k3: {
                        "clip_no": 3,
                        "seconds": 4,
                        "visual": "手冲完成杯面特写，独立收尾",
                        "narration": SHOT3_NARRATION,
                        "hint": "木质桌面",
                        "location": "展示区桌面",
                        "character": "",
                        "refs": [],
                        "source": {"frame": asset_objs["F3"].id},
                        "frames": {asset_objs["F3"].id: {"asset_id": asset_objs["F3"].id, "sha256": _sha_file(f3)}},
                        **_take_obj("V3", t3, "F3", "手冲完成杯面特写，独立收尾"),
                    },
                },
                "cut": {},
                "final": None,
            }

            # Compose real 12s baseline R MP4 (no BGM, reusing the 3 dry voice MP3s!)
            assets_map = {a.id: a for a in asset_objs.values()}
            dry_seed = {}
            for k, dv_key, path, txt in (
                (k1, "DV1", a1, SHOT1_NARRATION),
                (k2, "DV2", a2, SHOT2_NARRATION),
                (k3, "DV3", a3, SHOT3_NARRATION),
            ):
                dry_seed[k] = {
                    "shot_id": k,
                    "asset_id": asset_objs[dv_key].id,
                    "sha256": _sha_file(path),
                    "is_dry": True,
                    "text_hash": _sha_text(txt),
                    "voice": voice_id,
                    "duration": 4.0,
                    "voice_version": comp.DRY_VOICE_VERSION,
                }
            paths, plan = comp.timeline_allowing_bgm(doc, assets_map, "cut")
            comp.captions(proj_dir, plan)
            speech_wav, dry_ev = comp.build_batch_audio(
                proj_dir, plan, reused_dry_voices=dry_seed, assets=assets_map
            )
            r_final = comp.compose_with_audio(proj_dir, paths, plan, speech_wav, "R_final.mp4")
            r_sha = _sha_file(r_final)
            r_asset = WebAsset(
                id=_det_id(project_id, "RFINAL"),
                project_id=project_id,
                kind="scene_video",
                rel_path=r_final.resolve().relative_to(out_root).as_posix(),
                title="R_final.mp4",
                mime_type="video/mp4",
            )
            db.add(r_asset)
            await db.flush()

            doc["cut"] = sg.cut_inputs(doc)
            doc["final"] = {"asset_id": r_asset.id, "sha256": r_sha, "measured": plan["measured"], "bgm": None}

            br_r = SceneBranch(
                id=_det_id(project_id, "BRR"),
                workspace_id=ws,
                project_id=project_id,
                creation_key="baseline",
                name="基准原片 R（逐镜 12s）",
                head=1,
                chosen=True,
                archived=False,
            )
            db.add(br_r)
            await db.flush()
            db.add(SceneRevision(
                workspace_id=ws,
                project_id=project_id,
                branch_id=br_r.id,
                revision=1,
                action="seed_r",
                actor="demo6b",
                request_id=f"seed6b-{project_id}-r1",
                request_hash=fingerprint({"seed": project_id}),
                snapshot=doc,
                projection=sg.projection(doc),
            ))
            db.add(SceneBranchEvent(
                workspace_id=ws,
                project_id=project_id,
                branch_id=br_r.id,
                revision=1,
                actor="demo6b",
                action="choose",
                request_id=f"seed6b-{project_id}-choose",
                request_hash=fingerprint({"choose": project_id}),
                details={"name": br_r.name, "final": {"asset_id": r_asset.id, "sha256": r_sha}},
            ))

            # Completed baseline compose order carrying verified dry_voices & simulated settled cost
            ord_id = _det_id(project_id, "ORDR")
            db.add(SceneOrder(
                id=ord_id,
                workspace_id=ws,
                project_id=project_id,
                branch_id=br_r.id,
                revision=1,
                request_id=f"seed6b-{project_id}-comp",
                request_hash=fingerprint({"comp": project_id}),
                status="completed",
                quote={
                    "mode": "compose",
                    "transition": "cut",
                    "total_cny": 0.27,
                    "offline": True,
                    "scene_id": None,
                    "scope": "refresh",
                    "version": budget.VERSION,
                    "rates": budget.rates(),
                    "steps": [],
                    "actions": [{"kind": "post", "step": 0, "limit_cny": 0.25}],
                },
                outcome={
                    "settled_cny": 0.27,
                    "unverified_cny": 0.0,
                    "released_cny": 0.0,
                    "billing_status": "settled",
                    "sequence": 1,
                    "final": {"asset_id": r_asset.id, "sha256": r_sha, "measured": plan["measured"]},
                    "dry_voices": list(dry_seed.values()),
                    "speech_sha256": _sha_file(speech_wav),
                    "timeline": plan,
                },
                actions=[],
            ))
            now = datetime.now(timezone.utc)
            db.add(UsageCharge(
                workspace_id=ws,
                kind="scene_mock",
                ref_id=ord_id,
                title="R 基线合成（模拟）",
                amount_cny=Decimal("0.2700"),
                status="settled",
                user_id="demo6b",
                created_at=now,
                updated_at=now,
            ))
            await db.commit()

        # Create the frozen Stage 6a Experiment deriving A / B / C cleanly via existing API service!
        p_req = exp_mod.PreviewRequest(
            name="蓝杯 12s 主案例实验（6b）",
            parent_branch_id=br_r.id,
            parent_revision=1,
            platform="douyin",
            account="demo-6b",
            traffic_type="organic",
            window_hours=72,
            primary_metric="completion_rate",
            variants=[
                exp_mod.VariantSpec(label="A", factor="hook", shot_id=k1, narration=A_HOOK_NARRATION),
                exp_mod.VariantSpec(label="B", factor="opening_shot", shot_id=k1, visual=B_OPENING_VISUAL),
                exp_mod.VariantSpec(
                    label="C",
                    factor="bgm",
                    bgm=exp_mod.BgmSpec(filename=C_BGM_FILENAME, in_sec=0.0, volume_ratio=0.3, fade_in_sec=0.5, fade_out_sec=0.5),
                ),
            ],
        )
        prev = await exp_mod.preview(project_id, p_req)
        c_req = exp_mod.CreateExperimentRequest(
            **p_req.model_dump(),
            request_id=f"seed6b-{project_id}-exp",
            preview_hash=prev["preview_hash"],
        )
        exp_out = await exp_mod.create(project_id, c_req)
        return {
            "ok": True,
            "reused": False,
            "project_id": project_id,
            "branch_r": br_r.id,
            "r_final_asset_id": r_asset.id,
            "r_final_path": str(r_final),
            "r_final_sha256": r_sha,
            "experiment_id": exp_out["id"],
            "shots": {"shot1": k1, "shot2": k2, "shot3": k3},
            "dry_voices": {k: {"asset_id": v["asset_id"], "sha256": v["sha256"]} for k, v in dry_seed.items()},
        }


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python -m scripts.experiment_batch_demo <PROJECT_ID>")
    print(json.dumps(asyncio.run(seed(sys.argv[1])), ensure_ascii=False))


if __name__ == "__main__":
    main()
