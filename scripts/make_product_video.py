"""命令行生成一条 AI 带货视频。

示例：
    python scripts/make_product_video.py \
        --title "便携榨汁杯 无线充电 6叶刀头" \
        --details-file data/samples/juicer.txt \
        --images data/samples/juicer_white.jpg data/samples/juicer_scene.jpg \
        --price "¥59.9" --price-note "到手价"

同一 --job-id 再次运行会断点续跑，已生成的付费镜头不会重复调用。
产物在 output/product/<job_id>/：final.mp4、cover.jpg、report.json、manifest.json 及各步中间文件。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline.product_video.models import ProductInput  # noqa: E402
from pipeline.product_video.runner import run_product_video  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description="AI 带货视频生成")
    ap.add_argument("--title", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--details", help="商品详情文本")
    g.add_argument("--details-file", help="商品详情文本文件（UTF-8）")
    ap.add_argument("--images", nargs="+", required=True, help="商品参考图，建议第一张为白底图")
    ap.add_argument("--price", default="")
    ap.add_argument("--price-note", default="")
    ap.add_argument("--cta", default="点击下方小黄车")
    ap.add_argument("--bgm", default=None, help="BGM 文件路径（可选）")
    ap.add_argument("--budget", type=float, default=None, help="单条预算（元），默认读配置")
    ap.add_argument("--job-id", default=None, help="指定作业 ID，用于断点续跑")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    details = args.details if args.details is not None else Path(args.details_file).read_text(encoding="utf-8")
    product = ProductInput(
        title=args.title, details=details, image_paths=args.images,
        price=args.price, price_note=args.price_note, cta_text=args.cta,
    )
    report = asyncio.run(run_product_video(product, job_id=args.job_id, bgm=args.bgm, budget=args.budget))
    print(json.dumps({k: report[k] for k in ("job_id", "video", "cover", "duration_sec", "cost", "shots")},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
