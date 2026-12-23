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
from types import SimpleNamespace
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

    proj_dir = (out_root / project_id).resolve()
    if not proj_dir.is_relative_to(out_root):
        raise SystemExit(f"Unsafe project output directory: {proj_dir}")
    sf = connection.get_session_factory()
    principal = context.Principal(workspace_id=ws, user_id="demo6b", username="demo6b", is_admin=True)
    from contextlib import contextmanager
    import shutil
    import tempfile

    @contextmanager
    def _as_principal(p):
        tok = context.set_current(p)
        try:
            yield
        finally:
            context.reset_current(tok)

    expected_names = (
        "f1.png", "f2.png", "f3.png",
        "s1_1.mp4", "s1_2.mp4", "s2_3.mp4",
        "s1_1_tail.jpg", "s1_2_tail.jpg", "s2_3_tail.jpg",
        "dry_voice_1.mp3", "dry_voice_2.mp3", "dry_voice_3.mp3",
        "captions.srt", "speech.wav", "R_final.mp4",
    )

    exp_request = f"seed6b-{project_id}-exp"
    order_id = _det_id(project_id, "ORDR")

    async def _ensure_experiment(branch_id: str) -> dict:
        k1 = _det_id(project_id, "shot1").lower()
        p_req = exp_mod.PreviewRequest(
            name="蓝杯 12s 主案例实验（6b）",
            parent_branch_id=branch_id,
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
            request_id=exp_request,
            preview_hash=prev["preview_hash"],
        )
        try:
            return await exp_mod.create(project_id, c_req)
        except Exception:
            # A timeout after COMMIT is not a rollback. Re-read the exact idempotency key
            # on a separate connection. Never compensate a committed baseline on this path.
            async with sf() as reader:
                saved = (await reader.execute(select(exp_mod.Experiment).filter_by(
                    workspace_id=ws, project_id=project_id, request_id=exp_request,
                ))).scalar_one_or_none()
                if saved and saved.final_asset_id == _det_id(project_id, "RFINAL") and saved.preview_hash == prev["preview_hash"]:
                    return {"id": saved.id}
            raise

    with _as_principal(principal):
        async with sf() as db:
            existing_proj = await db.get(WebProject, project_id)
            if existing_proj:
                if (existing_proj.workspace_id or "default") != ws:
                    raise SystemExit(f"Project {project_id!r} belongs to another workspace; refusing to reuse.")
                exps = (await db.execute(select(exp_mod.Experiment).filter_by(workspace_id=ws, project_id=project_id))).scalars().all()
                brs = (await db.execute(select(SceneBranch).filter_by(workspace_id=ws, project_id=project_id))).scalars().all()
                r_br = next((b for b in brs if b.chosen), None)
                if not r_br:
                    raise SystemExit(f"Existing project {project_id!r} is missing chosen baseline branch R.")
                exp0 = next((e for e in exps if e.request_id == exp_request), None)
                incomplete = exp0 is None
                if r_br.id != _det_id(project_id, "BRR") or r_br.archived or r_br.head != 1:
                    raise SystemExit("Unrecognized or modified baseline branch.")
                if incomplete:
                    if exps or len(brs) != 1:
                        raise SystemExit("Existing project has unrelated experiments or branches.")
                    seed_order = await db.get(SceneOrder, order_id)
                    if not seed_order or (seed_order.workspace_id, seed_order.project_id, seed_order.branch_id,
                                          seed_order.request_id, seed_order.status) != (
                            ws, project_id, r_br.id, f"seed6b-{project_id}-comp", "completed"):
                        raise SystemExit("No verifiable demo baseline order.")
                    manifest = (seed_order.outcome or {}).get("seed_manifest") or {}
                    if not manifest or set(expected_names) - {"captions.srt"} - {Path(key).name for key in manifest}:
                        raise SystemExit("Missing complete seed manifest.")
                    for rel, sha in manifest.items():
                        fp = out_root / rel
                        if not fp.resolve().is_relative_to(proj_dir) or not fp.is_file() or _sha_file(fp) != sha:
                            raise SystemExit(f"Interrupted seed file missing or changed: {rel}")
                    charges = (await db.execute(select(UsageCharge).filter_by(
                        workspace_id=ws, kind="scene_mock", ref_id=order_id, user_id="demo6b",
                    ))).scalars().all()
                    if len(charges) != 1 or charges[0].amount_cny != Decimal("0.27") or charges[0].status != "settled":
                        raise SystemExit("Cannot verify original baseline charge.")
                    final = seed_order.outcome.get("final") or {}
                    exp0 = SimpleNamespace(final_asset_id=_det_id(project_id, "RFINAL"), final_sha256=final.get("sha256"))
                    if not exp0.final_sha256:
                        raise SystemExit("Incomplete seed has no baseline fingerprint.")
                if not exp0.final_asset_id:
                    raise SystemExit(f"Existing project {project_id!r} experiment missing baseline final_asset_id.")
                assets_rows = {
                    a.id: a for a in (await db.execute(select(WebAsset).filter_by(project_id=project_id))).scalars().all()
                }
                r_asset_row = assets_rows.get(exp0.final_asset_id)
                if not r_asset_row:
                    raise SystemExit(f"Existing project {project_id!r} baseline R asset row missing.")
                r_fp = (out_root / r_asset_row.rel_path).resolve()
                if not r_fp.is_relative_to(out_root) or not r_fp.is_file():
                    raise SystemExit(f"Existing project {project_id!r} baseline R file missing: {r_fp}")
                if exp0.final_sha256 and _sha_file(r_fp) != exp0.final_sha256:
                    raise SystemExit(f"Existing project {project_id!r} baseline R SHA-256 mismatch.")
                # Verify all registered assets exist on disk.
                for a_row in assets_rows.values():
                    afp = (out_root / a_row.rel_path).resolve()
                    if not afp.is_relative_to(out_root) or not afp.is_file():
                        raise SystemExit(f"Existing project {project_id!r} missing asset file: {afp}")
                # Verify baseline compose order bound to EXACT R final asset & ALL unique shots' dry voice receipts (P2-03).
                r_rev = (
                    await db.execute(
                        select(SceneRevision).filter_by(
                            workspace_id=ws, project_id=project_id, branch_id=r_br.id, revision=r_br.head
                        )
                    )
                ).scalar_one_or_none()
                if not r_rev or not isinstance(r_rev.snapshot, dict):
                    raise SystemExit(f"Existing project {project_id!r} missing baseline revision snapshot.")
                r_doc = r_rev.snapshot
                if incomplete and (
                    r_rev.actor != "demo6b" or r_rev.request_id != f"seed6b-{project_id}-r1"
                    or (r_doc.get("final") or {}).get("asset_id") != exp0.final_asset_id
                    or (r_doc.get("final") or {}).get("sha256") != exp0.final_sha256
                    or len(assets_rows) != 10 or any(a.rel_path not in manifest for a in assets_rows.values())
                ):
                    raise SystemExit("Baseline ownership or media references changed.")
                r_shots = r_doc.get("shots") or {}
                if len(r_shots) < 3:
                    raise SystemExit(f"Existing project {project_id!r} baseline missing 3 shots.")
                r_voice_id = str(r_doc.get("voice") or "")
                r_ords = (await db.execute(select(SceneOrder).filter_by(workspace_id=ws, project_id=project_id, branch_id=r_br.id))).scalars().all()
                matched_ord = next(
                    (
                        o for o in r_ords
                        if o.status == "completed"
                        and ((o.outcome or {}).get("final") or {}).get("asset_id") == exp0.final_asset_id
                        and (not exp0.final_sha256 or ((o.outcome or {}).get("final") or {}).get("sha256") == exp0.final_sha256)
                    ),
                    None,
                )
                if matched_ord is None:
                    raise SystemExit(f"Existing project {project_id!r} missing completed compose order matching baseline R final asset.")
                dv_list = (matched_ord.outcome or {}).get("dry_voices") or []
                matched_shots: set[str] = set()
                for dv in dv_list:
                    if not isinstance(dv, dict) or dv.get("is_dry") is not True:
                        raise SystemExit(f"Existing project {project_id!r} contains invalid dry voice receipt.")
                    sid = dv.get("shot_id")
                    if sid not in r_shots:
                        raise SystemExit(f"Existing project {project_id!r} dry voice references unknown shot: {sid}")
                    if sid in matched_shots:
                        raise SystemExit(f"Existing project {project_id!r} duplicate dry voice receipt for shot: {sid}")
                    sh = r_shots[sid]
                    expected_th = _sha_text(str(sh.get("narration") or "").strip())
                    if dv.get("text_hash") != expected_th:
                        raise SystemExit(f"Existing project {project_id!r} dry voice text_hash mismatch for shot: {sid}")
                    if dv.get("voice") != r_voice_id:
                        raise SystemExit(f"Existing project {project_id!r} dry voice id mismatch for shot: {sid}")
                    if dv.get("voice_version", comp.DRY_VOICE_VERSION) != comp.DRY_VOICE_VERSION:
                        raise SystemExit(f"Existing project {project_id!r} dry voice version mismatch for shot: {sid}")
                    if abs(float(dv.get("duration", 0)) - float(sh.get("seconds", 0))) > 0.15:
                        raise SystemExit(f"Existing project {project_id!r} dry voice duration mismatch for shot: {sid}")
                    dv_aid = dv.get("asset_id")
                    dv_sha = dv.get("sha256")
                    dv_row = assets_rows.get(dv_aid)
                    if not dv_row or not dv_sha or dv_row.project_id != project_id:
                        raise SystemExit(f"Existing project {project_id!r} dry voice receipt invalid/foreign: {dv_aid}")
                    dv_fp = (out_root / dv_row.rel_path).resolve()
                    if not dv_fp.is_relative_to(out_root) or not dv_fp.is_file() or _sha_file(dv_fp) != dv_sha:
                        raise SystemExit(f"Existing project {project_id!r} dry voice file missing or SHA-256 mismatch: {dv_fp}")
                    matched_shots.add(sid)
                if matched_shots != set(r_shots.keys()):
                    raise SystemExit(f"Existing project {project_id!r} incomplete dry voices ({len(matched_shots)}/{len(r_shots)} shots).")
                branch_id = r_br.id
                if incomplete:
                    await db.rollback()  # close the read transaction before calling the service
                    experiment_id = (await _ensure_experiment(branch_id))["id"]
                else:
                    experiment_id = exp0.id
                return {
                    "ok": True, "reused": True, "project_id": project_id, "branch_r": branch_id,
                    "experiment_id": experiment_id, "r_final_path": str(r_fp),
                    "r_final_asset_id": exp0.final_asset_id, "r_final_sha256": exp0.final_sha256,
                }

            # R8 P1-06: On clean initial run publish into proj_dir (preserving existing layout compatibility).
            # If proj_dir already contains unreferenced files from a prior aborted run (WebProject absent),
            # NEVER overwrite or unlink those shared paths — publish cleanly into a fresh immutable bundle subdir!
            publish_dir = proj_dir
            using_bundle_subdir = False
            if proj_dir.exists():
                conflicts = [name for name in expected_names if (proj_dir / name).exists()]
                if conflicts or any(proj_dir.glob(".aborted6b_*")):
                    proj_dir.mkdir(parents=True, exist_ok=True)
                    publish_dir = Path(tempfile.mkdtemp(prefix="bundle_", dir=str(proj_dir)))
                    using_bundle_subdir = True

            ws_row = await db.get(Workspace, ws)
            if not ws_row:
                db.add(Workspace(id=ws, name=f"Workspace {ws}", monthly_budget_cny=Decimal("500.00"), disabled=False))
                await db.flush()

            proj_dir_existed_before = proj_dir.exists()
            proj_dir.mkdir(parents=True, exist_ok=True)
            created_dir = not proj_dir_existed_before
            # Track published files (dest, (st_dev, st_ino), expected_sha256) and exclusive staging dirs.
            created_files: list[tuple[Path, tuple[int, int] | None, str | None]] = []
            owned_stage_dirs: list[Path] = []
            preserved_conflicts: list[Path] = []

            def _safe_rmdir_if_empty(target: Path) -> None:
                if created_dir:
                    try:
                        target.rmdir()
                    except OSError:
                        pass

            def _cleanup_stage_dirs() -> None:
                for sd in owned_stage_dirs:
                    shutil.rmtree(sd, ignore_errors=True)
                owned_stage_dirs.clear()

            def _rollback_unreferenced(
                referenced_rel_paths: set[str] | None = None,
            ) -> None:
                # Published paths can have other writers. Never recursively delete a
                # bundle, even if we created it. Retire flat links with a reversible
                # move, checking both sides of rename; an ambiguous move is retained.
                import logging
                if not using_bundle_subdir and not referenced_rel_paths:
                    try:
                        quarantine = Path(tempfile.mkdtemp(prefix=".aborted6b_", dir=proj_dir))
                    except OSError:
                        logging.exception("Cannot quarantine aborted seed %s", project_id)
                    else:
                        for fp, ident, digest in reversed(created_files):
                            dst = quarantine / fp.name
                            try:
                                st = fp.lstat()
                                if (st.st_dev, st.st_ino) != ident or _sha_file(fp) != digest:
                                    preserved_conflicts.append(fp)
                                    continue
                                os.rename(fp, dst)
                                moved = dst.lstat()
                                if (moved.st_dev, moved.st_ino) != ident or _sha_file(dst) != digest:
                                    # A competing rename won the race. Restore only if
                                    # still vacant, never overwrite the next writer.
                                    preserved_conflicts.append(dst)
                                    os.link(dst, fp, follow_symlinks=False)
                            except OSError:
                                preserved_conflicts.append(dst if dst.exists() else fp)
                        if preserved_conflicts:
                            logging.warning("Preserved concurrent changes: %s", preserved_conflicts)
                _cleanup_stage_dirs()
                _safe_rmdir_if_empty(proj_dir)

            def _commit_staged(src: Path, dest_name: str) -> Path:
                dest = publish_dir / dest_name
                src_sha = _sha_file(src)
                try:
                    # R4 P1-08: Capture identity from the PRIVATE staging source BEFORE linking.
                    src_st = src.lstat()
                    os.link(src, dest)
                    created_files.append((dest, (src_st.st_dev, src_st.st_ino), src_sha))
                    return dest
                except FileExistsError:
                    raise SystemExit(f"Refusing to overwrite existing file: {dest}") from None
                except OSError:
                    # Copy on the destination filesystem, keeping the logical destination
                    # name for IO diagnostics. The opener only creates a PRIVATE inode.
                    copy_dir = Path(tempfile.mkdtemp(prefix=".copy6b_", dir=publish_dir))
                    owned_stage_dirs.append(copy_dir)
                    partial = copy_dir / dest_name

                    def open_private(_logical_name, flags):
                        return os.open(partial, flags, 0o600)

                    with open(dest, "xb", opener=open_private) as out_f, open(src, "rb") as in_f:
                        shutil.copyfileobj(in_f, out_f)
                        out_f.flush()
                        os.fsync(out_f.fileno())
                        st = os.fstat(out_f.fileno())
                    if _sha_file(partial) != src_sha:
                        raise SystemExit(f"Staged copy checksum mismatch: {dest}")
                    # Publish with no replacement, relative to the pinned directory.
                    dir_fd = os.open(publish_dir, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.link(partial, dest_name, dst_dir_fd=dir_fd)
                    finally:
                        os.close(dir_fd)
                    created_files.append((dest, (st.st_dev, st.st_ino), src_sha))
                    return dest

            def _verify_published_integrity() -> str | None:
                """Verify BOTH (st_dev, st_ino) AND full SHA-256 of every published file (R8 P1-05)."""
                for fp, orig_ident, expected_sha in created_files:
                    try:
                        st_now = fp.lstat()
                        if orig_ident is not None and (st_now.st_dev, st_now.st_ino) != orig_ident:
                            return f"Published path {fp} was concurrently replaced (inode mismatch)"
                        if expected_sha is not None and _sha_file(fp) != expected_sha:
                            return f"Published path {fp} content was modified in-place (SHA-256 mismatch)"
                    except OSError as exc:
                        return f"Published path {fp} became unavailable ({exc})"
                return None

            async def _compensate_invalid_seed() -> None:
                """Compensate only a provably invalid, untouched seed, never on lost ACK."""
                async with sf() as reader:
                    proj = (await reader.execute(select(WebProject).filter_by(
                        id=project_id, workspace_id=ws, conversation_id=f"conv-{project_id}",
                    ).with_for_update())).scalar_one_or_none()
                    if proj is None:
                        return
                    for model, count in ((exp_mod.Experiment, 0), (SceneBranch, 1), (SceneRevision, 1),
                                         (SceneBranchEvent, 1), (SceneOrder, 1), (WebAsset, 10)):
                        rows = (await reader.execute(select(model).filter_by(project_id=project_id).with_for_update())).scalars().all()
                        if len(rows) != count:
                            return
                    order = await reader.get(SceneOrder, order_id)
                    if not order or order.project_id != project_id or order.workspace_id != ws or (
                        order.outcome or {}).get("seed_nonce") != seed_nonce:
                        return
                    charge = (await reader.execute(select(UsageCharge).filter_by(
                        workspace_id=ws, ref_id=order_id, kind="scene_mock", user_id="demo6b",
                        status="settled", amount_cny=Decimal("0.27"),
                    ).with_for_update())).scalar_one()
                    await reader.delete(charge)
                    await reader.delete(proj)
                    await reader.commit()

            seed_nonce = os.urandom(16).hex()
            try:
                try:
                    stage_dir = Path(tempfile.mkdtemp(prefix=".stage6b_", dir=str(proj_dir)))
                    owned_stage_dirs.append(stage_dir)
                except Exception:
                    _rollback_unreferenced()
                    raise

                # Generate real PNG first frames, 3 independent 4s silent MP4s, 3 dry MP3 voices inside stage_dir
                s1_id = _det_id(project_id, "scene1").lower()
                s2_id = _det_id(project_id, "scene2").lower()
                k1 = _det_id(project_id, "shot1").lower()
                k2 = _det_id(project_id, "shot2").lower()
                k3 = _det_id(project_id, "shot3").lower()

                Image.new("RGB", (720, 1280), "#194f89").save(stage_dir / "f1.png")
                Image.new("RGB", (720, 1280), "#3f9eac").save(stage_dir / "f2.png")
                Image.new("RGB", (720, 1280), "#e5c981").save(stage_dir / "f3.png")

                _make_video(stage_dir / "s1_1.mp4", 4, "0x194f89")
                _make_video(stage_dir / "s1_2.mp4", 4, "0x3f9eac")
                _make_video(stage_dir / "s2_3.mp4", 4, "0xe5c981")
                t1 = _extract_tail(stage_dir / "s1_1.mp4", stage_dir / "s1_1_tail.jpg")
                t2 = _extract_tail(stage_dir / "s1_2.mp4", stage_dir / "s1_2_tail.jpg")
                t3 = _extract_tail(stage_dir / "s2_3.mp4", stage_dir / "s2_3_tail.jpg")

                # Real per-shot dry voice MP3 files (4s windows)
                voice_id = "demo_zh_female"
                for name, txt in (("dry_voice_1.mp3", SHOT1_NARRATION), ("dry_voice_2.mp3", SHOT2_NARRATION), ("dry_voice_3.mp3", SHOT3_NARRATION)):
                    _synthesize_speech_like_tts(txt, str(stage_dir / name), target_duration_sec=4.0)

                # Keep all source media exclusively inside stage_dir until compose_with_audio() succeeds!
                # Publishing to proj_dir only right before DB commit ensures late compose failures leave 0
                # published files without ever calling unlink() on shared destination paths (R6 P1-10).
                f1 = stage_dir / "f1.png"
                f2 = stage_dir / "f2.png"
                f3 = stage_dir / "f3.png"
                v1 = stage_dir / "s1_1.mp4"
                v2 = stage_dir / "s1_2.mp4"
                v3 = stage_dir / "s2_3.mp4"
                a1 = stage_dir / "dry_voice_1.mp3"
                a2 = stage_dir / "dry_voice_2.mp3"
                a3 = stage_dir / "dry_voice_3.mp3"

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
                stage_assets_map: dict[str, SimpleNamespace] = {}
                for key, path, kind, mime in asset_specs:
                    aid = _det_id(project_id, key)
                    final_rel = (publish_dir / path.name).resolve().relative_to(out_root).as_posix()
                    stage_rel = path.resolve().relative_to(out_root).as_posix()
                    obj = WebAsset(
                        id=aid,
                        project_id=project_id,
                        kind=kind,
                        rel_path=final_rel,
                        title=path.name,
                        mime_type=mime,
                    )
                    db.add(obj)
                    asset_objs[key] = obj
                    stage_assets_map[aid] = SimpleNamespace(id=aid, rel_path=stage_rel, kind=kind, title=path.name, mime_type=mime)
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
                paths, plan = comp.timeline_allowing_bgm(doc, stage_assets_map, "cut")
                comp_stage = Path(tempfile.mkdtemp(prefix=".stage6b_comp_", dir=str(proj_dir)))
                owned_stage_dirs.append(comp_stage)
                comp.captions(comp_stage, plan)
                staged_speech, dry_ev = comp.build_batch_audio(
                    comp_stage, plan, reused_dry_voices=dry_seed, assets=stage_assets_map
                )
                staged_r = comp.compose_with_audio(comp_stage, paths, plan, staged_speech, "R_final.mp4")
                # Now that composition succeeded cleanly inside private staging dirs, publish to proj_dir!
                # R7 P1-09: Compute ALL hashes, durations, and provenance STRICTLY from the verified
                # exclusive staged originals — NEVER re-read shared destination paths after publish!
                staged_r_sha = _sha_file(staged_r)
                staged_speech_sha = _sha_file(staged_speech)
                # Publish to proj_dir and verify every published destination still points to our staged inode!
                published_pairs = [
                    (stage_dir / "f1.png", "f1.png"),
                    (stage_dir / "f2.png", "f2.png"),
                    (stage_dir / "f3.png", "f3.png"),
                    (stage_dir / "s1_1.mp4", "s1_1.mp4"),
                    (stage_dir / "s1_2.mp4", "s1_2.mp4"),
                    (stage_dir / "s2_3.mp4", "s2_3.mp4"),
                    (stage_dir / "s1_1_tail.jpg", "s1_1_tail.jpg"),
                    (stage_dir / "s1_2_tail.jpg", "s1_2_tail.jpg"),
                    (stage_dir / "s2_3_tail.jpg", "s2_3_tail.jpg"),
                    (stage_dir / "dry_voice_1.mp3", "dry_voice_1.mp3"),
                    (stage_dir / "dry_voice_2.mp3", "dry_voice_2.mp3"),
                    (stage_dir / "dry_voice_3.mp3", "dry_voice_3.mp3"),
                ]
                for src_p, dest_name in published_pairs:
                    _commit_staged(src_p, dest_name)
                if (comp_stage / "captions.srt").is_file():
                    _commit_staged(comp_stage / "captions.srt", "captions.srt")
                _commit_staged(staged_speech, "speech.wav")
                r_final = _commit_staged(staged_r, "R_final.mp4")
                # R8 P1-05: Verify BOTH inode AND SHA-256 right before commit (catches in-place writes too!).
                pre_err = _verify_published_integrity()
                if pre_err:
                    raise SystemExit(f"{pre_err}; aborting before DB commit without deleting foreign file.")
                r_sha = staged_r_sha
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
                        "seed_nonce": seed_nonce,
                        "seed_manifest": {f.relative_to(out_root).as_posix(): digest for f, _, digest in created_files},
                        "settled_cny": 0.27,
                        "unverified_cny": 0.0,
                        "released_cny": 0.0,
                        "billing_status": "settled",
                        "sequence": 1,
                        "final": {"asset_id": r_asset.id, "sha256": r_sha, "measured": plan["measured"]},
                        "dry_voices": list(dry_seed.values()),
                        "speech_sha256": staged_speech_sha,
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
                # R8 P1-05: Post-commit check catches concurrent os.replace() occurring inside commit()!
                post_err = _verify_published_integrity()
                if post_err:
                    await _compensate_invalid_seed()
                    raise SystemExit(f"{post_err}; refusing to adopt invalid media.")
                _cleanup_stage_dirs()
            except BaseException:
                # P1-07: Roll back the failed session first so uncommitted flushed rows cannot masquerade
                # as committed records on shared-connection backends; if commit truly succeeded with a lost
                # ack, rollback is a no-op and a fresh session still sees the committed WebProject/WebAssets.
                try:
                    await db.rollback()
                except Exception:
                    pass
                try:
                    async with sf() as check_db:
                        persisted = await check_db.get(WebProject, project_id)
                        refs = (await check_db.execute(select(WebAsset.rel_path).where(
                            WebAsset.rel_path.in_([fp.relative_to(out_root).as_posix() for fp, _, _ in created_files])
                        ))).scalars().all()
                        if persisted is None and not refs:
                            _rollback_unreferenced()
                finally:
                    _cleanup_stage_dirs()
                raise

        exp_out = await _ensure_experiment(br_r.id)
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
