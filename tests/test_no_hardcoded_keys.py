"""防回归：仓库代码里不能再写死可灵等服务的密钥（旧脚本 gen_one.js / gen_character_refs.js 曾经这样做过）。"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".venv", "node_modules", ".git", "dist", "output", "__pycache__"}
SUFFIXES = {".py", ".js", ".ts", ".vue", ".sh", ".ps1", ".json", ".yaml", ".yml"}
# 形如 AK = "xxxx…"、access_key: "xxxx…"、KLING_API_KEY=xxxx… 且值足够长、像真密钥
PATTERN = re.compile(
    r"""(?ix)
    \b(ak|sk|access_?key|secret_?key|api_?key|kling_[a-z_]*key)\b
    \s*[:=]\s*["']?([A-Za-z0-9_\-]{20,})["']?
    """
)
ALLOW_VALUE = re.compile(r"(?i)^(your|xxx|test|example|placeholder|redacted|changeme)")


def _files():
    for p in ROOT.rglob("*"):
        if p.is_file() and p.suffix in SUFFIXES and not (set(p.relative_to(ROOT).parts) & SKIP_DIRS):
            yield p


def test_no_hardcoded_secrets_in_repo():
    hits = []
    for p in _files():
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for m in PATTERN.finditer(text):
            name, value = m.group(1), m.group(2)
            if ALLOW_VALUE.match(value) or "test" in p.name.lower():
                continue
            hits.append(f"{p.relative_to(ROOT)}: {name}=<{len(value)} chars>")
    assert not hits, "发现疑似写死的密钥（请改为从环境变量读取）：\n" + "\n".join(hits)


def test_old_node_scripts_read_keys_from_env():
    for name in ("gen_one.js", "gen_character_refs.js"):
        src = (ROOT / name).read_text(encoding="utf-8")
        assert 'require("./kling_env")' in src
        assert not re.search(r'const (AK|SK) = "', src)
