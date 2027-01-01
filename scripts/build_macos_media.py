"""Build and relocate the two media tools for Apple silicon. Run on a Mac."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts.build_desktop import FFMPEG_NEEDS
from scripts.macos_media_sources import collect, verify_sources

SOURCE = "https://ffmpeg.org/releases/ffmpeg-8.1.4.tar.xz"
SHA256 = "8155bdaf6640bfcec206d543a152832d1737a225eb64edf7d9e4f912f0f04bac"
LIBS = ["x264", "lame", "freetype", "harfbuzz", "fribidi", "libass"]


def output(*cmd: str | Path) -> str:
    return subprocess.check_output(cmd, text=True).strip()


def dependencies(file: Path) -> list[str]:
    lines = output("otool", "-L", file).splitlines()
    # The first entry of a dylib is its own install name.
    return [line.strip().split(" (compatibility version")[0]
            for line in lines[2 if file.suffix == ".dylib" else 1:]
            if not line.strip().startswith(("/usr/lib/", "/System/Library/"))]


def bundle(source: Path, dest: Path) -> dict[str, Path]:
    """Keep Homebrew libraries beside the tools, not tied to the build machine."""
    pending = [source / "ffmpeg", source / "ffprobe"]
    copied: dict[str, Path] = {}
    while pending:
        src = pending.pop()
        if src.name in copied:
            if src.resolve() != copied[src.name]:
                raise RuntimeError(f"Conflicting library: {src}")
            continue
        copied[src.name] = src.resolve()
        dst = dest / src.name
        shutil.copyfile(src, dst)
        dst.chmod(0o755)
        changes = ["-id", f"@loader_path/{src.name}"] if src.suffix == ".dylib" else []
        for old in dependencies(src):
            dep = Path(old.replace("@loader_path/", str(src.resolve().parent) + "/"))
            if old.startswith("@rpath/"):
                dep = Path(output("brew", "--prefix")) / "lib" / dep.name
            if not dep.is_absolute() or not dep.is_file():
                raise RuntimeError(f"Unresolved dependency of {src}: {old}")
            pending.append(dep)
            changes.extend(["-change", old, f"@loader_path/{dep.name}"])
        if changes:
            subprocess.run(["install_name_tool", *changes, dst], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", dst], check=True)
        for dep in dependencies(dst):
            if not dep.startswith("@loader_path/"):
                raise RuntimeError(f"External dependency of {dst}: {dep}")
    return copied


def verify(dest: Path) -> None:
    for name in ("ffmpeg", "ffprobe"):
        tool = dest / name
        subprocess.run(["lipo", tool, "-verify_arch", "arm64"], check=True)
        if "--enable-nonfree" in output(tool, "-version"):
            raise RuntimeError("Cannot ship nonfree tools")
    for flag, required in FFMPEG_NEEDS.items():
        lines = output(dest / "ffmpeg", "-hide_banner", "-" + flag).splitlines()
        available = {line.split()[1] for line in lines if len(line.split()) > 2}
        if missing := required - available:
            raise RuntimeError(f"Missing FFmpeg {flag}: {missing}")


def build(dest: Path) -> None:
    subprocess.run(["brew", "install", "pkgconf", *LIBS], check=True)
    brew = output("brew", "--prefix")
    with tempfile.TemporaryDirectory() as temp:
        src = Path(temp)
        archive = src / "ffmpeg.tar.xz"
        subprocess.run(["curl", "-fsSL", "--retry", "3", SOURCE, "-o", archive], check=True)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
            raise RuntimeError("FFmpeg source checksum mismatch")
        subprocess.run(["tar", "xf", archive, "--strip-components=1"], cwd=src, check=True)
        subprocess.run([
            "./configure", "--disable-autodetect", "--disable-doc", "--disable-ffplay",
            "--disable-debug", "--disable-network", "--enable-gpl", "--enable-version3",
            "--enable-libx264", "--enable-libmp3lame", "--enable-libass", "--enable-zlib",
            "--enable-libfreetype", "--enable-libharfbuzz", "--enable-libfribidi",
            "--extra-cflags=-I" + brew + "/include",
            "--extra-ldflags=-L" + brew + "/lib -Wl,-headerpad_max_install_names",
        ], cwd=src, check=True)
        subprocess.run(["make", "-s", "-j", str(os.cpu_count() or 2), "ffmpeg", "ffprobe"],
                       cwd=src, check=True)
        dest.mkdir(parents=True)
        copied = bundle(src, dest)
        verify(dest)
        shutil.copyfile(src / "COPYING.GPLv3", dest / "FFmpeg-GPLv3.txt")
        (dest / "FFmpeg-build.txt").write_text(
            f"{SOURCE}\nSHA256: {SHA256}\n{output(dest / 'ffmpeg', '-version')}\n"
            + output("brew", "list", "--versions", *LIBS) + "\n", encoding="utf-8")
        collect(dest, Path(output("brew", "--cellar")).resolve(), copied, archive, SOURCE)
        verify_sources(dest)


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve())
