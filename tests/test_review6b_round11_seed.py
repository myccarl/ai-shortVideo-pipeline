"""6b demo project identity and suspension between the paid and free writes."""
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from db.models import Experiment, ExperimentVariant, SceneBranch, WebAsset, WebProject, Workspace
from scripts import experiment_batch_demo as demo
from services.accounts import usage
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _rows(db, pid):
    counts = []
    for model in (Experiment, SceneBranch, ExperimentVariant, WebAsset):
        counts.append((await db.execute(
            select(func.count()).select_from(model).where(model.project_id == pid)
        )).scalar_one())
    return tuple(counts)


async def test_suspended_after_seed_commit_can_finish_once_when_reenabled(batch_env, monkeypatch):
    sf, pid = batch_env["sf"], "CUP11LOCK"
    cls = type(sf())
    commit = cls.commit
    seen = []

    async def suspend(db):
        await commit(db)
        if not seen and (batch_env["out_dir"] / pid / "R_final.mp4").is_file():
            async with sf() as writer:
                assert await writer.get(WebProject, pid)
                seen.append(await _rows(writer, pid))
                workspace = await writer.get(Workspace, "default")
                workspace.disabled = True
                workspace.monthly_budget_cny = await usage._spent(writer, "default")
                await commit(writer)

    with monkeypatch.context() as patch:
        patch.setattr(cls, "commit", suspend)
        with pytest.raises(SystemExit, match="disabled"):
            await demo.seed(pid)
    assert seen == [(0, 1, 0, 10)]
    with pytest.raises(SystemExit, match="disabled"):
        await demo.seed(pid)
    async with sf() as db:
        assert await _rows(db, pid) == seen[0]
        workspace = await db.get(Workspace, "default")
        assert workspace.disabled
        assert await usage._spent(db, "default") == workspace.monthly_budget_cny == Decimal("0.54")
        workspace.disabled = False
        await db.commit()
    resumed = await demo.seed(pid)
    assert resumed["reused"]
    assert (await demo.seed(pid))["experiment_id"] == resumed["experiment_id"]
    async with sf() as db:
        assert await _rows(db, pid) == (1, 4, 4, 10)
        assert await usage._spent(db, "default") == Decimal("0.54")


@pytest.mark.parametrize("stage", ["initial", "before_publish", "replay"])
async def test_project_directory_cannot_redirect_to_another_project(batch_env, monkeypatch, stage):
    pid, sf, out = "CUP11LINK", batch_env["sf"], batch_env["out_dir"]
    directory, sibling = out / pid, out / batch_env["project_id"]
    before = {p.name: p.read_bytes() for p in sibling.iterdir() if p.is_file()}
    if stage == "initial":
        directory.symlink_to(sibling, target_is_directory=True)
    elif stage == "replay":
        await demo.seed(pid)
        # Preserve *every* byte under another project. Content hashes alone cannot detect the move.
        other = sibling / "moved"
        directory.rename(other)
        directory.symlink_to(other, target_is_directory=True)
    else:
        sha = demo._sha_file

        def redirect(path):
            digest = sha(path)
            if path.name == "speech.wav" and not directory.is_symlink():
                directory.rename(out / "displaced")
                directory.symlink_to(sibling, target_is_directory=True)
            return digest

        monkeypatch.setattr(demo, "_sha_file", redirect)

    with pytest.raises(SystemExit, match="Unsafe demo project path|directory changed"):
        await demo.seed(pid)
    assert directory.is_symlink()
    assert {p.name: p.read_bytes() for p in sibling.iterdir() if p.is_file()} == before
    assert {p.name for p in sibling.iterdir() if p.is_dir()} == ({"moved"} if stage == "replay" else set())
    async with sf() as db:
        if stage == "replay":
            assert await _rows(db, pid) == (1, 4, 4, 10)
            assert await usage._spent(db, "default") == Decimal("0.54")
        else:
            assert await db.get(WebProject, pid) is None
            assert await _rows(db, pid) == (0, 0, 0, 0)
            assert await usage._spent(db, "default") == Decimal("0.27")


async def test_inner_bundle_symlink_is_not_a_valid_seed_namespace(batch_env):
    out, pid = batch_env["out_dir"], "CUP11NEST"
    directory = out / pid
    directory.mkdir()
    sentinel = directory / "f1.png"
    sentinel.write_bytes(b"operator")
    seeded = await demo.seed(pid)
    assert (await demo.seed(pid))["experiment_id"] == seeded["experiment_id"]
    bundle, = directory.glob("bundle_*")
    moved = out / batch_env["project_id"] / "other"
    bundle.rename(moved)
    bundle.symlink_to(moved, target_is_directory=True)
    with pytest.raises(SystemExit, match="Unsafe demo project path"):
        await demo.seed(pid)
    assert sentinel.read_bytes() == b"operator"
    assert (moved / "R_final.mp4").is_file()


async def test_distinct_project_ids_never_share_case_folded_output(batch_env):
    original, out = batch_env["project_id"], batch_env["out_dir"]
    pid = original.lower()
    assert original != pid
    before = set((out / original).iterdir())
    if (out / pid).exists():
        assert (out / pid).samefile(out / original)
        with pytest.raises(SystemExit, match="Unsafe demo project path"):
            await demo.seed(pid)
        async with batch_env["sf"]() as db:
            assert await db.get(WebProject, pid) is None
    else:
        # On case-sensitive hosts the two project namespaces are independent.
        result = await demo.seed(pid)
        assert result["project_id"] == pid and not (out / pid).samefile(out / original)
    assert set((out / original).iterdir()) == before
