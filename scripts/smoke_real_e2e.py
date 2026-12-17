#!/usr/bin/env python3
"""Headless end-to-end smoke runner driving GenerationOrchestrator directly.

WARNING: Without ``--fake``, this script calls REAL paid LLM / Kling / TTS APIs
and incurs real API charges! Always set ``--max-cost`` to bound spend.

Examples:
    # Real API smoke test (max ¥5.00, 2 clips)
    python scripts/smoke_real_e2e.py --theme "为什么很多人越自律越焦虑" --style hot_news_commentary --clips 2 --max-cost 5

    # Zero-cost local fake-pipeline dry run (real ffmpeg transitions/mixer/loudnorm/captions)
    python scripts/smoke_real_e2e.py --theme "为什么很多人越自律越焦虑" --clips 3 --choice 2 --max-cost 5 --fake
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

# Ensure repo root is importable when invoked as `python scripts/smoke_real_e2e.py`
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import config.settings as settings_mod
import layers.L3_visual.image_to_video as i2v_mod
import layers.L4_audio.cost_estimator as cost_mod
from services.generation.clip_status import ClipStatus
from services.generation.fakes import install_fake_pipeline, uninstall_fake_pipeline
from services.generation.orchestrator import GenerationOrchestrator
from services.generation.persistence import GenerationPersistence
from services.generation.quality import QualityReport
from services.generation.state import ConversationStateStore

log = logging.getLogger("smoke_real_e2e")


class _DisabledDbFactory:
    def __call__(self):
        raise RuntimeError("smoke_real_e2e runs headless without DB")


class _NoopPersistence(GenerationPersistence):
    async def _run_bounded(self, coro, *, op_name: str, default=None):
        coro.close()
        return default


class _ConsoleNotifier:
    """Minimal Notifier writing concise progress lines to stdout (no Feishu/Web)."""

    async def send_text(self, conversation_id: str, text: str) -> None:
        first_line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
        if first_line:
            print(f"[smoke] {first_line}")

    async def send_long(self, conversation_id: str, text: str, chunk: int = 3000) -> None:
        first_line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
        if first_line:
            print(f"[smoke] {first_line}")

    async def send_file(
        self,
        conversation_id: str,
        file_path: str,
        title: str = "video.mp4",
        caption: str = "",
    ) -> None:
        print(f"[smoke] output file: {title} -> {file_path}")

    async def emit_progress(
        self,
        conversation_id: str,
        stage: str,
        progress: int,
        message: str = "",
        data: dict[str, Any] | None = None,
    ) -> None:
        print(f"[smoke] [{progress:3d}%] {stage}: {message}")


def estimate_upfront_cost(clips: int, *, quality: str = "standard", duration_sec: int = 5) -> float:
    """Conservative upfront cost estimate before invoking any external API."""
    dummy = [{"duration_sec": duration_sec, "narration_segment": "字" * 20} for _ in range(max(1, clips))]
    return cost_mod.estimate_clips_total_cost(dummy, model="kling-v2-5-turbo", quality=quality)


def _cap_review_clips(review: dict[str, Any], max_clips: int) -> dict[str, Any]:
    """Truncate storyboard clips to ``max_clips`` before generation so cost stays bounded."""
    enriched = list(review.get("enriched_clips") or [])
    if len(enriched) <= max_clips:
        return review
    trimmed = enriched[:max_clips]
    review["enriched_clips"] = trimmed
    review["total_clips"] = len(trimmed)
    plan = dict(review.get("plan") or {})
    if isinstance(plan.get("clips"), list):
        plan["clips"] = list(plan["clips"])[:max_clips]
    plan["total_duration_sec"] = sum(int(c.get("duration_sec", 5) or 5) for c in trimmed)
    review["plan"] = plan
    review["plan_duration_sec"] = float(plan["total_duration_sec"])
    narration_parts = [str(c.get("narration_segment") or "").strip() for c in trimmed if c.get("narration_segment")]
    if narration_parts:
        review["narration_text"] = "".join(narration_parts)
    return review


async def run_smoke(
    *,
    theme: str,
    style: str = "hot_news_commentary",
    clips: int = 2,
    choice: int = 1,
    max_cost: float = 5.0,
    output_dir: str | None = None,
    fake: bool = False,
) -> dict[str, Any]:
    if clips < 1:
        raise ValueError("--clips 必须 >= 1")
    if max_cost <= 0:
        raise ValueError("--max-cost 必须 > 0")

    upfront_est = estimate_upfront_cost(clips)
    if upfront_est > max_cost:
        raise RuntimeError(
            f"预估成本 ¥{upfront_est:.2f} 超过上限 --max-cost ¥{max_cost:.2f}，已拒绝运行。"
            f"（可调低 --clips 或提高 --max-cost）"
        )

    settings = settings_mod.get_settings()
    orig_output_dir = settings.output_dir
    if output_dir:
        out_path = Path(output_dir).expanduser().resolve()
        out_path.mkdir(parents=True, exist_ok=True)
        settings.output_dir = out_path

    if fake:
        install_fake_pipeline(force=True)
    else:
        print(
            f"[smoke] WARNING: 即将调用真实外部 API（选题={theme!r}, 风格={style}, 最多 {clips} 段, 成本上限 ¥{max_cost:.2f}）"
        )

    conv_id = f"smoke:{uuid.uuid4().hex[:10]}"
    store = ConversationStateStore(session_factory=_DisabledDbFactory(), db_timeout_sec=0.05)
    orch = GenerationOrchestrator(
        state_store=store,
        notifier=_ConsoleNotifier(),
        persistence=_NoopPersistence(session_factory=_DisabledDbFactory()),
    )

    try:
        await store.save(conv_id, style_name=style, character_key="", skill_id="")
        evaluation = await orch.start_script(
            conv_id,
            "vertical",
            theme,
            style_name=style,
            vertical_key=style,
        )
        if not evaluation or not evaluation.get("plans"):
            raise RuntimeError("写稿阶段未返回可用方案")

        plans = evaluation["plans"]
        selected_choice = max(1, min(int(choice), len(plans)))
        review = await orch.prepare_storyboard(conv_id, choice=selected_choice)
        if not review:
            raise RuntimeError(f"准备分镜失败（choice={selected_choice}）")

        review = _cap_review_clips(review, clips)
        enriched_clips = review["enriched_clips"]
        plan_quality = str((review.get("plan") or {}).get("quality") or "standard")
        # priced for the provider that will actually run (the old line always used Turbo's price,
        # so a 4.0 Flash plan of ~¥47 was shown as ¥8)
        from services.generation import cost as gen_cost

        est_cost = gen_cost.estimate_plan_cost(enriched_clips, review.get("video_provider")).total
        if est_cost > max_cost:
            raise RuntimeError(
                f"分镜实际预估成本 ¥{est_cost:.2f}（{len(enriched_clips)} 段，{plan_quality}）"
                f"超过上限 --max-cost ¥{max_cost:.2f}，已在调用视频生成前拒绝运行。"
            )

        print(
            f"[smoke] 分镜就绪：{len(enriched_clips)} 段，预估成本 ¥{est_cost:.2f} <= 上限 ¥{max_cost:.2f}"
        )

        total_clips = len(enriched_clips)
        for idx in range(total_clips):
            await orch.generate_next_clip(conv_id, review, start_index=idx)
            st_after = await store.get(conv_id)
            review = st_after.payload.get("pending_visual_clip_review") or review
            cur_clip = review["enriched_clips"][idx]
            cur_clip["status"] = ClipStatus.LOCKED.value
            cur_clip["locked_at"] = datetime.now().isoformat(timespec="seconds")
            cur_path = review.get("current_clip_path") or ""

            if idx + 1 < total_clips:
                try:
                    tail_out = os.path.join(review["output_dir"], f"tail_{cur_clip['clip_no']:02d}.png")
                    if cur_path:
                        i2v_mod.extract_last_frame(cur_path, tail_out)
                        review["prev_tail_frame"] = tail_out
                except Exception as exc:
                    review["prev_tail_frame"] = None
                    qr = QualityReport.from_dict(review.get("quality_report"))
                    qr.warn(
                        "TAIL_FRAME_FAILED",
                        f"第 {cur_clip['clip_no']} 段抽尾帧失败，下一段将回退为重新文生图首帧",
                        {"clip_no": cur_clip["clip_no"], "error": str(exc)[:200]},
                    )
                    review["quality_report"] = qr.to_dict()
            await store.save(conv_id, pending_visual_clip_review=review)

        final_res = await orch.finalize(conv_id, review) or {}
        video_path = final_res.get("video_path") or ""
        if not video_path or not os.path.isfile(video_path):
            raise RuntimeError("后期合成未产出成片文件")

        qr_dict = final_res.get("quality_report") or {}
        qr = QualityReport.from_dict(qr_dict)
        qr.metric("estimated_cost_cny", est_cost)
        qr.metric("mode", "fake" if fake else "real")
        qr.metric("theme", theme)
        qr.metric("style", style)

        out_folder = Path(video_path).parent
        qr_json_path = out_folder / "quality_report.json"
        qr_md_path = out_folder / "quality_report.md"
        qr_json_path.write_text(
            json.dumps(qr.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        qr_md_path.write_text(qr.to_markdown() + "\n", encoding="utf-8")

        return {
            "video_path": str(Path(video_path).resolve()),
            "quality_report_json": str(qr_json_path.resolve()),
            "quality_report_md": str(qr_md_path.resolve()),
            "estimated_cost_cny": est_cost,
            "quality_report": qr.to_dict(),
        }
    finally:
        await store.delete(conv_id)
        if fake:
            uninstall_fake_pipeline()
        settings.output_dir = orig_output_dir


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="端到端成片冒烟脚本（不经飞书和 Web，直接驱动 GenerationOrchestrator）。"
    )
    parser.add_argument("--theme", required=True, help="视频选题 / 主题")
    parser.add_argument(
        "--style",
        default="hot_news_commentary",
        help="风格模板名（默认: hot_news_commentary）",
    )
    parser.add_argument(
        "--clips",
        type=int,
        default=2,
        help="最多生成的片段数（默认: 2）",
    )
    parser.add_argument(
        "--choice",
        type=int,
        default=1,
        help="选用的脚本方案序号（从 1 开始，默认: 1）",
    )
    parser.add_argument(
        "--max-cost",
        type=float,
        default=5.0,
        help="预估成本上限（元），超过上限立即拒绝运行（默认: 5.0）",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="可选：指定产物输出根目录（默认使用 settings.output_dir）",
    )
    parser.add_argument(
        "--fake",
        action="store_true",
        help="使用本地假管线模式（不花钱，仍真实执行转场/混音/响度/字幕）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_arg_parser().parse_args(argv)
    try:
        res = asyncio.run(
            run_smoke(
                theme=args.theme,
                style=args.style,
                clips=args.clips,
                choice=args.choice,
                max_cost=args.max_cost,
                output_dir=args.output_dir,
                fake=args.fake,
            )
        )
    except Exception as exc:
        print(f"[smoke] ERROR: {exc}", file=sys.stderr)
        return 2

    print("\n=== 冒烟运行完成 ===")
    print(f"成片路径:          {res['video_path']}")
    print(f"质量报告 (JSON):   {res['quality_report_json']}")
    print(f"质量报告 (MD):     {res['quality_report_md']}")
    print(f"预估成本:          ¥{res['estimated_cost_cny']:.2f}")
    warnings = res["quality_report"].get("warnings") or []
    print(f"降级告警数:        {len(warnings)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
