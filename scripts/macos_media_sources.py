"""Collect the sources for the actual Mach-O dependency closure, not today's brew versions."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tarfile
from pathlib import Path
from urllib.parse import urlsplit


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(urls: list[str], target: Path, checksum: str | None) -> None:
    for url in urls:
        print("Fetching", url, flush=True)
        result = subprocess.run(["curl", "-fsSL", "--proto", "=https", "--retry", "2",
                                 "--connect-timeout", "15", "--max-time", "120", url, "-o", target])
        if result.returncode == 0 and (checksum is None or digest(target) == checksum):
            return
    raise RuntimeError(f"No matching source for {target.name}")


def source_spec(name: str, formula: str) -> tuple[list[str], str]:
    url = re.search(r'^  url "([^"]+)"', formula, re.M)
    if not url:
        raise ValueError(f"No stable source URL: {name}")
    if name == "x264":
        # Homebrew pins git, not a tarball. Use the identical commit on the upstream mirror.
        rev = "b35605ace3ddf7c1a5d67a2eb553f034aef41d55"
        if f'revision: "{rev}"' not in formula:
            raise ValueError("Review the new x264 revision and archive digest before distributing")
        return [f"https://codeload.github.com/mirror/x264/tar.gz/{rev}"], (
            "cd71a7515b0e9a012e1ac9b1f8415bebcaf6fc97d4db32286642ac4c0fbe24f9")
    checksum = re.search(r'^  sha256 "([a-f0-9]{64})"', formula, re.M)
    if not checksum:
        raise ValueError(f"No stable source digest: {name}")
    urls = [url[1], *re.findall(r'^  mirror "(https://[^"]+)"', formula, re.M)]
    if url[1].startswith("https://downloads.sourceforge.net/"):
        urls.extend(url[1].replace("downloads.", f"{m}.dl.") for m in ("netix", "pilotfiber", "phoenixnap"))
    urls.append(f"https://distfiles.macports.org/{name}/{Path(urlsplit(url[1]).path).name}")
    return urls, checksum[1]


def notices(archive: Path, target: Path) -> None:
    target.mkdir()
    with tarfile.open(archive) as src:
        for entry in src:
            path = Path(entry.name)
            if not entry.isfile() or not entry.size or len(path.parts) > 3:
                continue
            # GLib uses a COPYING symlink into LICENSES. Copy the actual texts, never links.
            if path.parent.name != "LICENSES" and not re.match(
                    r"^(copying|licen[cs]e|copyright|ftl|notice)([.-]|$)", path.name, re.I):
                continue
            filename = "-".join(path.parts[1:]) or path.name
            (target / filename).write_bytes(src.extractfile(entry).read())
    if not any(target.iterdir()):
        raise RuntimeError(f"No license notices found for {archive}")


def collect_keg(keg: Path, target: Path) -> dict:
    name = keg.parent.name
    target.mkdir()
    recipe = keg / ".brew" / (name + ".rb")
    formula = recipe.read_text(encoding="utf-8")
    shutil.copyfile(recipe, target / recipe.name)
    urls, checksum = source_spec(name, formula)
    archive = target / ("x264.tar.gz" if name == "x264" else Path(urlsplit(urls[0]).path).name)
    download(urls, archive, checksum)
    notices(archive, target / "notices")
    # A bottle's recipe may refer to patch files from the matching homebrew-core revision.
    receipt = json.loads((keg / "INSTALL_RECEIPT.json").read_text(encoding="utf-8"))
    commit = receipt["source"].get("tap_git_head")
    # API-installed bottles can omit the tap head. Pin the matching GLib 2.90.2
    # bottle revision by source digest rather than using today's homebrew-core.
    if not commit and name == "glib" and checksum == "edf473b4f5ee70a31d2410622ee605dc4a2c8c46dbc0ec53c9abbaf3960232fd":
        commit = "950c748785bfc18eb12fef465c5f17d5f38683c5"
    patches = {}
    for patch in re.findall(r'^\s+file "(Patches/[^"]+)"', formula, re.M):
        if not commit or not re.fullmatch("[a-f0-9]{40}", commit) or ".." in Path(patch).parts:
            raise ValueError(f"Cannot identify patch revision for {name}")
        (target / patch).parent.mkdir(parents=True, exist_ok=True)
        download([f"https://raw.githubusercontent.com/Homebrew/homebrew-core/{commit}/{patch}"],
                 target / patch, None)
        patches[patch] = digest(target / patch)
    license_info = re.search(r"^  license (.+?)(?=\n  \S|\n\n)", formula, re.M | re.S)
    if not license_info:
        raise ValueError(f"Unknown license: {name}")
    return {"version": keg.name, "license": " ".join(license_info[1].split()),
            "url": urls[0], "source": f"{name}/{archive.name}", "sha256": checksum,
            "brew_commit": commit, "patches": patches}


def collect(dest: Path, cellar: Path, copied: dict[str, Path], ffmpeg: Path, url: str) -> None:
    root = dest.with_name(dest.name + "-sources")
    root.mkdir()
    shutil.copyfile(ffmpeg, root / ffmpeg.name)
    scripts = root / "scripts"
    scripts.mkdir()
    for module in ("build_macos_media.py", "macos_media_sources.py", "build_desktop.py"):
        shutil.copyfile(Path(__file__).with_name(module), scripts / module)
    packages = {"ffmpeg": {"source": ffmpeg.name, "url": url, "sha256": digest(ffmpeg),
                           "license": "GPL-3.0-or-later", "files": ["ffmpeg", "ffprobe"]}}
    for filename, source in sorted(copied.items()):
        if not filename.endswith(".dylib"):
            continue
        name, version, *_ = source.relative_to(cellar).parts
        if name not in packages:
            packages[name] = collect_keg(cellar / name / version, root / name)
            packages[name]["files"] = []
        if packages[name]["version"] != version:
            raise RuntimeError(f"Conflicting Homebrew versions of {name}")
        packages[name]["files"].append(filename)
    shutil.copyfile(dest / "FFmpeg-build.txt", root / "FFmpeg-build.txt")
    shutil.copyfile(dest / "FFmpeg-GPLv3.txt", root / "FFmpeg-GPLv3.txt")
    (root / "README.txt").write_text(
        "Sources for ShortVideoStudio's standalone FFmpeg, FFprobe and bundled media libraries.\n"
        "See media.json for file mapping, license, version, upstream and SHA-256. Each library's\n"
        "directory includes the upstream archive, notices, installed Homebrew formula and local patches.\n"
        "For a matching build, use the listed formula versions and patches on an Apple silicon Mac.\n"
        "The configure, build, library relocation and ad-hoc signing commands are in scripts/build_macos_media.py.\n"
        "With Homebrew, Xcode CLI tools and Python 3.11: python3.11 -m scripts.build_macos_media media-arm64\n"
        "The FreeType Project (www.freetype.org) is used under the FreeType License; see freetype/notices.\n",
        encoding="utf-8")
    (root / "media.json").write_text(json.dumps(packages, indent=2) + "\n", encoding="utf-8")
    shutil.copyfile(root / "media.json", dest / "media.json")
    for name in packages.keys() - {"ffmpeg"}:
        shutil.copytree(root / name / "notices", dest / "licenses" / name)


def verify_sources(dest: Path) -> Path:
    root = dest.with_name(dest.name + "-sources")
    if (root / "media.json").read_bytes() != (dest / "media.json").read_bytes():
        raise RuntimeError("Media source manifest mismatch")
    packages = json.loads((dest / "media.json").read_text(encoding="utf-8"))
    files = [f for package in packages.values() for f in package["files"]]
    if sorted(files) != sorted(["ffmpeg", "ffprobe", *(f.name for f in dest.glob("*.dylib"))]):
        raise RuntimeError("Incomplete media dependency inventory")
    for filename in ("FFmpeg-build.txt", "FFmpeg-GPLv3.txt"):
        if not (dest / filename).stat().st_size or digest(dest / filename) != digest(root / filename):
            raise RuntimeError(f"Invalid FFmpeg distribution file: {filename}")
    for name, pkg in packages.items():
        if digest(root / pkg["source"]) != pkg["sha256"]:
            raise RuntimeError(f"Source checksum mismatch: {name}")
        if name != "ffmpeg":
            for patch, checksum in pkg["patches"].items():
                if digest(root / name / patch) != checksum:
                    raise RuntimeError(f"Patch checksum mismatch: {patch}")
            notices_dir = root / name / "notices"
            if not (root / name / f"{name}.rb").is_file() or not any(notices_dir.iterdir()):
                raise RuntimeError(f"Missing build recipe or license for {name}")
            for notice in notices_dir.iterdir():
                packaged = dest / "licenses" / name / notice.name
                if not packaged.is_file() or digest(packaged) != digest(notice):
                    raise RuntimeError(f"Missing or mismatched license for {name}")
    print(f"Verified media sources: {len(packages)} packages, {len(files)} binaries", flush=True)
    return root
