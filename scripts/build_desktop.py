"""Build the Windows desktop app: a folder that runs without Python, Node or Docker, and one
setup file that installs it. Hand out only the setup file.

    python scripts/build_desktop.py [--out output/desktop] [--ffmpeg <folder with ffmpeg.exe>]

Run it on Windows with the project's own Python (64-bit, requirements.txt installed) after
`npm ci` in sl-vue. Nothing is downloaded: Python, its packages and FFmpeg are copied from
this computer, and the double-click file is compiled with the C# compiler that is part of Windows.

FFmpeg decides most of the size. Give --ffmpeg the bin folder of an unpacked "essentials" build
(https://github.com/GyanD/codexffmpeg/releases): less than half of a "full" one.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "短视频工作台"
CODE = ["api", "config", "core", "db", "desktop", "integrations", "layers", "pipeline", "services", "assets/bgm", "LICENSE"]
# What the product video part imports; their own requirements follow.
PACKAGES = ["fastapi", "uvicorn", "httpx", "openai", "zhipuai", "python-dotenv", "pydantic", "pydantic-settings",
            "pyyaml", "pyjwt", "sqlalchemy", "greenlet", "pillow", "numpy", "scipy", "websockets", "filelock"]
FFMPEG_NEEDS = {
    "encoders": {"libx264", "aac", "libmp3lame", "pcm_s16le"},
    "decoders": {"h264", "hevc", "aac", "mp3", "png", "mjpeg"},
    "filters": {"ass", "drawtext", "overlay", "zoompan", "xfade", "acrossfade", "tpad", "loudnorm", "sidechaincompress",
                "amix", "adelay", "atempo", "boxblur", "noise", "eq", "concat"},
}
SKIP_LIB = {"site-packages", "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "__pycache__"}


def closure(names: list[str]) -> list[metadata.Distribution]:
    from packaging.requirements import Requirement

    seen: dict[str, metadata.Distribution] = {}
    todo = list(names)
    while todo:
        name = re.sub(r"[-_.]+", "-", todo.pop()).lower()
        if name in seen:
            continue
        seen[name] = dist = metadata.distribution(name)
        for line in dist.requires or []:
            req = Requirement(line)
            if req.marker is None or req.marker.evaluate({"extra": ""}):
                todo.append(req.name)
    return list(seen.values())


def copy_packages(target: Path) -> None:
    for dist in closure(PACKAGES):
        for item in dist.files or []:
            if ".." in item.parts or "__pycache__" in item.parts or {"tests", "test"} & set(item.parts[1:-1]):
                continue
            source = Path(dist.locate_file(item))
            if source.is_file():
                out = target / item
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, out)


def copy_python(target: Path) -> None:
    base = Path(sys.base_prefix)
    target.mkdir(parents=True)
    for pattern in ("python.exe", "python3*.dll", "vcruntime*.dll", "LICENSE.txt"):
        for file in base.glob(pattern):
            shutil.copy2(file, target)
    shutil.copytree(base / "DLLs", target / "DLLs", ignore=shutil.ignore_patterns("_test*", "tcl*", "tk*", "_tkinter*", "*.pdb"))
    shutil.copytree(base / "Lib", target / "Lib", ignore=lambda folder, names: [
        n for n in names if n in (SKIP_LIB if Path(folder) == base / "Lib" else {"__pycache__"})])


def copy_code(target: Path) -> None:
    """Only files known to git, so keys and local files can never slip in."""
    def listed(*flags: str) -> str:
        return subprocess.run(["git", "ls-files", "-z", *flags, "--", *CODE], cwd=ROOT, capture_output=True,
                              check=True).stdout.decode()

    if new := listed("--others", "--exclude-standard").strip("\0"):
        sys.exit("这些新文件还没 git add，不会进包：" + new.replace("\0", "、"))
    for name in listed().split("\0"):
        if not name or name.startswith("config/character_refs/"):
            continue
        out = target / name
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, out)


def build_pages(target: Path) -> None:
    env = dict(os.environ, VITE_DESKTOP="1", VITE_BASE="/", VITE_BACKEND_BASE="",
               VITE_DEMO="0", VITE_USE_MOCK="false")
    subprocess.run(["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(target), "--emptyOutDir",
                    "--logLevel", "warn"], cwd=ROOT / "sl-vue", env=env, check=True)
    shutil.rmtree(target / "demo-data", ignore_errors=True)  # only the online demo reads it


def copy_ffmpeg(source: Path, target: Path) -> None:
    for flag, needed in FFMPEG_NEEDS.items():
        out = subprocess.run([str(source / "ffmpeg.exe"), "-hide_banner", f"-{flag}"], capture_output=True, text=True,
                             check=True).stdout
        have = {line.split()[1] for line in out.splitlines() if len(line.split()) > 2}
        if missing := needed - have:
            sys.exit(f"这个 FFmpeg 缺少 {flag}：{', '.join(sorted(missing))}")
    target.mkdir()
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        shutil.copy2(source / name, target)
    for notice in source.parent.glob("LICENSE*"):
        shutil.copy2(notice, target / "FFmpeg-LICENSE.txt")


def make_icon(path: Path) -> None:
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (256, 256))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((8, 8, 248, 248), 52, fill="#1b1b1b")
    draw.polygon([(98, 74), (98, 182), (188, 128)], fill="#ffd021")
    img.save(path, sizes=[(s, s) for s in (16, 32, 48, 256)])


def compile_exe(source: str, out: Path, icon: Path, *references: str) -> None:
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(csc), "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001", f"/win32icon:{icon}",
                    f"/out:{out}", *(f"/r:{r}.dll" for r in ("System.Windows.Forms", "System.Drawing", *references)),
                    str(ROOT / "desktop" / source)], check=True)


def pack_setup(stub: Path, folder: Path, out: Path) -> None:
    """desktop/setup.cs reads this layout: stub, zip, SHA-256 of the zip, its length, magic."""
    payload = out.with_suffix(".zip.tmp")
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as z:
        for file in sorted(f for f in folder.rglob("*") if f.is_file()):
            z.write(file, file.relative_to(folder))
    partial = out.with_suffix(".tmp")
    digest = hashlib.sha256()
    with open(partial, "wb") as target, open(payload, "rb") as source:
        target.write(stub.read_bytes())
        while block := source.read(1 << 20):
            digest.update(block)
            target.write(block)
        target.write(digest.digest() + payload.stat().st_size.to_bytes(8, "little") + b"SVSETUP1")
    payload.unlink()
    partial.replace(out)


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--out", type=Path, default=ROOT / "output" / "desktop")
    args.add_argument("--ffmpeg", type=Path, help="default: the one on PATH")
    opt = args.parse_args()
    ffmpeg = (opt.ffmpeg or Path(shutil.which("ffmpeg") or sys.exit("找不到 ffmpeg，请用 --ffmpeg 指定")).parent).resolve()
    final = opt.out.resolve() / NAME
    if final.exists() and not (final / "app" / "desktop" / "main.py").is_file():
        sys.exit(f"{final} 不是之前打的包，不敢覆盖")
    final.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=final.parent, prefix="sv-build-") as stage:
        folder = Path(stage) / NAME
        build_folder(folder, ffmpeg)
        if final.exists():
            shutil.rmtree(final)
        folder.rename(final)
    size = sum(f.stat().st_size for f in final.rglob("*") if f.is_file())
    print(f"{final}  {size / 1e6:.0f} MB")
    setup = final.with_name(f"{NAME}-安装.exe")
    pack_setup(final / "app" / "uninstall.exe", final, setup)
    print(f"{setup}  {setup.stat().st_size / 1e6:.0f} MB")


def build_folder(folder: Path, ffmpeg: Path) -> None:
    copy_code(folder / "app")
    copy_python(folder / "runtime")
    copy_packages(folder / "runtime" / "Lib" / "site-packages")
    build_pages(folder / "app" / "web")
    copy_ffmpeg(ffmpeg, folder / "bin")
    icon = folder / "app" / "icon.ico"
    make_icon(icon)
    compile_exe("launcher.cs", folder / f"{NAME}.exe", icon)
    compile_exe("setup.cs", folder / "app" / "uninstall.exe", icon, "System.IO.Compression",
                "System.IO.Compression.FileSystem")
    (folder / "app" / "version.txt").write_text(f"{datetime.date.today():%Y.%m.%d}")
    subprocess.run([str(folder / "runtime" / "python.exe"), "-I", "-B", "-X", "utf8", "-c",
                    "import sys; sys.path.insert(0, sys.argv[1]); import desktop.main, desktop.server",
                    str(folder / "app")], check=True, cwd=folder)  # nothing it starts with is missing
    # Compiled ahead for a faster start. By hash: the setup file does not keep exact file times,
    # and Python would otherwise compile everything again.
    subprocess.run([str(folder / "runtime" / "python.exe"), "-I", "-B", "-m", "compileall", "-q", "-f", "-j", "0",
                    "--invalidation-mode", "unchecked-hash",
                    str(folder / "runtime" / "Lib"), str(folder / "app")], check=True)


if __name__ == "__main__":
    main()
