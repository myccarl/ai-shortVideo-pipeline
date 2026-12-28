"""命令行生成一条电商带货视频（电商新管线 pipeline/ecommerce_video；原 make_product_video.py 不变）。

⚠️ 不带 --fake 会调用付费接口（视觉理解、写稿、文生图、图生视频、配音），请用 --budget 设上限。

示例（单张上身图做服装带货，手动标出要抹掉的角标和贴纸，0~1 相对坐标）：
    python scripts/make_ecom_video.py --fake \\
        --title "冲锋裤男秋冬加绒加厚直筒休闲运动裤" \\
        --details "加绒加厚，软壳面料，直筒版型，侧边拉链口袋，抽绳腰头" \\
        --images path/to/pants.webp --price "¥89" --price-note "到手价" \\
        --mask 0:0,0,0.25,0.15 --mask 0:0.72,0.44,0.94,0.85

同一 --job-id 再次运行会断点续跑，已生成的付费镜头不会重复调用。
产物在 output/ecommerce/<job_id>/：final.mp4、cover.jpg、report.json、clean/（去贴纸后的图）等。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline.ecommerce_video.job_lock import JobBusy  # noqa: E402
from pipeline.ecommerce_video.models import ProductInput  # noqa: E402
from pipeline.ecommerce_video.runner import run_ecom_video  # noqa: E402


def parse_mask(text: str) -> dict:
    """'0:0.1,0.2,0.3,0.4' → {"image": 0, "box": [0.1, 0.2, 0.3, 0.4]}"""
    idx, _, box = text.partition(":")
    vals = [float(v) for v in box.split(",")]
    if len(vals) != 4:
        raise argparse.ArgumentTypeError(f"--mask 格式应为 图序号:x1,y1,x2,y2，收到 {text}")
    return {"image": int(idx), "box": vals}


def main() -> None:
    ap = argparse.ArgumentParser(description="电商带货视频生成（新管线）")
    ap.add_argument("--title", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--details", help="商品详情文本")
    g.add_argument("--details-file", help="商品详情文本文件（UTF-8）")
    ap.add_argument("--images", nargs="+", required=True, help="商品参考图；服装只有一张上身图也可以")
    ap.add_argument("--price", default="")
    ap.add_argument("--price-note", default="")
    ap.add_argument("--cta", default="点击下方小黄车")
    ap.add_argument("--category", default="", choices=["", "apparel", "hard_goods"], help="品类剧本，默认自动判断")
    ap.add_argument("--mask", action="append", type=parse_mask, default=[], help="要抹掉的角标/贴纸：图序号:x1,y1,x2,y2（0~1）")
    ap.add_argument("--provider", default=None, help="视频模型：kling / kling3 / kling4_flash / fliq（Seedance 2.5）/ atlascloud …，默认读配置（可灵）")
    ap.add_argument("--bgm", default=None, help="BGM 文件路径（可选）")
    ap.add_argument("--budget", type=float, default=None, help="单条预算（元），默认读配置 PRODUCT_BUDGET_CNY")
    ap.add_argument("--job-id", default=None, help="指定作业 ID，用于断点续跑")
    ap.add_argument("--fake", action="store_true", help="假模式：不调用任何付费接口，本地预览结构和后期")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    if args.fake:
        from pipeline.ecommerce_video import fakes

        fakes.install()
    details = args.details if args.details is not None else Path(args.details_file).read_text(encoding="utf-8")
    product = ProductInput(
        title=args.title, details=details, image_paths=args.images,
        price=args.price, price_note=args.price_note, cta_text=args.cta,
        manual_overlays=args.mask, category_hint=args.category,
    )
    try:
        report = asyncio.run(run_ecom_video(product, job_id=args.job_id, bgm=args.bgm, budget=args.budget,
                                           provider=args.provider))
    except JobBusy as exc:
        ap.exit(2, f"{exc}\n")
    print(json.dumps({k: report.get(k) for k in ("job_id", "video", "cover", "duration_sec", "playbook",
                                                  "asset_warnings", "cost", "shots")},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
