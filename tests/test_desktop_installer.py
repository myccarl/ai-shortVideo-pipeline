"""Compile the real Windows setup with a tiny inert payload. No registry or shortcuts."""
from __future__ import annotations

import subprocess
import sys
import uuid

import pytest

from scripts import build_desktop as build


def test_desktop_build_does_not_inherit_web_target_or_demo(monkeypatch, tmp_path):
    for key in ("VITE_BACKEND_BASE", "VITE_BASE", "VITE_DEMO", "VITE_USE_MOCK"):
        monkeypatch.setenv(key, "1")
    calls = []
    monkeypatch.setattr(build.subprocess, "run", lambda *args, **kwargs: calls.append(kwargs))
    build.build_pages(tmp_path)
    env = calls[0]["env"]
    assert env["VITE_DESKTOP"] == "1"
    assert env["VITE_BACKEND_BASE"] == "" and env["VITE_BASE"] == "/"
    assert env["VITE_DEMO"] == "0" and env["VITE_USE_MOCK"] == "false"


def test_failed_build_leaves_sibling_and_last_build_alone(monkeypatch, tmp_path):
    sibling = tmp_path / (build.NAME + ".building")
    sibling.mkdir()
    (sibling / "keep").write_text("personal")
    previous = tmp_path / build.NAME / "app/desktop/main.py"
    previous.parent.mkdir(parents=True)
    previous.write_text("last build")
    monkeypatch.setattr(sys, "argv", ["build_desktop.py", "--out", str(tmp_path), "--ffmpeg", str(tmp_path)])

    def fail(folder, ffmpeg):
        folder.mkdir()
        raise RuntimeError("incomplete")

    monkeypatch.setattr(build, "build_folder", fail)
    with pytest.raises(RuntimeError, match="incomplete"):
        build.main()
    assert (sibling / "keep").read_text() == "personal"
    assert previous.read_text() == "last build"
    assert not list(tmp_path.glob("sv-build-*"))


@pytest.fixture(scope="module")
def installer(tmp_path_factory):
    if sys.platform != "win32":
        pytest.skip("requires the Windows .NET Framework compiler")
    root = tmp_path_factory.mktemp("setup")
    source = root / "payload"
    stub = root / "stub.exe"
    icon = root / "icon.ico"
    build.make_icon(icon)
    build.compile_exe("setup.cs", stub, icon, "System.IO.Compression", "System.IO.Compression.FileSystem")
    for name in ("app/desktop/main.py", "runtime/python.exe", "bin/ffmpeg.exe", build.NAME + ".exe"):
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("new")
    exe = root / "setup.exe"
    build.pack_setup(stub, source, exe)

    def run(target, expected=0):
        assert target.resolve().is_relative_to(root.resolve().parent) and target.name == "Studio"
        result = subprocess.run([str(exe), "/quiet", f"/dir={target}"], timeout=30, cwd=root)
        assert result.returncode == expected

    return run


def test_install_and_update_preserve_neighbors_and_personal_files(installer, tmp_path):
    target = tmp_path / "Studio"
    for suffix in (".new", ".old"):
        sibling = target.with_suffix(suffix)
        sibling.mkdir()
        (sibling / "keep").write_text(suffix)
    installer(target)
    (target / "work").mkdir()
    (target / "work" / "film.mp4").write_text("film")
    (target / "notes.txt").write_text("notes")
    (target / "app/desktop/main.py").write_text("old")
    installer(target)
    for suffix in (".new", ".old"):
        assert (target.with_suffix(suffix) / "keep").read_text() == suffix
    assert (target / "app/desktop/main.py").read_text() == "new"
    assert (target / "work/film.mp4").read_text() == "film"
    assert (target / "notes.txt").read_text() == "notes"
    assert not list(target.glob(".sv-update-*"))


@pytest.mark.parametrize("switched", [False, True])
def test_interrupted_update_recovers_before_reinstall(installer, tmp_path, switched):
    target = tmp_path / "Studio"
    installer(target)
    (target / "notes.txt").write_text("notes")
    work = target / (".sv-update-" + uuid.uuid4().hex)
    (work / "previous").mkdir(parents=True)
    (work / "next/app/desktop").mkdir(parents=True)
    (work / "next/app/desktop/main.py").write_text("partially installed")
    (target / "app/desktop/main.py").write_text("old")
    (target / "app").rename(work / "previous/app")
    if switched:
        (work / "next/app").rename(target / "app")
    (work / "pending").write_text("SVSETUP1:" + work.name)
    installer(target)
    assert not work.exists()
    assert (target / "app/desktop/main.py").read_text() == "new"
    assert (target / "notes.txt").read_text() == "notes"


def test_foreign_target_is_not_replaced(installer, tmp_path):
    target = tmp_path / "Studio"
    target.mkdir()
    (target / "keep").write_text("my files")
    installer(target, expected=1)
    assert (target / "keep").read_text() == "my files"
    assert not (target / "app").exists()


def test_similar_name_without_matching_receipt_is_not_ours(installer, tmp_path):
    target = tmp_path / "Studio"
    installer(target)
    folder = target / (".sv-update-" + uuid.uuid4().hex)
    folder.mkdir()
    (folder / "pending").write_text("something else")
    installer(target)
    assert (folder / "pending").read_text() == "something else"


def test_locked_launcher_rolls_back_and_can_retry(installer, tmp_path):
    target = tmp_path / "Studio"
    installer(target)
    paths = [target / name for name in ("app/desktop/main.py", "bin/ffmpeg.exe", "runtime/python.exe")]
    for path in paths:
        path.write_text("old")
    # The launcher is the last entry to be replaced, after three successful swaps.
    with (target / (build.NAME + ".exe")).open("rb"):
        installer(target, expected=1)
    assert all(path.read_text() == "old" for path in paths)
    assert not list(target.glob(".sv-update-*"))
    installer(target)
    assert all(path.read_text() == "new" for path in paths)
