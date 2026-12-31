"""Starwish 上架入口：接收用户需求和商品图，调用现有电商视频管线（pipeline/ecommerce_video），
交付可播放的 MP4 和成本报告。

对齐 Starwish 的约定（2026-12-13 核对 https://starwish.ing/docs/job-contract 、build-an-agent）：
- 请求在 request.json（job_id / request / params / price），客户的文件在输入目录。
- 交付物写进输出目录；平台按输出目录里的必需文件判定是否交付成功，缺了就判失败并给客户退款。

所以本入口的规则是：
- 只有成片通过校验（文件存在、ffprobe 能读、H.264 视频 + 音轨、竖屏 9:16、时长合理）才写 video.mp4；
- 失败或未完成（例如视频任务已提交但还没下载回来）时**不写 video.mp4**，只写 FAILED.md 和 status.json
  说清楚原因、已花费用、能否续跑，绝不把半成品当成片交付；
- 成本报告逐项标明「预估」还是「实际」。

本地用法（不接 Starwish 也能跑）：
    python -m integrations.starwish.ecom_job --request req.json --input-dir in/ --output-dir out/ [--fake]
退出码：0 = 已交付成片；1 = 失败；3 = 未完成（可续跑）；2 = 请求本身有问题。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import shutil
import subprocess
import sys
import tempfile
import traceback
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
MAX_IMAGES = 6
DEFAULT_BUDGET_CNY = 12.0
HARD_BUDGET_CAP_CNY = 30.0   # 单价固定的上架服务，单条成本必须有上限
MIN_VIDEO_SEC, MAX_VIDEO_SEC = 5.0, 90.0

EXIT_OK, EXIT_FAILED, EXIT_BAD_REQUEST, EXIT_INCOMPLETE = 0, 1, 2, 3


class BadRequest(ValueError):
    """请求不完整或不合法（缺商品图、参数类型不对等）：没开始花钱就该拒绝。"""


@dataclass
class JobSpec:
    job_id: str
    title: str
    details: str
    images: list[str]
    price: str = ""
    price_note: str = ""
    cta: str = "点击下方小黄车"
    category: str = ""
    provider: str | None = None
    budget_cny: float = DEFAULT_BUDGET_CNY
    request_text: str = ""
    notes: list[str] = field(default_factory=list)


# ── 解析请求 ──────────────────────────────────────────────────────────────────


def _str(params: dict, key: str, max_len: int) -> str:
    v = params.get(key, "")
    if v is None:
        return ""
    if not isinstance(v, (str, int, float)):
        raise BadRequest(f"参数 {key} 应该是文字")
    return str(v).strip()[:max_len]


def parse_request(request: dict, input_dir: Path, *, budget_cap: float = HARD_BUDGET_CAP_CNY) -> JobSpec:
    if not isinstance(request, dict):
        raise BadRequest("request.json 不是 JSON 对象")
    params = request.get("params") or {}
    if not isinstance(params, dict):
        raise BadRequest("params 应该是 JSON 对象")
    text = str(request.get("request") or "").strip()

    title = _str(params, "title", 80)
    details = _str(params, "details", 2000)
    if not title and not text:
        raise BadRequest("缺少商品标题：请在需求里写明商品名称，或传 params.title")
    if not title:
        title = text.splitlines()[0][:80]
    if not details:
        details = text or title

    images = sorted(
        str(p) for p in Path(input_dir).rglob("*")
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS and not p.name.startswith(".")
    )
    if not images:
        raise BadRequest("没有收到商品图（支持 jpg/png/webp/bmp）：至少需要一张商品图")
    notes: list[str] = []
    if len(images) > MAX_IMAGES:
        notes.append(f"收到 {len(images)} 张图，只用前 {MAX_IMAGES} 张")
        images = images[:MAX_IMAGES]

    category = _str(params, "category", 20)
    if category not in ("", "apparel", "hard_goods"):
        raise BadRequest("category 只能是 apparel（服装）或 hard_goods（硬货），或留空自动判断")

    budget = params.get("budget_cny", DEFAULT_BUDGET_CNY)
    try:
        budget = float(budget)
    except (TypeError, ValueError) as exc:
        raise BadRequest("budget_cny 应该是数字（元）") from exc
    if budget <= 0:
        raise BadRequest("budget_cny 必须大于 0")
    if budget > budget_cap:
        notes.append(f"预算 ¥{budget:g} 超过上限，按 ¥{budget_cap:g} 执行")
        budget = budget_cap

    provider = _str(params, "provider", 30) or None
    if provider:
        from layers.L3_visual.providers import registry

        try:
            registry.get_capabilities(provider)
        except KeyError as exc:
            raise BadRequest(str(exc)) from exc

    raw_id = str(request.get("job_id") or "local")
    safe_id = "".join(c if c.isalnum() or c in "-_" else "-" for c in raw_id)[:60] or "local"
    return JobSpec(
        job_id=f"starwish-{safe_id}",
        title=title,
        details=details,
        images=images,
        price=_str(params, "price", 20),
        price_note=_str(params, "price_note", 20),
        cta=_str(params, "cta", 20) or "点击下方小黄车",
        category=category,
        provider=provider,
        budget_cny=budget,
        request_text=text,
        notes=notes,
    )


# ── 成片校验 ──────────────────────────────────────────────────────────────────


def probe(path: str) -> dict:
    raw = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,width,height:format=duration,format_name",
         "-of", "json", path],
        capture_output=True, text=True, timeout=60, check=True,
    ).stdout
    return json.loads(raw)


def verify_playable_mp4(path: str) -> tuple[dict, list[str]]:
    """返回 (规格, 问题列表)。问题列表非空 = 不能当成片交付。"""
    p = Path(path)
    if not p.is_file() or p.stat().st_size < 1024:
        return {}, ["成片文件不存在或为空"]
    try:
        info = probe(str(p))
    except Exception as exc:  # noqa: BLE001
        return {}, [f"ffprobe 读不了成片：{exc}"]
    streams = info.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    dur = float((info.get("format") or {}).get("duration") or 0)
    spec = {
        "width": v.get("width") if v else None,
        "height": v.get("height") if v else None,
        "video_codec": v.get("codec_name") if v else None,
        "audio_codec": a.get("codec_name") if a else None,
        "duration_sec": round(dur, 2),
        "bytes": p.stat().st_size,
    }
    problems: list[str] = []
    if not v:
        problems.append("成片没有视频轨")
    elif v.get("codec_name") != "h264":
        problems.append(f"视频编码是 {v.get('codec_name')}，网页播放需要 H.264")
    if not a:
        problems.append("成片没有音轨（口播缺失）")
    if v and v.get("width") and v.get("height") and abs(v["width"] / v["height"] - 9 / 16) > 0.01:
        problems.append(f"成片不是 9:16 竖屏（{v['width']}×{v['height']}）")
    if not MIN_VIDEO_SEC <= dur <= MAX_VIDEO_SEC:
        problems.append(f"成片时长 {dur:.1f}s 不在 {MIN_VIDEO_SEC:g}～{MAX_VIDEO_SEC:g}s")
    return spec, problems


# ── 报告 ──────────────────────────────────────────────────────────────────────


def _cost_lines(cost: dict) -> list[str]:
    lines = [f"- 合计：¥{cost.get('total', 0):.2f}（预算 ¥{cost.get('budget', 0):.2f}）"]
    for kind, amount in (cost.get("by_kind") or {}).items():
        lines.append(f"  - {kind}：¥{amount:.2f}")
    items = cost.get("items") or []
    if items:
        lines += ["", "| 类别 | 金额 | 说明 |", "|---|---|---|"]
        for it in items:
            lines.append(f"| {it.get('kind', '')} | ¥{float(it.get('amount', 0)):.2f} | {it.get('note', '')} |")
    has_actual = any("实际" in str(i.get("note", "")) for i in items)
    lines += [
        "",
        "金额说明：除注明「实际」的条目（按接口返回的用量计算）外，其余都是按各服务公开单价算的**预估**，"
        "以各服务商账单为准。" if items else "",
    ]
    if not has_actual and items:
        lines.append("本次所有条目都是预估。")
    return [x for x in lines if x is not None]


def write_success(out: Path, spec: JobSpec, report: dict, video_spec: dict) -> None:
    cost = report.get("cost") or {}
    degraded = [s for s in report.get("shots") or [] if s.get("fallback")]
    md = [
        f"# 带货视频：{spec.title}",
        "",
        f"- 成片：video.mp4（{video_spec.get('width')}×{video_spec.get('height')}，"
        f"{video_spec.get('duration_sec')} 秒，{video_spec.get('video_codec')} + {video_spec.get('audio_codec')}）",
        f"- 封面：cover.jpg" if (out / "cover.jpg").exists() else "- 封面：未生成",
        f"- 剧本：{report.get('playbook', '')}",
        "",
        "## 成本",
        *_cost_lines(cost),
    ]
    if degraded:
        md += ["", "## 降级的镜头（已如实标注）"]
        md += [f"- 镜头 {s['index'] + 1}（{s['type']}）：{s['fallback']}" for s in degraded]
    if report.get("claims_removed"):
        md += ["", "## 卖点校验删改", *[f"- {c}" for c in report["claims_removed"]]]
    if report.get("asset_warnings"):
        md += ["", "## 素材处理", *[f"- {w}" for w in report["asset_warnings"]]]
    if spec.notes:
        md += ["", "## 备注", *[f"- {n}" for n in spec.notes]]
    md += ["", "## 口播", *[f"{s['index'] + 1}. {s['narration']}" for s in report.get("shots") or []]]
    (out / "cost_report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (out / "cost_report.json").write_text(json.dumps({
        "status": "delivered",
        "video": "video.mp4",
        "video_spec": video_spec,
        "cost": cost,
        "degraded_shots": degraded,
        "claims_removed": report.get("claims_removed", []),
        "notes": spec.notes,
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def write_failure(out: Path, status: str, reason: str, *, cost: dict | None = None,
                  resumable: bool = False, job_id: str = "") -> None:
    # 绝不留下任何视频文件冒充成片
    for name in ("video.mp4", "cover.jpg"):
        (out / name).unlink(missing_ok=True)
    head = "未完成，没有交付成片" if status == "incomplete" else "失败，没有交付成片"
    md = [f"# {head}", "", f"原因：{reason}", ""]
    if resumable:
        md.append(f"已提交的视频任务 ID 已保存（作业 {job_id}），用同一个作业重跑会接着原任务，不会重复提交、重复扣费。")
    if cost:
        md += ["", "## 已产生的费用", *_cost_lines(cost)]
    (out / "FAILED.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (out / "status.json").write_text(json.dumps({
        "status": status, "delivered": False, "reason": reason, "resumable": resumable,
        "job_id": job_id, "cost": cost or {},
    }, ensure_ascii=False, indent=2), encoding="utf-8")


# ── 主流程 ────────────────────────────────────────────────────────────────────


def _manifest_cost(work_root: Path, job_id: str) -> dict | None:
    m = work_root / "ecommerce" / job_id / "manifest.json"
    try:
        return json.loads(m.read_text(encoding="utf-8")).get("cost")
    except (OSError, ValueError):
        return None


async def run_job(request_path: str | Path, input_dir: str | Path, output_dir: str | Path, *,
                  work_root: str | Path | None = None, fake: bool = False) -> int:
    from config.settings import get_settings
    from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    try:
        request = json.loads(Path(request_path).read_text(encoding="utf-8"))
        spec = parse_request(request, Path(input_dir))
    except (OSError, ValueError) as exc:  # BadRequest 是 ValueError
        write_failure(out, "failed", f"请求有问题：{exc}")
        return EXIT_BAD_REQUEST

    cfg = get_settings()
    root = Path(work_root) if work_root else Path(cfg.output_dir)
    old_output_dir = cfg.output_dir
    cfg.output_dir = root

    from pipeline.ecommerce_video.models import ProductInput
    from pipeline.ecommerce_video.runner import run_ecom_video

    fakes = None
    if fake:
        from pipeline.ecommerce_video import fakes as _fakes

        fakes = _fakes
        fakes.install()
    product = ProductInput(
        title=spec.title, details=spec.details, image_paths=spec.images,
        price=spec.price, price_note=spec.price_note, cta_text=spec.cta, category_hint=spec.category,
    )
    run = partial(run_ecom_video, product, job_id=spec.job_id, budget=spec.budget_cny, provider=spec.provider)
    try:
        try:
            report = await run()
        except ProviderPendingError as exc:
            # 平台一单只调用一次，工作目录随后就没了：趁任务号还在，当场再取一次。只查询原任务，不会重新下单
            log.warning("视频还没取回，再取一次：%s", exc)
            report = await run()
    except ProviderPendingError as exc:
        write_failure(out, "incomplete", str(exc), cost=_manifest_cost(root, spec.job_id),
                      resumable=True, job_id=spec.job_id)
        return EXIT_INCOMPLETE
    except ProviderSpecError as exc:
        write_failure(out, "failed", f"视频模型不支持这次的规格：{exc}", cost=_manifest_cost(root, spec.job_id),
                      job_id=spec.job_id)
        return EXIT_FAILED
    except Exception as exc:  # noqa: BLE001
        log.error("电商视频生成失败：%s\n%s", exc, traceback.format_exc())
        write_failure(out, "failed", f"生成失败：{type(exc).__name__}: {str(exc)[:300]}",
                      cost=_manifest_cost(root, spec.job_id), job_id=spec.job_id)
        return EXIT_FAILED
    finally:
        if fakes:
            fakes.uninstall()
        cfg.output_dir = old_output_dir

    video_spec, problems = verify_playable_mp4(str(report.get("video") or ""))
    if problems:
        write_failure(out, "failed", "成片校验不通过：" + "；".join(problems), cost=report.get("cost"),
                      job_id=spec.job_id)
        return EXIT_FAILED

    # 先拷到临时名再改名：输出目录里出现 video.mp4 时它一定是完整的
    tmp = out / ".video.mp4.part"
    shutil.copyfile(report["video"], tmp)
    tmp.replace(out / "video.mp4")
    if report.get("cover") and Path(report["cover"]).is_file():
        shutil.copyfile(report["cover"], out / "cover.jpg")
    for stale in ("FAILED.md", "status.json"):
        (out / stale).unlink(missing_ok=True)
    write_success(out, spec, report, video_spec)
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Starwish 入口：需求 + 商品图 → 带货视频 MP4 + 成本报告")
    ap.add_argument("--request", required=True, help="request.json 路径（Starwish 的 /job/request.json）")
    ap.add_argument("--input-dir", required=True, help="客户上传的商品图目录")
    ap.add_argument("--output-dir", required=True, help="交付目录（只在成片校验通过时写 video.mp4）")
    ap.add_argument("--work-root", default=None, help="中间文件目录，默认读配置 OUTPUT_DIR")
    ap.add_argument("--fake", action="store_true", help="假模式：不调用付费接口，只验证流程")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    code = asyncio.run(run_job(args.request, args.input_dir, args.output_dir,
                               work_root=args.work_root or (tempfile.mkdtemp(prefix="starwish-") if args.fake else None),
                               fake=args.fake))
    print(json.dumps({"exit_code": code, "output_dir": args.output_dir,
                      "delivered": (Path(args.output_dir) / "video.mp4").is_file()}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
