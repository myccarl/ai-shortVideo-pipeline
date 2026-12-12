"""带货视频主流程编排。

每一步结果写入 <work_dir>/manifest.json；同一 job_id 再次运行会跳过已完成步骤（断点续跑），
不会对已生成的镜头重复调用付费接口。
"""
from __future__ import annotations

import json
import logging
import shutil
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from config.settings import get_settings
from pipeline.ecommerce_video.assemble import assemble
from pipeline.ecommerce_video.audio import synthesize_shots
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.models import ProductInput, ProductProfile, ProductScript, shot_from_dict
from pipeline.ecommerce_video.script import write_script
from pipeline.ecommerce_video.understand import understand_product
from pipeline.ecommerce_video.visual import VisualProducer

log = logging.getLogger(__name__)


class Manifest:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)


def _stage_inputs(product: ProductInput, work_dir: Path) -> ProductInput:
    """把商品图复制进作业目录，保证作业可复现、可迁移。"""
    dst = work_dir / "input"
    dst.mkdir(parents=True, exist_ok=True)
    staged = []
    for i, p in enumerate(product.image_paths):
        src = Path(p)
        if not src.is_file():
            raise FileNotFoundError(f"商品图不存在: {p}")
        target = dst / f"img{i}{src.suffix.lower() or '.jpg'}"
        if not target.exists():
            shutil.copyfile(src, target)
        staged.append(str(target))
    return ProductInput(**{**asdict(product), "image_paths": staged})


async def run_ecom_video(product: ProductInput, job_id: str | None = None,
                            bgm: str | None = None, budget: float | None = None) -> dict:
    cfg = get_settings()
    job_id = job_id or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    work_dir = Path(cfg.output_dir) / "ecommerce" / job_id
    work_dir.mkdir(parents=True, exist_ok=True)
    m = Manifest(work_dir / "manifest.json")

    if "input" in m.data:
        product = ProductInput(**m.data["input"])
    else:
        product = _stage_inputs(product, work_dir)
        m.data["input"] = asdict(product)
        m.save()

    ledger = CostLedger(budget=budget, items=m.data.get("cost", {}).get("items"))

    def checkpoint(step: str) -> None:
        m.data["cost"] = ledger.summary()
        m.data.setdefault("steps", [])
        if step not in m.data["steps"]:
            m.data["steps"].append(step)
        m.save()

    # 1. 商品理解
    if "profile" in m.data:
        profile = ProductProfile(**m.data["profile"])
    else:
        profile = await understand_product(product)
        ledger.add("llm", CostLedger.llm_cost(1 + len(product.image_paths)), "商品理解")
        m.data["profile"] = asdict(profile)
        checkpoint("understand")

    # 2. 带货脚本
    if "script" in m.data:
        sd = m.data["script"]
        script = ProductScript(hook_title=sd["hook_title"], shots=[shot_from_dict(s) for s in sd["shots"]],
                               compliance_flags=sd.get("compliance_flags", []))
    else:
        script = await write_script(product, profile)
        ledger.add("llm", CostLedger.llm_cost(), "带货脚本")
        m.data["script"] = asdict(script)
        checkpoint("script")

    def save_script(step: str) -> None:
        m.data["script"] = asdict(script)
        checkpoint(step)

    # 3. 逐镜头口播（先拿时长，再定画面长度）
    await synthesize_shots(script.shots, work_dir, ledger)
    save_script("voiceover")

    # 4~5. 首帧 + 镜头视频
    producer = VisualProducer(product, profile, work_dir, ledger)
    for s in script.shots:
        if not (s.frame_path and Path(s.frame_path).is_file()):
            s.frame_path = await producer.make_frame(s)
            save_script(f"frame{s.index}")

    shots = script.shots
    for i, s in enumerate(shots):
        if s.clip_path and Path(s.clip_path).is_file():
            continue
        later_ai = sum(1 for t in shots[i + 1:] if producer.wants_ai_motion(t) and not t.clip_path)
        reserve = later_ai * CostLedger.video_cost(5)
        dur = s.audio_duration_ms / 1000 + 0.2
        s.clip_path = await producer.make_clip(s, dur, reserve=reserve)
        save_script(f"clip{s.index}")

    # 6. 后期合成
    result = await assemble(script, product, work_dir, bgm=bgm)
    m.data["result"] = result
    checkpoint("assemble")

    report = {
        "job_id": job_id,
        "work_dir": str(work_dir),
        **result,
        "cost": ledger.summary(),
        "compliance_flags": sorted(set(profile.compliance_flags + script.compliance_flags)),
        "shots": [
            {"index": s.index, "role": s.role, "type": s.type, "narration": s.narration,
             "consistency": s.consistency_score, "attempts": s.attempts, "fallback": s.fallback}
            for s in shots
        ],
    }
    (work_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("[电商] 完成 job=%s 成本≈¥%.2f/%.0f", job_id, ledger.total, ledger.budget)
    return report
