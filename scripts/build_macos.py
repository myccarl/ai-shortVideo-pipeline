"""Build a standalone Apple silicon test DMG. See desktop/macos.md."""
from __future__ import annotations

import hashlib
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts.build_desktop import NAME, ROOT, build_pages, copy_code, make_icon
from scripts.build_macos_media import verify
from scripts.macos_media_sources import verify_sources

PYTHON_URL = ("https://github.com/astral-sh/python-build-standalone/releases/download/"
              "20261215/cpython-3.11.18%2B20261215-aarch64-apple-darwin-install_only.tar.gz")
PYTHON_SHA256 = "d9fcb9ccd4e3bc66bc775bdf595789bc5bd1a12716d2742a0f071e7f8502446f"
NOTO_URL = ("https://raw.githubusercontent.com/notofonts/noto-cjk/"
            "f8d157532fbfaeda587e826d4cd5b21a49186f7c/Sans/")
EXECUTABLE = "ShortVideoStudio"
MIN_OS = "15.0"
DMG = ROOT / "output" / "macos" / f"{EXECUTABLE}-arm64.dmg"


def fetch(url: str, target: Path, digest: str) -> None:
    print("Fetching", target.name, flush=True)
    subprocess.run(["curl", "-fsSL", "--retry", "2", "--connect-timeout", "15", "--max-time", "90",
                    url, "-o", target], check=True, timeout=300)
    if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
        raise RuntimeError(f"Checksum mismatch: {target.name}")


def runtime(resources: Path, temp: Path) -> None:
    archive = temp / "python.tar.gz"
    fetch(PYTHON_URL, archive, PYTHON_SHA256)
    subprocess.run(["tar", "xzf", archive, "-C", temp], check=True)
    folder = resources / "runtime"
    (temp / "python").rename(folder)
    python = folder / "bin" / "python3.11"
    subprocess.run([python, "-I", "-m", "pip", "install", "--disable-pip-version-check",
                    "--only-binary=:all:", "--no-compile", "--no-cache-dir",
                    "-r", ROOT / "desktop" / "requirements-macos.txt"], check=True)
    subprocess.run([python, "-I", "-m", "pip", "check"], check=True)
    # The studio starts through its own launcher, never through a pip entry point.
    for file in (folder / "bin").iterdir():
        if file.name != python.name and (file.is_file() or file.is_symlink()):
            file.unlink()
    for cache in list(folder.rglob("__pycache__")):
        shutil.rmtree(cache)


def build_app(app: Path, temp: Path) -> None:
    contents = app / "Contents"
    resources = contents / "Resources"
    macos = contents / "MacOS"
    macos.mkdir(parents=True)
    resources.mkdir()
    version = os.environ.get("GITHUB_RUN_NUMBER", "1")
    (contents / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleName": NAME, "CFBundleDisplayName": NAME, "CFBundleExecutable": EXECUTABLE,
        "CFBundleIdentifier": "io.github.myccarl.ShortVideoStudio",
        "CFBundleInfoDictionaryVersion": "6.0", "CFBundlePackageType": "APPL",
        "CFBundleIconFile": "Studio.icns", "CFBundleVersion": version,
        "CFBundleShortVersionString": f"0.1.{version}", "LSMinimumSystemVersion": MIN_OS,
        "LSUIElement": True, "NSHighResolutionCapable": True,
    }))
    make_icon(resources / "Studio.icns")
    print("Compiling menu bar launcher", flush=True)
    subprocess.run(["xcrun", "swiftc", "-O", "-target", f"arm64-apple-macosx{MIN_OS}",
                    ROOT / "desktop" / "launcher_macos.swift", "-o", macos / EXECUTABLE], check=True)
    runtime(resources, temp)
    print("Building desktop web assets", flush=True)
    copy_code(resources / "app")
    assets = resources / "app/assets"
    fonts = assets / "fonts"
    fonts.mkdir()
    fetch(NOTO_URL + "OTF/SimplifiedChinese/NotoSansCJKsc-Bold.otf", fonts / "NotoSansCJKsc-Bold.otf",
          "b5f0d1a190a7f9b43c310a8850630af12553df32c4c050543f9059732d9b4c0a")
    fetch(NOTO_URL + "LICENSE", assets / "NotoSansCJK-LICENSE.txt",
          "6a73f9541c2de74158c0e7cf6b0a58ef774f5a780bf191f2d7ec9cc53efe2bf2")
    build_pages(resources / "app" / "web")
    shutil.copytree(ROOT / "output" / "media-arm64", resources / "bin")
    verify(resources / "bin")
    # Ad-hoc test signature only. No Developer ID or notarization in this workflow.
    print("Signing and verifying test app", flush=True)
    subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)
    subprocess.run(["codesign", "--verify", "--strict", app], check=True)


def main() -> None:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        sys.exit("Build the DMG on an Apple silicon Mac.")
    DMG.parent.mkdir(parents=True, exist_ok=True)
    sources = verify_sources(ROOT / "output" / "media-arm64")
    shutil.make_archive(str(DMG.parent / "Media-Sources"), "zip", sources)
    with tempfile.TemporaryDirectory(dir=DMG.parent) as work:
        temp = Path(work)
        stage = temp / "disk"
        build_app(stage / f"{NAME}.app", temp)
        (stage / "Applications").symlink_to("/Applications")
        shutil.copyfile(ROOT / "desktop" / "macos.md", stage / "使用说明.txt")
        shutil.copyfile(ROOT / "desktop" / "macos.md", DMG.parent / "README.txt")
        image = temp / DMG.name
        print("Creating compressed disk image", flush=True)
        subprocess.run(["hdiutil", "create", "-srcfolder", stage, "-volname", NAME,
                        "-format", "UDZO", "-fs", "HFS+", image], check=True, timeout=300)
        image.replace(DMG)
    with DMG.open("rb") as file:
        checksum = hashlib.file_digest(file, "sha256").hexdigest()
    print(f"{checksum}  {DMG.name}")
    DMG.with_suffix(".sha256").write_text(f"{checksum}  {DMG.name}\n", encoding="ascii")


if __name__ == "__main__":
    main()
