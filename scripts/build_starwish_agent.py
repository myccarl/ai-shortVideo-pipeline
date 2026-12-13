"""把电商视频管线组装成可上传到 Starwish 的 agent 目录（只组装，不上传、不登录、不定价）。

    python scripts/build_starwish_agent.py --name <agent名> [--env-file path/.env] [--sample-image a.jpg] [--out dist/starwish]

- 复制 integrations/starwish/agent_template/ → <out>/<name>/，填入 name
- 把管线代码（config / core / integrations / layers / pipeline，去掉测试和缓存）复制到 app/
- 从 --env-file 只抄**非密钥**配置写进 app/.env（白名单）；名字里带 KEY/TOKEN/SECRET/PASSWORD 的一律不抄，
  密钥要用 `starwish credentials set` 存在 Starwish 账号上
- --sample-image：上架测试和示例用的商品图（须有使用权），放到 showcase/media/sample_product.jpg

之后的步骤（本人操作）：starwish login → starwish doctor <目录> → starwish credentials set … →
starwish dev <目录> "做一条带货视频" --file <图> → starwish price → 本人定价和时限 → starwish publish。
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "integrations" / "starwish" / "agent_template"
APP_PACKAGES = ("config", "core", "integrations", "layers", "pipeline")
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "tests", "test_*", ".DS_Store", "agent_template")

# 只允许抄进上传目录的非密钥配置
ENV_ALLOWLIST = {
    "VOLCENGINE_TTS_APPID", "VOLCENGINE_TTS_CLUSTER", "VOLCENGINE_TTS_DEFAULT_VOICE",
    "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL", "GLM_MODEL_ID", "GLM_VISION_MODEL",
    "KLING_BASE_URL", "KLING_API_BASE_URL", "KLING40_FLASH_CNY_PER_SEC", "KLING_IMAGE_CNY",
    "VISUAL_VIDEO_PROVIDER", "USD_CNY_RATE",
    "PRODUCT_BUDGET_CNY", "PRODUCT_VOICE", "PRODUCT_VOICE_SPEED", "PRODUCT_MAX_CLIP_RETRIES",
    "PRODUCT_CONSISTENCY_THRESHOLD",
}
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL", re.I)
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def safe_env_lines(env_file: Path) -> list[str]:
    out = []
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if key in ENV_ALLOWLIST and not SECRET_NAME.search(key) and val.strip():
            out.append(f"{key}={val.strip()}")
    return out


def build(name: str, out_root: Path, env_file: Path | None = None, sample_image: Path | None = None) -> Path:
    if not NAME_RE.match(name):
        raise SystemExit("agent 名只能用小写字母、数字和单个短横线，例如 ecommerce-promo-video")
    dest = out_root / name
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(TEMPLATE, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
    y = dest / "agent.yaml"
    y.write_text(y.read_text(encoding="utf-8").replace("__AGENT_NAME__", name), encoding="utf-8")
    for p in (dest / "tools" / "ecom-video", dest / "tools" / "install.sh"):
        p.chmod(0o755)

    app = dest / "app"
    for pkg in APP_PACKAGES:
        shutil.copytree(ROOT / pkg, app / pkg, ignore=IGNORE)
    env_lines = ["OUTPUT_DIR=/tmp/ecom-output", "VISUAL_VIDEO_PROVIDER=kling4_flash"]
    if env_file:
        picked = safe_env_lines(env_file)
        env_lines = [line for line in env_lines if line.split("=")[0] not in {p.split("=")[0] for p in picked}] + picked
    (app / ".env").write_text("# 只含非密钥配置；密钥由 Starwish 网关注入\n" + "\n".join(env_lines) + "\n", encoding="utf-8")

    media = dest / "showcase" / "media"
    media.mkdir(parents=True, exist_ok=True)
    if sample_image:
        shutil.copyfile(sample_image, media / "sample_product.jpg")
    return dest


def leaked_secrets(dest: Path) -> list[str]:
    """组装结果里不能出现任何形如密钥赋值的内容。"""
    code_pat = re.compile(r"(?i)\b(api_?key|access_?key|secret_?key|secret|token)\b\s*[:=]\s*['\"][A-Za-z0-9_\-.]{20,}['\"]")
    hits = []
    for p in dest.rglob("*"):
        if not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if p.name == ".env" or p.name.endswith(".env"):
            for line in text.splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    if SECRET_NAME.search(k) and v.strip():
                        hits.append(f"{p.relative_to(dest)}: {k.strip()}")
        elif "test" not in p.name.lower() and code_pat.search(text):
            hits.append(str(p.relative_to(dest)))
    return hits


def main() -> int:
    ap = argparse.ArgumentParser(description="组装 Starwish agent 目录（只组装，不上传）")
    ap.add_argument("--name", required=True, help="agent 名（发布后永久公开、不能改，请本人确认）")
    ap.add_argument("--env-file", type=Path, default=None, help="从这里只抄白名单内的非密钥配置")
    ap.add_argument("--sample-image", type=Path, default=None, help="测试/示例用商品图（须有使用权）")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "starwish")
    args = ap.parse_args()
    dest = build(args.name, args.out, args.env_file, args.sample_image)
    leaks = leaked_secrets(dest)
    if leaks:
        shutil.rmtree(dest)
        raise SystemExit("组装结果里疑似有密钥，已删除目录：\n- " + "\n- ".join(leaks))
    print(f"已组装：{dest}")
    if not args.sample_image:
        print("提醒：没给 --sample-image，agent.yaml 里的测试缺示例图，`starwish doctor` 会提示。")
    print("下一步（本人）：starwish doctor → credentials set → dev 试跑 → price → 定价和时限 → publish")
    return 0


if __name__ == "__main__":
    sys.exit(main())
