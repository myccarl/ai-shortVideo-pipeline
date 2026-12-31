"""分镜画面生产：首帧（真图/合成）→ 图生视频 → 商品一致性校验 → 重试或本地运镜兜底。"""
from __future__ import annotations

import asyncio
import logging
import math
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from config.settings import get_settings
from core.parsers import parse_json_object
from integrations.llm_client import call_glm4v_multi
from layers.L3_visual.image_to_video import image_to_video
from layers.L3_visual.text_to_image import generate_image
from layers.L3_visual.providers import registry as video_registry
from layers.L3_visual.providers.kling3 import kling40_flash_refs_to_video, kling_image30_generate
from pipeline.ecommerce_video import assets as A
from pipeline.ecommerce_video import frames as F
from pipeline.ecommerce_video import video_tasks
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.models import ProductInput, ProductProfile, Shot
from pipeline.ecommerce_video.receipt import digest

log = logging.getLogger(__name__)

_SCENE_BG_PROMPT = (
    "Photorealistic commercial product photography background, {scene}. "
    "Empty clean surface in the lower center for placing a product, nothing on it. "
    "Soft natural light, shallow depth of field, premium e-commerce ad style, vertical composition. "
    "No people, no hands, no text, no logo, no products."
)
_SCENE_BG_NEGATIVE = "people, hands, text, letters, watermark, logo, product, bottle, box, clutter"

_SCENE_REF_PROMPT = (
    "Photorealistic commercial photo of the exact product from the reference image ({appearance}), "
    "placed on {scene}. Keep the product's shape, color, label and proportions exactly the same as the reference. "
    "Soft natural light, premium e-commerce ad style. No people, no hands, no extra text."
)

_MOTION_PROMPT = {
    "push_in": "camera slowly pushes in",
    "pull_out": "camera slowly pulls back",
    "pan_left": "camera slowly pans left",
    "pan_right": "camera slowly pans right",
    "static": "camera stays still",
}
_I2V_PROMPT = (
    "Premium product commercial shot. {motion}, soft light gently sweeps across the scene, "
    "subtle background bokeh movement. The product stays completely still and unchanged: "
    "same shape, same color, same label, no deformation. No hands, no people, no new objects, no text."
)

# ── 电商新管线：服装类提示词 ──
_APPAREL_I2V_PROMPT = (
    "{motion}. The person moves naturally with a slow small step or slight sway, fabric folds move naturally, "
    "background elements such as water, leaves and light move gently. The garment stays exactly the same: "
    "same color, same cut, same seams, pockets and logo, no deformation. No text, no subtitles, no new objects."
)
_LIFESTYLE_PROMPT = (
    "Photorealistic e-commerce lifestyle photo, {scene}. The person wears exactly the garment shown in the "
    "reference image ({appearance}): same color, same cut, same details. Natural light, vertical 9:16 composition, "
    "the garment clearly visible. No text, no watermark, no logo overlay, no stickers."
)
# 方案 2：上身场景不经过文生图，直接用 4.0 Flash「只带商品参考图」生成视频
_LIFESTYLE_VIDEO_PROMPT = (
    "Vertical 9:16 lifestyle e-commerce video, {scene}. The person wears exactly the garment from @ref_1 "
    "({appearance}): same color, same cut, same seams, drawstring, zip pocket and logo. Natural walking movement, "
    "handheld cinematic camera, natural light, the garment clearly visible and in focus. "
    "No text, no subtitles, no watermark, no stickers, no other brand logos."
)
_LIFESTYLE_REF_NOTE = "The garment must match {ids} exactly; only the person, pose and environment may change."
_LIFESTYLE_NEGATIVE = "text, letters, watermark, sticker, logo overlay, extra limbs, deformed clothing, different garment color"

_CAMERA_CONTROL = {
    "push_in": {"type": "simple", "config": {"horizontal": 0, "vertical": 0, "zoom": 3, "tilt": 0, "pan": 0, "roll": 0}},
    "pull_out": {"type": "simple", "config": {"horizontal": 0, "vertical": 0, "zoom": -3, "tilt": 0, "pan": 0, "roll": 0}},
    "pan_left": {"type": "simple", "config": {"horizontal": -3, "vertical": 0, "zoom": 0, "tilt": 0, "pan": 0, "roll": 0}},
    "pan_right": {"type": "simple", "config": {"horizontal": 3, "vertical": 0, "zoom": 0, "tilt": 0, "pan": 0, "roll": 0}},
}

_CONSISTENCY_PROMPT = (
    "#1 是真实商品参考图，其余是 AI 生成视频中的画面。请判断其余画面中的商品与 #1 是否为同一件商品："
    "外形、颜色、包装/标签、比例是否一致，是否有变形、融化、多出部件、文字乱码。"
    '只输出 JSON：{"score": 0到10的数字, "issues": "主要问题，没有则为空"}'
)


def _extract_frames(video: str, out_dir: Path, n: int = 3) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
        capture_output=True, text=True,
    )
    try:
        dur = float(probe.stdout.strip())
    except ValueError:
        dur = 5.0
    paths = []
    for k in range(n):
        t = dur * (k + 0.5) / n
        p = out_dir / f"chk_{k}.jpg"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", video,
                        "-frames:v", "1", str(p)], check=True)
        paths.append(str(p))
    return paths


async def score_consistency(reference: str, images: list[str]) -> tuple[float | None, str]:
    """用视觉模型给「生成画面 vs 真实商品」打分。失败返回 (None, 原因)，调用方视为不阻断。"""
    try:
        raw = await asyncio.to_thread(call_glm4v_multi, [reference, *images], _CONSISTENCY_PROMPT)
    except Exception as e:
        log.warning("[电商] 一致性评分调用失败: %s", e)
        return None, f"评分失败: {e}"
    data = parse_json_object(raw)
    try:
        if isinstance(data.get("score"), bool):
            return None, "评分格式错误"
        return float(data.get("score")), str(data.get("issues") or "")
    except (TypeError, ValueError):
        return None, f"评分无法解析: {raw[:80]}"


def resolve_provider(provider: str | None) -> str:
    """Select a configured alternative only before dispatch. Once an adapter
    starts, a transport failure may mean a paid job was already created."""
    chain = video_registry.fallback_chain(provider)
    if len(chain) > 1:
        return next((p for p in chain if video_registry.is_available(p)), chain[0])
    return chain[0]


def clip_seconds(provider: str, duration_sec: float) -> int:
    """时长按视频模型能力取「能装下口播」的最短档。"""
    allowed = sorted(video_registry.get_capabilities(provider).durations)
    need = max(1, math.ceil(duration_sec))
    return next((d for d in allowed if d >= need), allowed[-1])


def wants_ai_motion(shot: Shot) -> bool:
    if shot.choice in ("local", "footage") or shot.type in ("cta", "part", "fit"):
        return False
    if shot.type in ("motion", "lifestyle"):
        return not shot.fallback.endswith("_fit")
    if shot.type in ("hero", "detail"):
        return shot.choice == "ai" or get_settings().product_ai_motion_for_hero
    return True


class VisualProducer:
    def __init__(self, product: ProductInput, profile: ProductProfile, work_dir: Path, ledger: CostLedger,
                 provider: str | None = None, *, checkpoint: Callable[[], None] | None = None,
                 guided: bool = False):
        self.product = product
        self.profile = profile
        self.dir = work_dir
        self.ledger = ledger
        self.cfg = get_settings()
        self.provider = resolve_provider(provider)
        self.guided = guided  # 引导模式：不自动重拍、不自动降级，停下来等人决定
        self._cutouts: dict[int, str | None] = {}
        self.checkpoint = checkpoint or (lambda: None)

    def has_video_task(self, shot: Shot) -> bool:
        return video_tasks.has_task(self.dir / "clips", shot)

    def backup_frame(self, shot: Shot) -> str:
        out = self.dir / "frames" / f"shot{shot.index:02d}.jpg"
        return A.vertical_frame(self._image(shot.image_index), self._analysis(shot.image_index).product_box, out)

    def _image(self, idx: int) -> str:
        """电商新管线：优先用抹掉角标/贴纸后的图。"""
        clean = self.profile.clean_images[idx] if idx < len(self.profile.clean_images) else ""
        return clean if clean and Path(clean).is_file() else self.product.image_paths[idx]

    def _ref(self, idx: int) -> str:
        return self._ref_asset(idx)[1]

    def _ref_asset(self, idx: int) -> tuple[str, str]:
        # Persist the actual layer passed to the adapter, including fallbacks.
        for layer, paths in (("ref", self.profile.ref_images), ("clean", self.profile.clean_images)):
            if idx < len(paths) and paths[idx] and Path(paths[idx]).is_file():
                return f"{layer}.{idx}", paths[idx]
        return f"input.{idx}", self.product.image_paths[idx]

    def _analysis(self, idx: int) -> A.ImageAnalysis:
        data = self.profile.analyses[idx] if idx < len(self.profile.analyses) else {}
        return A.ImageAnalysis(**data)

    def _cutout(self, idx: int) -> str | None:
        if idx not in self._cutouts:
            self._cutouts[idx] = F.cutout(self._image(idx), self.dir / "cutout" / f"img{idx}.png")
        return self._cutouts[idx]

    def _begin_image(self, shot: Shot, path: Path, label: str) -> bool:
        """Check the paid input before any local post-processing or retry."""
        record = shot.image_receipt
        if record:
            index = record["charge_index"]
            if (record["label"] != label or not 0 <= index < len(self.ledger.items)
                    or self.ledger.items[index].kind != "image"
                    or self.ledger.items[index].amount != record["amount"]
                    or not path.is_file() or record.get("sha256") != digest(path)):
                raise ValueError(f"镜头 {shot.index + 1} 生图结果未确认或文件已变化，请核对原图和费用")
            return False
        self.ledger.add("image", CostLedger.image_cost(), f"shot{shot.index} {label}（预估）")
        shot.image_receipt = {"label": label, "charge_index": len(self.ledger.items) - 1,
                              "amount": self.ledger.items[-1].amount}
        self.checkpoint()
        return True

    def _received_image(self, shot: Shot, path: Path) -> None:
        shot.image_receipt["sha256"] = digest(path)
        self.checkpoint()

    # ── 首帧 ────────────────────────────────────────────────────────
    async def make_frame(self, shot: Shot) -> str:
        out = self.dir / "frames" / f"shot{shot.index:02d}.jpg"
        src = self._image(shot.image_index)
        a = self._analysis(shot.image_index)
        if shot.choice == "local" and shot.type in ("scene", "lifestyle"):
            # 另存一份，不覆盖已经买过的 AI 场景图
            return A.vertical_frame(src, a.product_box, out.with_name(f"shot{shot.index:02d}_local.jpg"))
        if shot.type in ("motion", "fit"):
            return A.vertical_frame(src, a.product_box, out)
        if shot.type == "part":
            box = a.parts.get(shot.part)
            if not box:
                shot.fallback = "part_missing_fit"
                return A.vertical_frame(src, a.product_box, out)
            return A.part_frame(src, box, out)
        if shot.type == "lifestyle":
            return await self._lifestyle_frame(shot, out)
        if shot.type == "cta":
            return F.make_cta_frame(src, out)
        if shot.type == "hero":
            return F.make_hero_frame(src, out)
        if shot.type == "detail":
            return F.make_detail_frame(src, out, product_box=a.product_box)

        # scene：优先「真图抠图 + AI 空场景」合成，商品像素 100% 真实
        if not shot.image_receipt and not self.ledger.can_afford(CostLedger.image_cost()):
            log.info("[电商] 镜头%d 预算不足，scene 降级为 hero", shot.index)
            shot.fallback = "budget_hero"
            return F.make_hero_frame(src, out)

        cut = self._cutout(shot.image_index)
        if cut:
            bg = self.dir / "frames" / f"shot{shot.index:02d}_bg.jpg"
            bg.parent.mkdir(parents=True, exist_ok=True)
            if self._begin_image(shot, bg, "场景背景"):
                await generate_image(
                    prompt=_SCENE_BG_PROMPT.format(scene=shot.scene_prompt),
                    output_path=str(bg),
                    negative_prompt=_SCENE_BG_NEGATIVE,
                    aspect_ratio="9:16",
                )
                self._received_image(shot, bg)
            return F.composite_on_scene(cut, bg, out)

        # 无法抠图：用参考图生图，并校验商品是否走样
        out.parent.mkdir(parents=True, exist_ok=True)
        if self._begin_image(shot, out, "参考图场景"):
            await generate_image(
                prompt=_SCENE_REF_PROMPT.format(appearance=self.profile.appearance, scene=shot.scene_prompt),
                output_path=str(out),
                aspect_ratio="9:16",
                character_ref_path=src,
            )
            self._received_image(shot, out)
        score, issues = await score_consistency(src, [str(out)])
        if score is not None and score < self.cfg.product_consistency_threshold:
            log.warning("[电商] 镜头%d 参考图场景走样(%.1f: %s)，改用真图主视觉", shot.index, score, issues)
            shot.fallback = "ref_scene_rejected"
            return F.make_hero_frame(src, out)
        return str(out)

    def lifestyle_refs_mode(self) -> bool:
        """所选视频模型能「只带参考图」直接出视频时（4.0 Flash），上身场景不再经过文生图。"""
        return self.provider == "kling4_flash"

    async def _lifestyle_frame(self, shot: Shot, out: Path) -> str:
        """上身场景：以商品参考图生成「模特穿着」画面，走样则退回真图竖屏。"""
        src = self._image(shot.image_index)
        box = self._analysis(shot.image_index).product_box
        if self.lifestyle_refs_mode():
            # 首帧只作兜底和封面用，真正画面在 make_clip 里由 4.0 Flash 直接生成
            return A.vertical_frame(src, box, out)
        if not shot.image_receipt and not self.ledger.can_afford(CostLedger.image_cost()):
            shot.fallback = "budget_fit"
            return A.vertical_frame(src, box, out)
        ref = self._ref(shot.image_index)
        out.parent.mkdir(parents=True, exist_ok=True)
        prompt = _LIFESTYLE_PROMPT.format(scene=shot.scene_prompt, appearance=self.profile.appearance)
        if self._begin_image(shot, out, "上身场景"):
            try:
                if (self.cfg.kling_api_key or "").strip():
                    # 配了 API Key：用新版 Kling Image 3.0（旧版 kling-v1-5 已下线）
                    await kling_image30_generate(prompt, str(out), ref_image_path=ref, aspect_ratio="9:16")
                else:
                    await generate_image(
                        prompt=prompt,
                        output_path=str(out),
                        negative_prompt=_LIFESTYLE_NEGATIVE,
                        aspect_ratio="9:16",
                        character_ref_path=ref,
                    )
            except Exception as e:  # noqa: BLE001
                log.warning("[电商] 镜头%d 上身场景生成失败: %s", shot.index, e)
                shot.fallback = "lifestyle_error_fit"
                return A.vertical_frame(src, box, out)
            self._received_image(shot, out)
        score, issues = await score_consistency(ref, [str(out)])
        shot.consistency_score = score
        if score is not None and score < self.cfg.product_consistency_threshold:
            log.warning("[电商] 镜头%d 上身场景商品走样(%.1f: %s)，改用真图", shot.index, score, issues)
            shot.fallback = "lifestyle_rejected_fit"
            return A.vertical_frame(src, box, out)
        return str(out)

    # ── 动态镜头 ────────────────────────────────────────────────────
    def wants_ai_motion(self, shot: Shot) -> bool:
        return wants_ai_motion(shot)

    async def make_clip(self, shot: Shot, duration_sec: float, reserve: float = 0.0) -> str:
        """生成镜头视频。reserve：为后续镜头预留的预算。"""
        clips_dir = self.dir / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        out = clips_dir / f"shot{shot.index:02d}.mp4"
        api_dur = clip_seconds(self.provider, duration_sec)
        cost = CostLedger.video_cost(api_dur, self.provider)
        apparel = shot.type in ("motion", "lifestyle")
        refs_only = shot.type == "lifestyle" and self.lifestyle_refs_mode()

        if (shot.choice != "local" and shot.clip_receipt.get("method") != "ken_burns"
                and (self.wants_ai_motion(shot) or self.has_video_task(shot))):
            retries = max(shot.takes_allowed, 1) if self.guided else 1 + self.cfg.product_max_clip_retries
            max_attempts = max(retries, len(shot.video_tasks), 1)
            closed = ("rejected", "failed") if self.guided else ("rejected",)
            for attempt in range(1, max_attempts + 1):
                if len(shot.video_tasks) >= attempt and shot.video_tasks[attempt - 1]["state"] in closed:
                    continue
                cand = video_tasks.candidate(clips_dir, shot, attempt)
                ref_key, ref_path = self._ref_asset(shot.image_index)
                use_ref = refs_only or video_registry.get_capabilities(self.provider).max_ref_images > 0
                frame_sha = digest(shot.frame_path)
                references = {ref_key: digest(ref_path)} if use_ref else {}
                inputs = {"method": "references" if refs_only else "image_to_video", "references": references,
                          "backup_sha256" if refs_only else "first_frame_sha256": frame_sha}

                async def generate(provider: str, existing_task: str | None):
                    if refs_only and existing_task is None:
                        return await kling40_flash_refs_to_video(
                            _LIFESTYLE_VIDEO_PROMPT.format(scene=shot.scene_prompt, appearance=self.profile.appearance),
                            str(cand), ref_image_paths=[ref_path], duration_sec=api_dur, aspect_ratio="9:16",
                            ref_note=_LIFESTYLE_REF_NOTE,
                        )
                    motion = _MOTION_PROMPT.get(shot.camera, _MOTION_PROMPT["push_in"])
                    return await image_to_video(
                        image_path=shot.frame_path,
                        prompt=(_APPAREL_I2V_PROMPT if apparel else _I2V_PROMPT).format(motion=motion),
                        output_path=str(cand), duration_sec=api_dur, aspect_ratio="9:16",
                        camera_control=_CAMERA_CONTROL.get(shot.camera), provider=provider, allow_fallback=False,
                        ref_image_paths=[ref_path] if use_ref and existing_task is None else None,
                        **({"existing_task": existing_task} if existing_task is not None else {}),
                    )

                task = await video_tasks.acquire(
                    shot, cand, attempt=attempt, provider=self.provider, inputs=inputs, estimate=cost,
                    reserve=reserve, ledger=self.ledger, save=self.checkpoint, generate=generate,
                )
                if task is None:
                    break
                # The process may have exited between renaming the candidate and
                # checkpointing the selected clip. A verified move is recoverable.
                returned = cand if cand.is_file() else out
                clip_sha = task.get("clip_sha256")
                if not clip_sha or not returned.is_file() or digest(returned) != clip_sha:
                    raise ValueError(f"镜头 {shot.index + 1} 已取回的视频缺失或变更，请核对原镜和费用")
                frames = _extract_frames(str(returned), clips_dir / f"shot{shot.index:02d}_chk{attempt}")
                score, issues = await score_consistency(self._ref(shot.image_index), frames)
                shot.consistency_score = score
                if (digest(returned) != clip_sha or digest(shot.frame_path) != frame_sha
                        or references and digest(ref_path) != references[ref_key]):
                    raise ValueError(f"镜头 {shot.index + 1} 生成期间素材发生变化，请核对原镜")
                if score is None or score >= self.cfg.product_consistency_threshold:
                    if returned != out:
                        # 引导模式留着每一条，重拍得更差时可以免费换回来
                        shutil.copyfile(returned, out) if self.guided else returned.replace(out)
                    shot.clip_receipt = {**task["inputs"], "clip_sha256": clip_sha} if task["inputs"] else {}
                    if task["inputs"] == inputs:
                        shot.frame_regenerated = False
                    if shot.fallback == "inconsistent":
                        shot.fallback = ""
                    return str(out)
                log.warning("[电商] 镜头%d 第%d次商品走样（%.1f：%s）", shot.index, attempt, score, issues)
                task["state"] = "rejected"
                if self.guided:
                    shot.needs, shot.needs_note = "mismatch", issues[:200]
                else:
                    shot.fallback = "inconsistent"
                self.checkpoint()
                if self.guided:
                    return ""
            if self.guided:
                # 不自动改成慢推：钱花没花、够不够，都由人看过再定
                shot.needs = "budget" if shot.fallback == "budget_ken_burns" else shot.needs or "failed"
                shot.fallback = ""
                self.checkpoint()
                return ""

        frame_sha = digest(shot.frame_path)
        F.ken_burns(shot.frame_path, out, max(duration_sec, 1.0), shot.camera)
        if digest(shot.frame_path) != frame_sha:
            raise ValueError(f"镜头 {shot.index} 运镜期间图片发生变化，请核对原镜")
        shot.clip_receipt = {"method": "ken_burns", "clip_sha256": digest(out),
                             "first_frame_sha256": frame_sha, "references": {}}
        shot.frame_regenerated = False
        if self.wants_ai_motion(shot):
            reason = shot.fallback or "ken_burns"
            shot.fallback = reason if reason.endswith("ken_burns") else f"{reason}+ken_burns"
        return str(out)
