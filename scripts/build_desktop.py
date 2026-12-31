"""Build the Windows desktop app as one folder that runs without Python, Node or Docker.

    python scripts/build_desktop.py [--out output/desktop] [--ffmpeg <folder with ffmpeg.exe>]

Run it on Windows with the project's own Python (64-bit, requirements.txt installed) after
`npm ci` in sl-vue. Nothing is downloaded: Python, its packages and FFmpeg are copied from
this computer, and the double-click file is compiled with the C# compiler that is part of Windows.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "短视频工作台"
CODE = ["api", "config", "core", "db", "desktop", "integrations", "layers", "pipeline", "services", "assets/bgm", "LICENSE"]
# What the product video part imports; their own requirements follow.
PACKAGES = ["fastapi", "uvicorn", "httpx", "openai", "zhipuai", "python-dotenv", "pydantic", "pydantic-settings",
            "pyyaml", "pyjwt", "sqlalchemy", "greenlet", "pillow", "numpy", "scipy", "websockets", "filelock"]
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
    names = subprocess.run(["git", "ls-files", "-z", "--", *CODE], cwd=ROOT, capture_output=True, check=True).stdout
    for name in names.decode().split("\0"):
        if not name or name.startswith("config/character_refs/"):
            continue
        out = target / name
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, out)


def build_pages(target: Path) -> None:
    subprocess.run(["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(target), "--emptyOutDir",
                    "--logLevel", "warn"], cwd=ROOT / "sl-vue", env={**os.environ, "VITE_DESKTOP": "1"}, check=True)
    shutil.rmtree(target / "demo-data", ignore_errors=True)  # only the online demo reads it


def make_icon(path: Path) -> None:
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (256, 256))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((8, 8, 248, 248), 52, fill="#1b1b1b")
    draw.polygon([(98, 74), (98, 182), (188, 128)], fill="#ffd021")
    img.save(path, sizes=[(s, s) for s in (16, 32, 48, 256)])


def compile_launcher(folder: Path) -> None:
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    icon = folder / "app" / "icon.ico"
    make_icon(icon)
    subprocess.run([str(csc), "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001",
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", f"/win32icon:{icon}", f"/out:{folder / (NAME + '.exe')}",
                    str(ROOT / "desktop" / "launcher.cs")], check=True)


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--out", type=Path, default=ROOT / "output" / "desktop")
    args.add_argument("--ffmpeg", type=Path, help="default: the one on PATH")
    opt = args.parse_args()
    ffmpeg = opt.ffmpeg or Path(shutil.which("ffmpeg") or sys.exit("找不到 ffmpeg，请用 --ffmpeg 指定")).parent
    folder = opt.out.resolve() / NAME
    if folder.exists():
        if not (folder / "app" / "desktop" / "main.py").is_file():
            sys.exit(f"{folder} 不是之前打的包，不敢覆盖")
        shutil.rmtree(folder)
    copy_python(folder / "runtime")
    copy_packages(folder / "runtime" / "Lib" / "site-packages")
    copy_code(folder / "app")
    build_pages(folder / "app" / "web")
    (folder / "bin").mkdir()
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        shutil.copy2(ffmpeg / name, folder / "bin")
    for notice in ffmpeg.parent.glob("LICENSE*"):
        shutil.copy2(notice, folder / "bin" / "FFmpeg-LICENSE.txt")
    compile_launcher(folder)
    # compiled ahead: a faster first start, and nothing to write next to the program
    subprocess.run([str(folder / "runtime" / "python.exe"), "-I", "-m", "compileall", "-q", "-j", "0",
                    str(folder / "runtime" / "Lib"), str(folder / "app")], check=False)
    size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
    print(f"{folder}  {size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
