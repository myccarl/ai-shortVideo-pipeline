"""Round 2: pluggable video-model capability layer.

Every image-to-video backend registers a ``ProviderCapabilities`` record and an
async generate function. Callers (``image_to_video.image_to_video`` and the A/B
script) go through :func:`generate_video`, which

1. picks the provider (explicit name → settings.visual_video_provider),
2. clamps the requested duration to what the provider accepts
   (warning ``DURATION_ADJUSTED``),
3. trims reference images to the provider's limit,
4. walks the fallback chain (settings.video_provider_fallback) on failure
   (warning ``PROVIDER_FALLBACK``),
5. stamps provider / cost / audio / refs onto the ``VideoResult``.

Capabilities marked ``verified=True`` were checked against official docs on
2026-12-10 (see docs/round2_report.md). ``price_verified=False`` means the unit
price is an estimate that must be calibrated against real bills.
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Awaitable, Callable

from config.settings import get_settings
from layers.L3_visual.providers.base import (
    ProviderPendingError,
    ProviderSpecError,
    ProviderTaskFailedError,
    VideoAttempt,
    VideoResult,
)

log = logging.getLogger(__name__)

GenerateFn = Callable[..., Awaitable[VideoResult]]


@dataclass(frozen=True)
class ProviderCapabilities:
    name: str
    label: str
    model: str
    durations: tuple[int, ...]
    max_ref_images: int = 0          # extra reference images besides the first frame
    native_audio: str = "none"       # none | optional | always
    multi_shot: bool = False
    camera_control: bool = False
    verified: bool = False           # request schema checked against official docs
    price_verified: bool = False
    doc_url: str = ""
    notes: str = ""
    experimental: bool = False
    fake: bool = False
    # True：不做时长就近取整、不裁参考图，原样交给后端校验；不支持就报错（不静默改规格）
    strict_spec: bool = False
    # Can shoot a cheap draft first and turn that very draft into a full-resolution final
    drafts: bool = False
    # Takes the picture the video has to end on, besides the opening one
    end_frame: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if d.pop("drafts"):
            d["drafts"] = {f"{t}_cny_per_sec": round(estimate_cost(self.name, 10, t) / 10, 4) for t in TIERS}
        d.pop("end_frame")  # the quote for a part already says which model shoots it
        d["durations"] = list(self.durations)
        d["min_duration"] = min(self.durations)
        d["max_duration"] = max(self.durations)
        d["cost_cny_per_sec"] = round(cost_per_sec(self.name), 4)
        if self.name == "kling3":
            # multi_shot describes the model, price_verified only the ordinary single shot.
            d["scene"] = {
                "documented": self.multi_shot, "adapter": "offline_only",
                "price_verified": False, "purchasable": False,
                "reason": "原生整场未开放，账号权限和整场价格待核实。目前仅支持逐镜生成。",
            }
        return d


@dataclass
class _Entry:
    caps: ProviderCapabilities
    fn: GenerateFn
    cost_fn: Callable[[int], float]  # duration_sec -> CNY
    available_fn: Callable[[], bool] = field(default=lambda: True)
    tier_cost_fn: Callable[[int, str], float] | None = None  # (duration_sec, tier) -> CNY
    finish_fn: GenerateFn | None = None  # draft task id -> final video


TIERS = ("draft", "final")


_REGISTRY: dict[str, _Entry] = {}


def register(
    caps: ProviderCapabilities,
    fn: GenerateFn,
    cost_fn: Callable[[int], float],
    available_fn: Callable[[], bool] | None = None,
    *,
    tier_cost_fn: Callable[[int, str], float] | None = None,
    finish_fn: GenerateFn | None = None,
) -> None:
    _REGISTRY[caps.name] = _Entry(caps=caps, fn=fn, cost_fn=cost_fn, available_fn=available_fn or (lambda: True),
                                  tier_cost_fn=tier_cost_fn, finish_fn=finish_fn)


def unregister(name: str) -> None:
    _REGISTRY.pop(name, None)


def get_capabilities(name: str | None = None) -> ProviderCapabilities:
    return _entry(name).caps


def list_providers(include_fake: bool = False) -> list[ProviderCapabilities]:
    _ensure_builtin()
    return [e.caps for e in _REGISTRY.values() if include_fake or not e.caps.fake]


def is_available(name: str) -> bool:
    _ensure_builtin()
    key = _canonical_name(name)
    e = _REGISTRY.get(key)
    return bool(e and e.available_fn())


def _canonical_name(name: str | None) -> str:
    key = (name or default_provider_name()).strip().lower()
    if key in {"openrouter_ai", "openrouter-ai"}:
        return "openrouter"
    if key in {"lxmone", "lxmone.xyz", "lxmone_xyz"}:
        return "wanyou"
    if key in {"imagine_art", "imagine-art"}:
        return "imagineart"
    return key


def default_provider_name() -> str:
    return _canonical_name(getattr(get_settings(), "visual_video_provider", "") or "kling")


def _entry(name: str | None) -> _Entry:
    _ensure_builtin()
    key = _canonical_name(name)
    if key not in _REGISTRY:
        raise KeyError(f"未知视频模型 provider: {key}（可选：{', '.join(sorted(_REGISTRY))}）")
    return _REGISTRY[key]


def clamp_duration(name: str | None, duration_sec: float | int) -> int:
    """Nearest allowed duration (ties go to the longer one so narration still fits)."""
    allowed = sorted(_entry(name).caps.durations)
    try:
        d = float(duration_sec)
    except (TypeError, ValueError):
        d = 5.0
    return min(allowed, key=lambda v: (abs(v - d), -v))


def cost_per_sec(name: str | None) -> float:
    entry = _entry(name)
    return entry.cost_fn(10) / 10.0


def _tier(caps: ProviderCapabilities, quality: str | None) -> str:
    """"draft" / "final" when this model really has them; every other quality is an ordinary video."""
    return str(quality) if caps.drafts and quality in TIERS else ""


def _price(entry: _Entry, duration: int, tier: str) -> float:
    return entry.tier_cost_fn(duration, tier) if tier and entry.tier_cost_fn else entry.cost_fn(duration)


def estimate_cost(name: str | None, duration_sec: float | int, quality: str = "") -> float:
    entry = _entry(name)
    return round(_price(entry, clamp_duration(name, duration_sec), _tier(entry.caps, quality)), 4)


def attempts_cost(attempts: list[VideoAttempt]) -> float:
    return round(sum(a.actual_cny if a.actual_cny is not None
                     else estimate_cost(a.provider, a.duration_sec, a.tier) for a in attempts), 4)


async def finish_draft(
    name: str, *, task_id: str, output_path: str, duration_sec: int, aspect_ratio: str = "9:16",
) -> VideoResult:
    """Make the full-resolution video from a draft. No fallback: another model has no such draft."""
    entry = _entry(name)
    if not entry.caps.drafts or entry.finish_fn is None:
        raise ProviderSpecError(f"{entry.caps.label} 不支持由样片出正片")
    result = await entry.finish_fn(
        task_id=task_id, output_path=output_path, duration_sec=duration_sec, aspect_ratio=aspect_ratio)
    result.provider, result.tier = entry.caps.name, "final"
    result.estimated_cost_cny = result.estimated_cost_cny or estimate_cost(name, duration_sec, "final")
    if result.cost_is_estimate and not result.cost_cny:
        result.cost_cny = result.estimated_cost_cny
    return result


def fallback_chain(primary: str | None = None) -> list[str]:
    first = (primary or default_provider_name()).strip().lower()
    raw = str(getattr(get_settings(), "video_provider_fallback", "") or "")
    chain = [first]
    for part in raw.split(","):
        p = part.strip().lower()
        if p and p not in chain:
            chain.append(p)
    return chain


async def generate_video(
    *,
    image_path: str,
    prompt: str,
    output_path: str,
    duration_sec: int = 5,
    aspect_ratio: str = "9:16",
    quality: str = "standard",
    ref_image_paths: list[str] | None = None,
    camera_control: dict | None = None,
    provider: str | None = None,
    optional_ref_image_paths: list[str] | None = None,
    allow_fallback: bool = True,
    end_image_path: str | None = None,
    existing_task: str | None = None,
    fallback_budget_cny: float = 0.0,
    on_fallback: Callable[[ProviderPendingError], Awaitable[None]] | None = None,
) -> VideoResult:
    """``optional_ref_image_paths`` (e.g. the protagonist's photo) are used only when no explicit
    references are given, trimmed to what each provider takes, and silently dropped (with a
    warning) by providers that take none — they never make a strict provider reject the job.

    ``end_image_path``: the picture the video has to end on; only models with ``end_frame`` take it.

    ``fallback_budget_cny``: what the next models may still cost after a provider took a job and
    failed it. That job may be charged all the same, so by default nothing more is bought.

    ``on_fallback``: awaited before one of them is paid, with the error this run would end in if it
    was cut off there. Whoever saves it can let the next run collect that job instead of buying more.
    """
    chain = fallback_chain(provider)
    if existing_task is not None:
        from layers.L3_visual.providers.task_receipt import RESUMABLE_PROVIDERS

        if not existing_task or _canonical_name(provider) not in RESUMABLE_PROVIDERS:
            raise ProviderPendingError("已提交的视频缺少可查询的任务号，请核对原任务和费用")
        allow_fallback = False
    if not allow_fallback:
        chain = chain[:1]
    warnings: list[tuple[str, str]] = []
    last_exc: Exception | None = None
    failed: ProviderTaskFailedError | None = None  # carries every job that was taken and failed
    for idx, name in enumerate(chain):
        try:
            entry = _entry(name)
        except KeyError as exc:
            warnings.append(("PROVIDER_UNKNOWN", str(exc)))
            last_exc = exc
            continue
        caps = entry.caps
        if end_image_path and not caps.end_frame:
            raise ProviderSpecError(f"{caps.label} 不能指定结尾画面")
        given_refs = [p for p in (ref_image_paths or []) if p]
        if not given_refs and optional_ref_image_paths:
            optional = [p for p in optional_ref_image_paths if p]
            given_refs = optional[: caps.max_ref_images]
            if optional and not given_refs:
                warnings.append((
                    "REF_IMAGES_DROPPED",
                    f"{caps.label} 不接受角色参考图，本镜只靠首帧保持人物一致",
                ))
        if caps.strict_spec:
            dur = duration_sec
            refs = given_refs
        else:
            dur = clamp_duration(name, duration_sec)
            if dur != int(round(float(duration_sec or 0))):
                warnings.append((
                    "DURATION_ADJUSTED",
                    f"{caps.label} 不支持 {duration_sec}s，已改为 {dur}s",
                ))
            refs = given_refs[: caps.max_ref_images]
        cam = camera_control if caps.camera_control else None
        tier = _tier(caps, quality)
        shot_prompt = prompt
        if camera_control and cam is None:
            move = describe_camera_move(camera_control)
            if move and move.lower() not in prompt.lower():
                shot_prompt = f"{prompt} {move}"
        job = VideoAttempt(name, caps.model, float(dur), None, tier)
        if failed:
            fallback_budget_cny -= _price(entry, int(dur), tier)
            if fallback_budget_cny < 0:
                raise failed
            if on_fallback:
                cut_off = ProviderPendingError(f"{caps.label} 接手后还没有结果")
                cut_off.job, cut_off.first_frame, cut_off.video_attempts = job, image_path, failed.video_attempts
                await on_fallback(cut_off)
        try:
            result = await entry.fn(
                image_path=image_path,
                prompt=shot_prompt,
                output_path=output_path,
                duration_sec=dur,
                aspect_ratio=aspect_ratio,
                quality="standard" if quality in TIERS and not tier else quality,
                ref_image_paths=refs,
                camera_control=cam,
                **({"end_image_path": end_image_path} if end_image_path else {}),
                **({"existing_task": existing_task} if existing_task is not None else {}),
            )
        except (ProviderSpecError, ProviderPendingError) as exc:
            # 规格不支持：照实报给调用方，不换模型；任务已提交未完成：换模型会重复扣费
            exc.video_attempts = failed.video_attempts if failed else []
            if isinstance(exc, ProviderPendingError):
                exc.job, exc.first_frame = replace(job, actual_cny=exc.actual_cny), image_path
            raise
        except Exception as exc:  # noqa: BLE001 - every provider failure goes to the next one
            last_exc = exc
            log.warning("[registry] provider=%s 失败：%s", name, exc)
            if isinstance(exc, ProviderTaskFailedError):
                if exc.actual_cny is not None:
                    job = replace(job, actual_cny=exc.actual_cny)
                    # A larger invoice consumes spare budget. A refund does not authorize extra orders.
                    fallback_budget_cny -= max(0, exc.actual_cny - _price(entry, int(dur), tier))
                exc.video_attempts = [*(failed.video_attempts if failed else []), job]
                failed = exc
                if not exc.transient:
                    raise
            if idx + 1 < len(chain):
                warnings.append((
                    "PROVIDER_FALLBACK",
                    f"{caps.label} 生成失败（{str(exc)[:120]}），改用 {chain[idx + 1]}",
                ))
            continue
        result.provider = name
        result.tier = tier
        result.requested_duration_sec = int(round(float(duration_sec or 0)))
        if result.cost_is_estimate and not result.cost_cny:
            result.cost_cny = round(_price(entry, int(dur), tier), 4)
        if not result.estimated_cost_cny:
            result.estimated_cost_cny = round(_price(entry, int(dur), tier), 4)
        if not result.ref_images_used:
            result.ref_images_used = len(refs)
        if caps.native_audio == "always":
            result.has_audio = True
        result.provider_warnings = list(result.provider_warnings or []) + warnings
        if failed:
            result.video_attempts = [*failed.video_attempts, VideoAttempt.from_result(result)]
            result.cost_cny = round(result.cost_cny + attempts_cost(failed.video_attempts), 4)
            result.cost_is_estimate = any(a.actual_cny is None for a in result.video_attempts)
        return result
    if failed:
        raise failed
    raise RuntimeError(f"所有视频模型都失败了（{' → '.join(chain)}）：{last_exc}") from last_exc


# ── built-in providers ──────────────────────────────────────────────────────

_BUILTIN_DONE = False


def _openrouter_cost(d: int) -> float:
    """Estimate used when OpenRouter does not report usage.cost (unverified per-second price)."""
    cfg = get_settings()
    rate = float(getattr(cfg, "openrouter_usd_per_sec", 0.10) or 0.0)
    return rate * float(getattr(cfg, "usd_cny_rate", 7.2) or 7.2) * d


def _usd(rate_attr: str) -> Callable[[int], float]:
    def fn(d: int) -> float:
        cfg = get_settings()
        return float(getattr(cfg, rate_attr)) * float(cfg.usd_cny_rate) * d
    return fn


def _kling30_cost(d: int) -> float:
    cfg = get_settings()
    rate = cfg.kling30_audio_usd_per_sec if cfg.kling30_native_audio else cfg.kling30_usd_per_sec
    return float(rate) * float(cfg.usd_cny_rate) * d


def _kling40_flash_cost(d: int) -> float:
    cfg = get_settings()
    cny = float(getattr(cfg, "kling40_flash_cny_per_sec", 0) or 0)
    if cny > 0:  # 国内站人民币价
        return cny * d
    return float(cfg.kling40_flash_usd_per_sec) * float(cfg.usd_cny_rate) * d


def _kling_legacy_cost(d: int) -> float:
    # 官方定价页：Kling 2.5 Turbo 720p $0.042/s。飞书片段消息里的费用仍用旧的 cost_estimator，不受影响。
    cfg = get_settings()
    return float(cfg.kling25_usd_per_sec) * float(cfg.usd_cny_rate) * d


def _cny_per_sec(attr: str) -> Callable[[int], float]:
    def fn(d: int) -> float:
        return float(getattr(get_settings(), attr)) * d
    return fn


def _legacy_adapter(get_fn: Callable[[], Callable[..., Awaitable[VideoResult]]]) -> GenerateFn:
    """Wrap old provider functions that take character_ref_path instead of ref_image_paths.

    The function is looked up at call time so tests can monkeypatch the provider module.
    """

    async def wrapped(**kw: Any) -> VideoResult:
        refs = kw.pop("ref_image_paths", None) or []
        kw["character_ref_path"] = refs[0] if refs else None
        return await get_fn()(**kw)

    return wrapped


def _has(attr: str) -> Callable[[], bool]:
    return lambda: bool(str(getattr(get_settings(), attr, "") or "").strip())


_NATIVE_MOVES = {
    "down_back": "the camera tilts down while pulling back",
    "forward_up": "the camera moves forward while tilting up",
    "right_turn_forward": "the camera turns right while moving forward",
    "left_turn_forward": "the camera turns left while moving forward",
}
_SIMPLE_MOVES = {
    # config key: (word for a positive value, word for a negative value)
    "zoom": ("pushes in", "pulls back"),
    "horizontal": ("trucks right", "trucks left"),
    "vertical": ("cranes up", "cranes down"),
    "pan": ("pans right", "pans left"),
    "tilt": ("tilts up", "tilts down"),
    "roll": ("rolls clockwise", "rolls counter-clockwise"),
}


def describe_camera_move(camera_control: dict | None) -> str:
    """The camera move as prompt words, for models without a camera_control parameter
    (Kling 3.0 and most others), so the planned move is not silently lost."""
    from layers.L3_visual.providers.kling_v3 import normalize_camera_control

    cam = normalize_camera_control(camera_control)
    if not cam:
        return ""
    if cam.get("type") in _NATIVE_MOVES:
        return f"{_NATIVE_MOVES[cam['type']].capitalize()}."
    moves = []
    for key, (pos, neg) in _SIMPLE_MOVES.items():
        try:
            v = float((cam.get("config") or {}).get(key) or 0)
        except (TypeError, ValueError):
            continue
        if v:
            pace = "smoothly" if abs(v) >= 5 else "slowly"
            moves.append(f"{pos if v > 0 else neg} {pace}")
    return f"The camera {' and '.join(moves)}." if moves else ""


def _ensure_builtin() -> None:
    global _BUILTIN_DONE
    if _BUILTIN_DONE:
        return
    _BUILTIN_DONE = True

    from layers.L3_visual.providers import (
        atlascloud,
        fliq,
        imagineart,
        kling3,
        kling_v3,
        loopling,
        muapi,
        openrouter,
        uberllm,
        wanyou,
    )

    async def _kling_legacy(**kw: Any) -> VideoResult:
        kw.pop("ref_image_paths", None)
        return await kling_v3.image_to_video(character_ref_path=None, **kw)

    async def _kling30(**kw: Any) -> VideoResult:
        return await kling3.kling30_image_to_video(**kw)

    async def _kling40_flash(**kw: Any) -> VideoResult:
        return await kling3.kling40_flash_image_to_video(**kw)

    register(
        ProviderCapabilities(
            name="kling",
            label="可灵 2.5 Turbo（旧版接口）",
            model="kling-v2-5-turbo",
            durations=(5, 10),
            camera_control=True,
            verified=True,
            price_verified=True,
            doc_url="https://kling.ai/document-api/api/video/2-5-turbo",
            notes="现有生产路径；AK/SK 鉴权；单价按官方定价页 720p $0.042/s（飞书片段消息里的费用仍是旧估算）",
        ),
        _kling_legacy,
        _kling_legacy_cost,
        _has("kling_access_key"),
    )
    register(
        ProviderCapabilities(
            name="kling3",
            label="可灵 3.0",
            model="kling-3.0",
            durations=kling3.KLING30_DURATIONS,
            native_audio="optional",
            multi_shot=True,
            end_frame=True,
            verified=True,
            price_verified=True,
            doc_url="https://kling.ai/document-api/api/video/3-0-omni/image-to-video",
            notes="新版接口使用 API Key 鉴权。多参考需 Element，暂未接入。",
        ),
        _kling30,
        _kling30_cost,
        _has("kling_api_key"),
    )
    register(
        ProviderCapabilities(
            name="kling4_flash",
            label="可灵 4.0 Flash（Omni）",
            model="kling-4.0-flash",
            durations=kling3.KLING40_FLASH_DURATIONS,
            max_ref_images=kling3.KLING40_FLASH_MAX_IMAGES - 1,
            native_audio="always",
            verified=True,
            price_verified=True,
            doc_url="https://kling.ai/document-api/api/video/4-0-flash/video-omni",
            notes="首帧 + 最多 9 张参考图；只有 720p；总是生成原生音频",
        ),
        _kling40_flash,
        _kling40_flash_cost,
        _has("kling_api_key"),
    )
    register(
        ProviderCapabilities(
            name="atlascloud",
            label="Seedance 2.0 Fast（Atlas Cloud）",
            model="bytedance/seedance-2.0-fast/image-to-video",
            durations=tuple(range(4, 16)),
            native_audio="optional",
            verified=True,
            price_verified=False,
            doc_url="https://www.atlascloud.ai/docs/more-models/bytedance/seedance-2.0-image-to-video/generateVideo",
            notes="i2v 只接受首帧/尾帧；多参考图需走 reference-to-video（不带首帧，未接入）",
        ),
        _legacy_adapter(lambda: atlascloud.image_to_video),
        _usd("atlascloud_usd_per_sec"),
        _has("atlascloud_api_key"),
    )
    register(
        ProviderCapabilities(
            name="muapi",
            label="Seedance 2.0（MuAPI 中转）",
            model="seedance-2-image-to-video-fast",
            durations=tuple(range(4, 16)),
            native_audio="optional",
            verified=False,
            notes="中转商文档未核实",
        ),
        _legacy_adapter(lambda: muapi.image_to_video),
        _cny_per_sec("muapi_cny_per_sec"),
        _has("muapi_api_key"),
    )
    register(
        ProviderCapabilities(
            name="uberllm",
            label="Seedance 2.0（UberLLM 中转）",
            model="bytedance/seedance-2-0-fast-image-to-video",
            durations=(5, 10),
            native_audio="optional",
            verified=False,
            notes="中转商文档未核实；实际时长档位以接口 options 为准",
        ),
        _legacy_adapter(lambda: uberllm.image_to_video),
        _cny_per_sec("uberllm_cny_per_sec"),
        _has("uberllm_api_key"),
    )
    register(
        ProviderCapabilities(
            name="fliq",
            label="Seedance 2.5（Fliq）",
            model=fliq.SEEDANCE25_MODEL,
            durations=fliq.DURATIONS,
            native_audio="optional",
            verified=True,
            price_verified=True,
            strict_spec=True,
            drafts=True,
            end_frame=True,
            doc_url="https://letsfliq.com/models/seedance-2.5",
            notes=(
                "首帧图生视频；输出画幅跟随首帧图（ratio=adaptive），提交前校验画幅/分辨率/时长，不支持即报错；"
                "任务 ID 落盘，查询/下载失败重跑时续接原任务；每秒单价为官方估算，实际按 usage.completion_tokens 计费"
            ),
        ),
        fliq.seedance25_image_to_video,
        lambda d: fliq.estimate_cost_cny(d),
        _has("fliq_api_key"),
        tier_cost_fn=lambda d, tier: fliq.estimate_cost_cny(d, fliq.TIER_RESOLUTION[tier]),
        finish_fn=fliq.seedance25_finish_draft,
    )
    register(
        ProviderCapabilities(
            name="openrouter",
            label="OpenRouter（多模型聚合）",
            model=openrouter.DEFAULT_VIDEO_MODEL,
            durations=tuple(range(1, 31)),
            native_audio="optional",
            verified=True,
            price_verified=False,
            strict_spec=True,
            doc_url="https://openrouter.ai/docs/guides/overview/multimodal/video-generation",
            notes=(
                "统一 /api/v1/videos 聚合接口（按模型 /videos/models 校验时长/分辨率/画幅，不支持即报错）；"
                "任务 ID 落盘，轮询/下载失败重跑时续接原任务；记录 OpenRouter 返回的 usage.cost，不套用可灵估算"
            ),
        ),
        _legacy_adapter(lambda: openrouter.image_to_video),
        _openrouter_cost,
        _has("openrouter_api_key"),
    )
    async def _wanyou_video(**kw: Any) -> VideoResult:
        return await wanyou.image_to_video(**kw)

    register(
        ProviderCapabilities(
            name="wanyou",
            label="万有引力 API（lxmone.xyz 多模型聚合）",
            model=wanyou.DEFAULT_VIDEO_MODEL,
            durations=tuple(range(4, 16)),
            max_ref_images=4,
            native_audio="optional",
            verified=True,
            price_verified=False,
            strict_spec=True,
            doc_url="https://lxmone.xyz/docs",
            notes=(
                "支持 Seedance 2.5/2.0、Wan 3.0、MiniMax H3 多模型统一接入（/api/v1/docs/model-catalog 动态发现可用模型）；"
                "Seedance 2.5 支持首帧+多参考图 assets 绑定；任务 ID 落盘，轮询/下载失败重跑时续接原任务"
            ),
        ),
        _wanyou_video,
        _cny_per_sec("wanyou_cny_per_sec"),
        _has("wanyou_api_key"),
    )

    async def _imagineart_video(**kw: Any) -> VideoResult:
        return await imagineart.image_to_video(**kw)

    register(
        ProviderCapabilities(
            name="imagineart",
            label="ImagineArt（Seedance / Kling 等多模型聚合）",
            model=imagineart.DEFAULT_VIDEO_MODEL,
            durations=imagineart.DURATIONS,
            native_audio="optional",
            verified=False,
            price_verified=False,
            strict_spec=True,
            doc_url="https://platform.imagine.art/docs",
            notes=(
                "首帧图生视频，默认 seedance-2.0-frames，可在 IMAGINE_VIDEO_MODEL 换 Kling 等同 key 模型；"
                "按 GET /models 声明的 inputs 组装请求，不支持的规格直接报错；任务 ID 落盘，轮询/下载失败重跑时续接原任务；"
                "单价为保守估算（默认 720p 按 $0.13/秒预留，未经真实账单校准，按账单校准 IMAGINE_USD_PER_SEC）"
            ),
        ),
        _imagineart_video,
        _usd("imagine_usd_per_sec"),
        _has("imagine_api_key"),
    )

    async def _loopling_video(**kw: Any) -> VideoResult:
        return await loopling.image_to_video(**kw)

    register(
        ProviderCapabilities(
            name="loopling",
            label="loopling（Seedance / Kling 等多模型）",
            model=loopling.DEFAULT_VIDEO_MODEL,
            durations=loopling.DURATIONS,
            native_audio="optional",
            verified=True,
            price_verified=False,
            strict_spec=True,
            doc_url="https://loopling.ai/developers/docs/create-video-generation",
            notes=(
                "首帧图生视频，默认 seedance-2.0-mini，可在 LOOPLING_VIDEO_MODEL 换同 key 的其他模型；不支持的规格直接报错；"
                "订单连同幂等键在提交前落盘，回信丢了或中断后重跑续接原单，换 key、改镜头都不会重复下单；"
                "按 LOOPLING_USD_PER_SEC 预留，公开价高于它时不提交，完成后记录接口返回的实际费用"
            ),
        ),
        _loopling_video,
        _usd("loopling_usd_per_sec"),
        _has("loopling_api_key"),
    )
