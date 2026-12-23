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
from sqlalchemy import or_, select

FORBIDDEN_DB_NAMES = frozenset({"myaivideos", "postgres", "template0", "template1"})
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,16}$")

BASELINE_COST = Decimal("0.27")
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


def _check_seed_path(path: Path, proj_dir: Path) -> None:
    """The seed namespace is the named project, never a resolved alias of it."""
    if (not path.is_relative_to(proj_dir) or ".." in path.parts
            or proj_dir.is_symlink() or path.is_symlink() or path.resolve() != path):
        raise SystemExit(f"Unsafe demo project path: {path}")
    # On a case-insensitive volume, two distinct database IDs can also alias
    # a directory without using any symlinks. Check the on-disk spelling.
    if path == proj_dir and path.exists() and path.name not in os.listdir(path.parent):
        raise SystemExit(f"Unsafe demo project path: {path}")


def _verify_original_inputs(project_id, out_root, proj_dir, assets, shots, outcome, *, incomplete):
    """Check the exact baseline paths and receipts, including pre-manifest completed demos."""
    final = outcome.get("final") or {}
    final_row = assets.get(_det_id(project_id, "RFINAL"))
    if not final_row or final.get("asset_id") != final_row.id:
        raise SystemExit("Baseline final asset changed.")
    folder = Path(final_row.rel_path).parent
    if folder.is_absolute() or ".." in folder.parts:
        raise SystemExit("Baseline folder is outside the demo project.")
    _check_seed_path(out_root / folder, proj_dir)

    expected = {}

    def register(name, asset_id, receipt):
        row = assets.get(asset_id)
        if (not row or row.rel_path != (folder / name).as_posix()
                or receipt.get("asset_id") != asset_id or not receipt.get("sha256")):
            raise SystemExit(f"Baseline asset or receipt changed: {name}")
        expected[name] = receipt["sha256"]

    register("R_final.mp4", final_row.id, final)
    expected["speech.wav"] = outcome.get("speech_sha256")
    voices = {item["shot_id"]: item for item in outcome["dry_voices"]}
    for i, stem in enumerate(("s1_1", "s1_2", "s2_3"), start=1):
        sid = _det_id(project_id, f"shot{i}").lower()
        shot = shots.get(sid) or {}
        take = (shot.get("takes") or {}).get(shot.get("selected")) or {}
        media = take.get("media") or {}
        register(f"{stem}.mp4", _det_id(project_id, f"V{i}"), media)
        expected[f"{stem}_tail.jpg"] = media.get("tail")
        frame = (take.get("used_source") or {}).get("frame") or {}
        register(f"f{i}.png", _det_id(project_id, f"F{i}"), frame)
        if ((shot.get("source") or {}).get("frame") != frame["asset_id"]
                or (shot.get("frames") or {}).get(frame["asset_id"]) != frame):
            raise SystemExit(f"Baseline frame binding changed: {sid}")
        register(f"dry_voice_{i}.mp3", _det_id(project_id, f"DV{i}"), voices.get(sid, {}))

    # R9 seeds always have a manifest. Older, completed seeds retain the hashes
    # of all inputs in their original revision and compose order.
    if incomplete or "seed_nonce" in outcome or "seed_manifest" in outcome:
        manifest = outcome.get("seed_manifest")
        if not isinstance(manifest, dict):
            raise SystemExit("Missing seed manifest.")
        if (out_root / folder / "captions.srt").exists():
            expected["captions.srt"] = manifest.get((folder / "captions.srt").as_posix())
        if manifest != {(folder / name).as_posix(): digest for name, digest in expected.items()}:
            raise SystemExit("Seed manifest does not cover the original baseline.")
    for name, digest in expected.items():
        path = out_root / folder / name
        if (not digest or path.is_symlink() or not path.resolve().is_relative_to(proj_dir)
                or not path.is_file() or _sha_file(path) != digest):
            raise SystemExit(f"Seed file missing or changed: {name}")


async def seed(project_id: str) -> dict:
    _, out_root, ws = _validate_env(project_id)
    from config.settings import get_settings
    from db import connection
    from db.models import SceneBranch, SceneBranchEvent, SceneOrder, SceneRevision, UsageCharge, WebAsset, WebProject, Workspace
    from layers.L3_visual.scene_contract import fingerprint
    from services.accounts import context, usage
    from services.generation import experiments as exp_mod, graph, scene_budget as budget, scene_composition as comp, scene_graph as sg
    from services.generation.fakes import _synthesize_speech_like_tts

    cfg = get_settings()
    for attr in ("scene_graph_workspaces", "scene_studio_workspaces", "scene_render_workspaces", "experiment_workspaces"):
        allowed = {x.strip() for x in getattr(cfg, attr, "").split(",") if x.strip()}
        if ws not in allowed:
            raise SystemExit(f"Workspace {ws!r} must be enabled in {attr.upper()}.")

    proj_dir = out_root / project_id
    _check_seed_path(proj_dir, proj_dir)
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
            # Both fresh and recovered seeds have already paid for R. Serialize
            # only this free write with suspension, without reserving R again.
            async with sf() as guard:
                ws_row = (await guard.execute(
                    select(Workspace).where(Workspace.id == ws).with_for_update(read=True)
                )).scalar_one_or_none()
                if ws_row is None or ws_row.disabled:
                    raise SystemExit(f"Workspace {ws!r} is missing or disabled.")
                _check_seed_path(proj_dir, proj_dir)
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
                seed_order = await db.get(SceneOrder, order_id)
                if not seed_order or (seed_order.workspace_id, seed_order.project_id, seed_order.branch_id,
                                      seed_order.request_id, seed_order.status) != (
                        ws, project_id, r_br.id, f"seed6b-{project_id}-comp", "completed"):
                    raise SystemExit("No verifiable demo baseline order.")
                if (seed_order.outcome or {}).get("seed_interrupted"):
                    raise SystemExit("Interrupted seed contains concurrent changes. Preserve it for manual review.")
                final = (seed_order.outcome or {}).get("final") or {}
                if incomplete:
                    if exps or len(brs) != 1:
                        raise SystemExit("Existing project has unrelated experiments or branches.")
                    charges = (await db.execute(select(UsageCharge).filter_by(
                        workspace_id=ws, kind="scene_mock", ref_id=order_id, user_id="demo6b",
                    ))).scalars().all()
                    if len(charges) != 1 or charges[0].amount_cny != BASELINE_COST or charges[0].status != "settled":
                        raise SystemExit("Cannot verify original baseline charge.")
                    exp0 = SimpleNamespace(final_asset_id=_det_id(project_id, "RFINAL"), final_sha256=final.get("sha256"))
                    if not exp0.final_sha256:
                        raise SystemExit("Incomplete seed has no baseline fingerprint.")
                if (not exp0.final_asset_id or exp0.final_asset_id != final.get("asset_id")
                        or exp0.final_sha256 != final.get("sha256")):
                    raise SystemExit(f"Existing project {project_id!r} experiment missing baseline final_asset_id.")
                assets_rows = {
                    a.id: a for a in (await db.execute(select(WebAsset).filter_by(project_id=project_id))).scalars().all()
                }
                r_asset_row = assets_rows.get(exp0.final_asset_id)
                if not r_asset_row:
                    raise SystemExit(f"Existing project {project_id!r} baseline R asset row missing.")
                r_fp = out_root / r_asset_row.rel_path
                _check_seed_path(r_fp, proj_dir)
                if not r_fp.is_file():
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
                if (
                    r_rev.actor != "demo6b" or r_rev.request_id != f"seed6b-{project_id}-r1"
                    or (r_doc.get("final") or {}).get("asset_id") != exp0.final_asset_id
                    or (r_doc.get("final") or {}).get("sha256") != exp0.final_sha256
                    or (incomplete and len(assets_rows) != 10)
                ):
                    raise SystemExit("Baseline ownership or media references changed.")
                r_shots = r_doc.get("shots") or {}
                if len(r_shots) < 3:
                    raise SystemExit(f"Existing project {project_id!r} baseline missing 3 shots.")
                r_voice_id = str(r_doc.get("voice") or "")
                dv_list = (seed_order.outcome or {}).get("dry_voices") or []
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
                    dv_fp = out_root / dv_row.rel_path
                    _check_seed_path(dv_fp, proj_dir)
                    if not dv_fp.is_file() or _sha_file(dv_fp) != dv_sha:
                        raise SystemExit(f"Existing project {project_id!r} dry voice file missing or SHA-256 mismatch: {dv_fp}")
                    matched_shots.add(sid)
                if matched_shots != set(r_shots.keys()):
                    raise SystemExit(f"Existing project {project_id!r} incomplete dry voices ({len(matched_shots)}/{len(r_shots)} shots).")
                _verify_original_inputs(
                    project_id, out_root, proj_dir, assets_rows, r_shots, seed_order.outcome, incomplete=incomplete
                )
                branch_id = r_br.id
                if incomplete:
                    await db.rollback()
                    experiment_id = (await _ensure_experiment(branch_id))["id"]
                else:
                    experiment_id = exp0.id
                return {
                    "ok": True, "reused": True, "project_id": project_id, "branch_r": branch_id,
                    "experiment_id": experiment_id, "r_final_path": str(r_fp),
                    "r_final_asset_id": exp0.final_asset_id, "r_final_sha256": exp0.final_sha256,
                }

            async def _check_workspace(*, lock: bool) -> None:
                stmt = select(Workspace).where(Workspace.id == ws)
                if lock:
                    stmt = stmt.with_for_update().execution_options(populate_existing=True)
                workspace = (await db.execute(stmt)).scalar_one_or_none()
                if workspace is None:
                    if not lock:
                        return
                    workspace = Workspace(id=ws, name=f"Workspace {ws}", monthly_budget_cny=Decimal("500.00"))
                    db.add(workspace)
                    await db.flush()
                if workspace.disabled:
                    raise SystemExit(f"Workspace {ws!r} is disabled.")
                if lock:
                    try:
                        await usage.require_projected_risk(db, ws)
                    except usage.QuotaExceeded as exc:
                        raise SystemExit(str(exc)) from exc
                cap = workspace.monthly_budget_cny
                if cap is not None and (not cap.is_finite() or await usage._spent(db, ws) + BASELINE_COST > cap):
                    raise SystemExit(f"Workspace {ws!r} has insufficient monthly budget.")

            # Fast refusal before touching the output directory. Do not hold a
            # workspace lock over FFmpeg. Admission is repeated before publishing.
            await _check_workspace(lock=False)
            await db.rollback()
            publish_dir = proj_dir
            using_bundle_subdir = False
            publishing = False
            proj_dir_existed_before = proj_dir.exists()
            proj_dir.mkdir(parents=True, exist_ok=True)
            _check_seed_path(proj_dir, proj_dir)
            seed_directory = proj_dir.lstat()

            def _same_directory() -> bool:
                try:
                    return os.path.samestat(seed_directory, proj_dir.lstat()) and publish_dir.resolve() == publish_dir
                except (OSError, RuntimeError):
                    return False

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
                if not _same_directory():
                    return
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
                if not _same_directory():
                    return
                if publishing and not using_bundle_subdir and not referenced_rel_paths:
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
                if not _same_directory():
                    raise SystemExit("Demo output directory changed before publication.")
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
                if not _same_directory():
                    return "Demo output directory changed during publication"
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

            async def _seed_state(session):
                # Compare the actual database values (including JSON, server defaults,
                # timestamps and primary keys), not a count or a caller-supplied tag.
                branch_id = _det_id(project_id, "BRR")
                tables = (
                    (WebProject, WebProject.id == project_id, 1),
                    (SceneBranch, SceneBranch.project_id == project_id, 1),
                    (SceneOrder, SceneOrder.branch_id == branch_id, 1),
                    (SceneRevision, SceneRevision.branch_id == branch_id, 1),
                    (SceneBranchEvent, SceneBranchEvent.branch_id == branch_id, 1),
                    (WebAsset, WebAsset.project_id == project_id, 10),
                    (UsageCharge, (UsageCharge.workspace_id == ws) & (UsageCharge.kind == "scene_mock")
                     & (UsageCharge.ref_id == order_id), 1),
                )
                snapshot = []
                for model, where, expected in tables:
                    table = model.__table__
                    stmt = select(table).where(where).order_by(*table.primary_key.columns).with_for_update()
                    rows = (await session.execute(stmt)).all()
                    if len(rows) != expected:
                        return None
                    snapshot.extend(tuple(row) for row in rows)
                return snapshot

            async def _compensate_invalid_seed(before) -> None:
                """Never cascade a delete into another writer's work."""
                async with sf() as reader:
                    await reader.execute(select(Workspace.id).where(Workspace.id == ws).with_for_update())
                    unchanged = before is not None and await _seed_state(reader) == before
                    # The parent rows are locked. Check other inbound references,
                    # including operator events, graph nodes and experiments.
                    owned = {m.__table__ for m in (
                        WebProject, WebAsset, SceneBranch, SceneRevision, SceneBranchEvent, SceneOrder
                    )}
                    targets = {"web_projects.id": project_id, "scene_branches.id": _det_id(project_id, "BRR"),
                               "scene_orders.id": order_id}
                    other = []
                    for table in WebProject.metadata.tables.values():
                        if table in owned:
                            continue
                        predicates = [fk.parent == targets[fk.target_fullname] for fk in table.foreign_keys
                                      if fk.target_fullname in targets]
                        if "workspace_id" in table.c and "project_id" in table.c:
                            # Some business evidence (e.g. cost records) has no FK.
                            predicates.append((table.c.workspace_id == ws) & (table.c.project_id == project_id))
                        if predicates:
                            other.append(select(1).select_from(table).where(or_(*predicates)).exists())
                    order = (await reader.execute(select(SceneOrder).filter_by(
                        id=order_id, workspace_id=ws, project_id=project_id,
                    ).with_for_update())).scalar_one_or_none()
                    if not order or (order.outcome or {}).get("seed_nonce") != seed_nonce:
                        return
                    if not unchanged or (await reader.execute(select(or_(*other)))).scalar_one():
                        # Never change the project or another writer's event. Flag only
                        # this invocation's order so a rerun cannot complete it silently.
                        order.outcome = {"seed_interrupted": "publication_conflict", **order.outcome}
                        await reader.commit()
                        return
                    await reader.delete(await reader.get(UsageCharge, charge.id))
                    await reader.delete(await reader.get(WebProject, project_id))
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
                stage_assets_map: dict[str, SimpleNamespace] = {}
                for key, path, kind, mime in asset_specs:
                    aid = _det_id(project_id, key)
                    stage_rel = path.resolve().relative_to(out_root).as_posix()
                    stage_assets_map[aid] = SimpleNamespace(
                        id=aid, rel_path=stage_rel, kind=kind, title=path.name, mime_type=mime
                    )

                def _take_obj(v_key: str, tail_sha: str, f_key: str, visual: str) -> dict:
                    v_path = {"V1": v1, "V2": v2, "V3": v3}[v_key]
                    f_path = {"F1": f1, "F2": f2, "F3": f3}[f_key]
                    aid = _det_id(project_id, v_key)
                    fid = _det_id(project_id, f_key)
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
                            "source": {"frame": _det_id(project_id, "F1")},
                            "frames": {_det_id(project_id, "F1"): {"asset_id": _det_id(project_id, "F1"), "sha256": _sha_file(f1)}},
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
                            "source": {"frame": _det_id(project_id, "F2")},
                            "frames": {_det_id(project_id, "F2"): {"asset_id": _det_id(project_id, "F2"), "sha256": _sha_file(f2)}},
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
                            "source": {"frame": _det_id(project_id, "F3")},
                            "frames": {_det_id(project_id, "F3"): {"asset_id": _det_id(project_id, "F3"), "sha256": _sha_file(f3)}},
                            **_take_obj("V3", t3, "F3", "手冲完成杯面特写，独立收尾"),
                        },
                    },
                    "cut": {},
                    "final": None,
                }

                # Compose real 12s baseline R MP4 (no BGM, reusing the 3 dry voice MP3s!)
                dry_seed = {}
                for k, dv_key, path, txt in (
                    (k1, "DV1", a1, SHOT1_NARRATION),
                    (k2, "DV2", a2, SHOT2_NARRATION),
                    (k3, "DV3", a3, SHOT3_NARRATION),
                ):
                    dry_seed[k] = {
                        "shot_id": k,
                        "asset_id": _det_id(project_id, dv_key),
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
                await _check_workspace(lock=True)
                # Hold the workspace row through the baseline order and its charge.
                if await db.get(WebProject, project_id) is not None:
                    raise SystemExit(f"Project {project_id!r} was concurrently created.")
                db.add(WebProject(
                    id=project_id,
                    workspace_id=ws,
                    conversation_id=f"conv-{project_id}",
                    title="蓝色手冲杯 12 秒（6b 主案例）",
                    status="storyboard_ready",
                ))
                await db.flush()

                if not _same_directory():
                    raise SystemExit("Demo output directory changed before publication.")
                if any((proj_dir / name).exists() for name in expected_names) or any(proj_dir.glob(".aborted6b_*")):
                    publish_dir = Path(tempfile.mkdtemp(prefix="bundle_", dir=str(proj_dir)))
                    using_bundle_subdir = True
                for asset in stage_assets_map.values():
                    db.add(WebAsset(
                        id=asset.id, project_id=project_id, kind=asset.kind, title=asset.title, mime_type=asset.mime_type,
                        rel_path=(publish_dir / asset.title).relative_to(out_root).as_posix(),
                    ))
                await db.flush()
                publishing = True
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
                    rel_path=r_final.relative_to(out_root).as_posix(),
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
                charge = UsageCharge(
                    workspace_id=ws,
                    kind="scene_mock",
                    ref_id=ord_id,
                    title="R 基线合成（模拟）",
                    amount_cny=BASELINE_COST,
                    status="settled",
                    user_id="demo6b",
                    created_at=now,
                    updated_at=now,
                )
                db.add(charge)
                await db.flush()
                seed_state = await _seed_state(db)
                if seed_state is None:
                    raise SystemExit("Ambiguous baseline records, refusing to publish.")
                await db.commit()
                # R8 P1-05: Post-commit check catches concurrent os.replace() occurring inside commit()!
                post_err = _verify_published_integrity()
                if post_err:
                    await _compensate_invalid_seed(seed_state)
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
