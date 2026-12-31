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
from contextvars import ContextVar
from dataclasses import asdict
from pathlib import Path

from config.settings import get_settings
from core.files import replace_file
from pipeline.ecommerce_video import assets as A
from pipeline.ecommerce_video import guided as G
from pipeline.ecommerce_video.assemble import assemble
from pipeline.ecommerce_video.claims import review_claims
from pipeline.ecommerce_video.audio import synthesize_shots
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.job_lock import writer_lock
from pipeline.ecommerce_video.models import ProductInput, ProductProfile, ProductScript, shot_from_dict
from pipeline.ecommerce_video.script import write_script
from pipeline.ecommerce_video.understand import understand_product
from pipeline.ecommerce_video.visual import VisualProducer

log = logging.getLogger(__name__)

# Only the Web worker owns the source write lock and budget reservation.
# Direct CLI / Starwish resumes must not overwrite a workbench job by ID.
web_writer_job: ContextVar[str | None] = ContextVar("ecom_web_writer_job", default=None)


class Manifest:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        replace_file(tmp, self.path)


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


def prepare_assets(product: ProductInput, profile: ProductProfile, work_dir: Path) -> ProductProfile:
    """按体检结果清理每张图：叠加物抹掉 → clean/imgN.jpg；商品区域 → refs/imgN.jpg。零 API 成本。"""
    clean_dir, ref_dir = work_dir / "clean", work_dir / "refs"
    clean_dir.mkdir(parents=True, exist_ok=True)
    ref_dir.mkdir(parents=True, exist_ok=True)
    cleans, refs = [], []
    for i, src in enumerate(product.image_paths):
        a = A.ImageAnalysis(**(profile.analyses[i] if i < len(profile.analyses) else {}))
        clean = A.remove_overlays(src, a.all_overlays, clean_dir / f"img{i}.jpg")
        cleans.append(clean)
        refs.append(A.product_crop(clean, a.product_box, ref_dir / f"img{i}.jpg"))
    profile.clean_images = cleans
    profile.ref_images = refs
    log.info("[电商] 素材清理完成：%d 张，抹掉叠加物 %d 处", len(cleans),
             sum(len(A.ImageAnalysis(**a).all_overlays) for a in profile.analyses))
    return profile


async def run_ecom_video(product: ProductInput, job_id: str | None = None,
                         bgm: str | None = None, budget: float | None = None,
                         provider: str | None = None, guided: bool = False) -> dict:
    cfg = get_settings()
    job_id = job_id or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    work_dir = Path(cfg.output_dir) / "ecommerce" / job_id
    if (work_dir / "web_job.json").exists() and web_writer_job.get() != job_id:
        raise ValueError("这是工作台带货作业，请从原工作台续跑")
    work_dir.mkdir(parents=True, exist_ok=True)
    with writer_lock(work_dir):
        if (work_dir / "web_job.json").exists() and web_writer_job.get() != job_id:
            raise ValueError("这是工作台带货作业，请从原工作台续跑")
        return await _run_locked(product, job_id, work_dir, bgm, budget, provider, guided)


async def _run_locked(product: ProductInput, job_id: str, work_dir: Path, bgm: str | None,
                      budget: float | None, provider: str | None, guided: bool = False) -> dict:
    m = Manifest(work_dir / "manifest.json")

    if "input" in m.data:
        product = ProductInput(**m.data["input"])
    else:
        product = _stage_inputs(product, work_dir)
        m.data["input"] = asdict(product)
        m.save()

    ledger = CostLedger(budget=budget, items=m.data.get("cost", {}).get("items"))

    def checkpoint(step: str | None = None) -> None:
        m.data["cost"] = ledger.summary()
        m.data.setdefault("steps", [])
        if step and step not in m.data["steps"]:
            m.data["steps"].append(step)
        m.save()

    def require_llm_budget(calls: int = 1) -> None:
        if not ledger.can_afford(CostLedger.llm_cost(calls)):
            raise ValueError("预算不足，已暂停后续商品理解或文案请求")

    def charge_llm(note: str, calls: int = 1) -> None:
        # Persist each paid attempt before dispatch, even when parsing fails
        # or the next step retries it within the same run.
        require_llm_budget(calls)
        ledger.add("llm", CostLedger.llm_cost(calls), note)
        checkpoint()

    # 1. 商品理解
    if "profile" in m.data:
        profile = ProductProfile(**m.data["profile"])
    else:
        require_llm_budget(1 + len(product.image_paths))
        profile = await understand_product(product, charge=lambda n: charge_llm("商品理解", n))
        m.data["profile"] = asdict(profile)
        checkpoint("understand")

    # 1.5 素材清理（电商新管线）：抹掉角标/贴纸，裁出商品参考图
    if not (profile.clean_images and all(Path(p).is_file() for p in profile.clean_images)):
        profile = prepare_assets(product, profile, work_dir)
        m.data["profile"] = asdict(profile)
        checkpoint("assets")

    # 2. 带货脚本
    if "script" in m.data:
        sd = m.data["script"]
        script = ProductScript(hook_title=sd["hook_title"], shots=[shot_from_dict(s) for s in sd["shots"]],
                               compliance_flags=sd.get("compliance_flags", []))
    else:
        script = await write_script(product, profile, charge=lambda: charge_llm("带货脚本"))
        if guided:
            G.plan_defaults(script)
        m.data["script"] = asdict(script)
        checkpoint("script")

    def save_script(step: str | None = None) -> None:
        m.data["script"] = asdict(script)
        checkpoint(step)

    # 2.5 卖点校验（电商新管线）：无依据的卖点删改、结尾方位词统一
    if "claims" not in m.data.get("steps", []):
        m.data["claims_removed"] = await review_claims(
            script, product, charge=lambda: charge_llm("卖点校验"),
            visible=[n for n in profile.image_notes if n] if product.target_sec else None)
        save_script("claims")

    def take_decisions() -> None:
        if guided and G.apply_decisions(script, m.data, work_dir):
            save_script()
            G.clear_decisions(work_dir)

    take_decisions()

    # 3. 逐镜头口播（先拿时长，再定画面长度；引导模式的报价也按实测时长算）
    await synthesize_shots(script.shots, work_dir, ledger, checkpoint=save_script)
    save_script("voiceover")

    if guided:
        take_decisions()  # 上次停在确认之后、应用之前时，决定还在文件里
        # 出过成片的，再跑只是改台词或换镜头，价格已在收片页确认过
        if m.data.get("approved") and "result" not in m.data and G.costs_more_than_agreed(script.shots, m.data, ledger.total, provider):
            m.data.update(approved=False, requoted=True)
            save_script()
        if not m.data.get("approved"):
            raise G.NeedsDecision("quote")

    # 4~5. 首帧 + 镜头视频
    producer = VisualProducer(product, profile, work_dir, ledger, provider=provider, checkpoint=save_script,
                              guided=guided)
    shots = script.shots
    while True:
        for s in script.shots:
            if not (s.frame_path and Path(s.frame_path).is_file()):
                if not s.clip_path and s.choice != "local" and producer.has_video_task(s):
                    # A pending video has already been purchased. Use a free local
                    # placeholder for composition, never buy its opening image again.
                    s.frame_regenerated = True
                    s.frame_path = producer.backup_frame(s)
                else:
                    s.frame_regenerated = bool(s.clip_path and Path(s.clip_path).is_file())
                    s.frame_path = await producer.make_frame(s)
                save_script(f"frame{s.index}")

        for i, s in enumerate(shots):
            if s.needs or s.clip_path and Path(s.clip_path).is_file():
                continue
            later = [t for t in shots[i + 1:] if producer.wants_ai_motion(t) and not t.clip_path and not t.needs]
            reserve = (sum(G.ai_price(t, producer.provider) for t in later) if guided
                       else len(later) * CostLedger.video_cost(5, producer.provider))
            dur = s.audio_duration_ms / 1000 + 0.2
            s.clip_path = await producer.make_clip(s, dur, reserve=reserve)
            save_script(f"clip{s.index}" if s.clip_path else None)
        if not any(s.needs for s in shots):
            break
        take_decisions()  # 其他镜头还在拍的时候，人可能已经定好了
        if any(s.needs for s in shots):
            raise G.NeedsDecision("shots")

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
        "playbook": profile.playbook,
        "claims_removed": m.data.get("claims_removed", []),
        "asset_warnings": profile.asset_warnings,
        "shots": [
            {"index": s.index, "role": s.role, "type": s.type, "part": s.part, "narration": s.narration,
             "consistency": s.consistency_score, "attempts": s.attempts, "fallback": s.fallback}
            for s in shots
        ],
    }
    (work_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("[电商] 完成 job=%s 成本≈¥%.2f/%.0f", job_id, ledger.total, ledger.budget)
    return report
