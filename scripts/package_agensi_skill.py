"""把 skills/agensi/<名字>/ 打成 Agensi 上架用的 zip（只打包，不上传）。

打包前先做一遍本地预检，对齐 Agensi 公布的自动审查项（2026-12-13 抄自 agensi.io 创作者指南）：
文件结构、文件类型、危险命令、密钥、读取环境变量、网络访问、混淆、提示注入。
预检不通过就不打包。上架本身要在 agensi.io 的 Creator Dashboard 里由本人提交。

用法：python scripts/package_agensi_skill.py short-video-storyboard [--out dist/]
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = ROOT / "skills" / "agensi"
ALLOWED_SUFFIXES = {".md", ".json", ".py", ".txt"}
SKIP_NAMES = {"__pycache__", ".DS_Store"}

CHECKS: list[tuple[str, re.Pattern]] = [
    ("网络访问", re.compile(r"\b(import\s+(socket|requests|httpx|urllib|aiohttp|http\.client)|from\s+(urllib|http|requests|httpx)\b|urlopen\()")),
    ("读取环境变量", re.compile(r"os\.environ|os\.getenv|getenv\(|process\.env")),
    ("危险命令", re.compile(r"\b(subprocess|os\.system|eval\(|exec\(|shutil\.rmtree|rm\s+-rf|curl\s|wget\s)")),
    ("混淆", re.compile(r"base64\.b64decode|codecs\.decode|marshal\.loads|\\x[0-9a-f]{2}\\x[0-9a-f]{2}\\x", re.I)),
    ("密钥", re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]")),
    ("提示注入", re.compile(r"(?i)ignore (all |any )?(previous|prior) instructions|disregard (the )?system prompt|you are now")),
]


def frontmatter(text: str) -> dict[str, str]:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return {}
    out = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def precheck(skill_dir: Path) -> list[str]:
    problems: list[str] = []
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return [f"缺少 {skill_dir.name}/SKILL.md"]
    fm = frontmatter(skill_md.read_text(encoding="utf-8"))
    if fm.get("name") != skill_dir.name:
        problems.append(f"SKILL.md frontmatter 的 name 应为 {skill_dir.name!r}（现在是 {fm.get('name')!r}）")
    if len(fm.get("description", "")) < 40:
        problems.append("SKILL.md frontmatter 缺少足够具体的 description")
    for p in sorted(files(skill_dir)):
        rel = p.relative_to(skill_dir)
        if p.suffix not in ALLOWED_SUFFIXES:
            problems.append(f"{rel}: 文件类型 {p.suffix or '(无)'} 不在允许范围 {sorted(ALLOWED_SUFFIXES)}")
            continue
        text = p.read_text(encoding="utf-8")
        for label, pat in CHECKS:
            m = pat.search(text)
            if m:
                problems.append(f"{rel}: 疑似「{label}」：{m.group(0)[:60]!r}")
    return problems


def files(skill_dir: Path):
    for p in skill_dir.rglob("*"):
        if p.is_file() and not (set(p.relative_to(skill_dir).parts) & SKIP_NAMES) and not p.name.endswith(".pyc"):
            yield p


def package(name: str, out_dir: Path) -> Path:
    skill_dir = SKILLS_DIR / name
    if not skill_dir.is_dir():
        raise SystemExit(f"找不到 {skill_dir}")
    problems = precheck(skill_dir)
    if problems:
        raise SystemExit("预检不通过，没有打包：\n- " + "\n- ".join(problems))
    out_dir.mkdir(parents=True, exist_ok=True)
    zpath = out_dir / f"{name}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(files(skill_dir)):
            z.write(p, Path(name) / p.relative_to(skill_dir))
    return zpath


def main() -> None:
    ap = argparse.ArgumentParser(description="打包 Agensi skill（只打包，不上传）")
    ap.add_argument("name")
    ap.add_argument("--out", default=str(ROOT / "dist" / "agensi"))
    args = ap.parse_args()
    z = package(args.name, Path(args.out))
    print(f"预检通过，已打包：{z}")
    print("上架：在 agensi.io 打开 Creator Mode → Creator Dashboard → Submit a Skill，上传这个 zip。")


if __name__ == "__main__":
    sys.exit(main())
