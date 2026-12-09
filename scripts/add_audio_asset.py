#!/usr/bin/env python3
"""Import a licensed BGM or SFX file into assets/{bgm,sfx} and register it in manifest.json."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def probe_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ],
        text=True,
    ).strip()
    return round(float(out), 2)


def add_audio_asset(
    *,
    kind: str,
    src_file: Path,
    tags: list[str],
    license_name: str,
    source_url: str,
    bpm: int | None = None,
    description: str = "",
    name: str = "",
    default_fallback: bool = False,
    library_root: Path | None = None,
) -> Path:
    if kind not in ("bgm", "sfx"):
        raise ValueError(f"Unsupported kind '{kind}'; expected 'bgm' or 'sfx'")
    if not src_file.is_file():
        raise FileNotFoundError(f"Source file not found: {src_file}")
    if not tags:
        raise ValueError("At least one tag is required")
    if not license_name.strip():
        raise ValueError("License must be explicitly specified (e.g. CC0, CC-BY-4.0, generated)")
    if not source_url.strip():
        raise ValueError("Source URL must be explicitly specified")

    base_dir = (library_root or (ROOT / "assets")) / kind
    base_dir.mkdir(parents=True, exist_ok=True)
    filename = name.strip() or src_file.name
    dst = base_dir / filename
    if src_file.resolve() != dst.resolve():
        shutil.copy2(src_file, dst)

    duration_sec = probe_duration(dst)
    manifest_path = base_dir / "manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = {"version": 1, "kind": kind, "items": []}

    entry: dict = {
        "filename": filename,
        "tags": [t.strip() for t in tags if t.strip()],
        "duration_sec": duration_sec,
        "source_url": source_url.strip(),
        "license": license_name.strip(),
        "description": description.strip(),
    }
    if kind == "bgm":
        entry["bpm"] = int(bpm) if bpm is not None else 100
        entry["default_fallback"] = bool(default_fallback)

    items = [item for item in manifest.get("items", []) if item.get("filename") != filename]
    items.append(entry)
    manifest["items"] = items
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return dst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="向本地音频素材库添加已授权 BGM/SFX 并更新 manifest.json")
    parser.add_argument("--kind", required=True, choices=["bgm", "sfx"], help="素材类型：bgm 或 sfx")
    parser.add_argument("--file", required=True, help="源音频文件路径（mp3/wav/m4a）")
    parser.add_argument("--tags", required=True, help="逗号分隔的情绪/用途标签，如 chill,healing 或 whoosh,transition")
    parser.add_argument("--license", required=True, dest="license_name", help="许可证（如 CC0、CC-BY-4.0、generated）")
    parser.add_argument("--source-url", required=True, help="素材来源 URL 或 local:ffmpeg-procedural")
    parser.add_argument("--bpm", type=int, default=None, help="BGM 节拍 BPM（仅 bgm）")
    parser.add_argument("--description", default="", help="中文简介")
    parser.add_argument("--name", default="", help="目标文件名（默认沿用源文件名）")
    parser.add_argument("--default-fallback", action="store_true", help="设为 BGM 兜底默认曲（仅 bgm）")
    args = parser.parse_args(argv)

    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    dst = add_audio_asset(
        kind=args.kind,
        src_file=Path(args.file),
        tags=tags,
        license_name=args.license_name,
        source_url=args.source_url,
        bpm=args.bpm,
        description=args.description,
        name=args.name,
        default_fallback=args.default_fallback,
    )
    print(f"已添加 {args.kind} 素材：{dst}（tags={tags}, license={args.license_name}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
