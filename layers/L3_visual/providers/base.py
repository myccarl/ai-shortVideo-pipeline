from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class ImageResult:
    url: str
    local_path: str | None = None
    width: int = 0
    height: int = 0
    model: str = ""
    cost_usd: float | None = None
    clip_score: float | None = None
    clip_passed: bool = True
    clip_warning: str = ""
    cost_cny: float | None = None  # Provider-reported image charge, never the configured quote.


@dataclass(frozen=True)
class VideoAttempt:
    """One returned video, before candidate selection or artifact retries."""
    provider: str
    model: str
    duration_sec: float
    actual_cny: float | None
    tier: str = ""  # "" | draft | final: they have their own unit prices

    @classmethod
    def from_result(cls, result: VideoResult) -> VideoAttempt:
        return cls(result.provider, result.model, result.duration_sec,
                   None if result.cost_is_estimate else result.cost_cny, result.tier)


@dataclass
class VideoResult:
    url: str
    local_path: str | None = None
    duration_sec: float = 0
    task_id: str = ""
    model: str = ""
    cost_usd: float | None = None
    clip_score: float | None = None
    clip_passed: bool = True
    clip_warning: str = ""
    extra_attempts: int = 0
    artifact_warning: str = ""
    first_frame_source: str = ""
    # Round 2: filled by the provider registry (layers/L3_visual/providers/registry.py)
    provider: str = ""
    requested_duration_sec: int = 0
    cost_cny: float = 0.0
    has_audio: bool = False
    ref_images_used: int = 0
    # (code, message) pairs the orchestrator turns into QualityReport warnings
    provider_warnings: list = field(default_factory=list)
    # first-frame candidate scores (Round 2 Step 5): [{"path":..., "score":0.31, "picked":True}]
    first_frame_candidates: list = field(default_factory=list)
    # video candidates (Round 2 Step 5, VIDEO_CANDIDATES>1): [{"path":..., "score":0.4, "picked":True}]
    video_candidates: list = field(default_factory=list)
    # Fliq 等按用量计费的后端：区分预估与实际费用、记录实际规格与用量
    estimated_cost_cny: float = 0.0
    cost_is_estimate: bool = True      # False = cost_cny 来自接口返回的实际用量
    usage: dict = field(default_factory=dict)
    actual_spec: dict = field(default_factory=dict)
    video_attempts: list[VideoAttempt] = field(default_factory=list)
    generated_frame_count: int = 0
    # "draft" = cheap low-resolution sample, "final" = the full-resolution video made from one
    tier: str = ""
    draft_expires_at: float = 0.0      # epoch seconds; 0 = no final can be made from this video
    frame_charges_cny: list[float | None] = field(default_factory=list)  # One per generated image, including retries.


class ProviderSpecError(ValueError):
    """请求的画幅 / 分辨率 / 时长等规格该后端不支持。提交前抛出，不改规格、不换模型。"""


class ProviderNotOrderedError(RuntimeError):
    """确定没有下单，所以没有扣费：服务端明确拒绝了，或者提交之前就停了。注册表照常换下一个模型，账上记 0。"""


class ProviderPendingError(RuntimeError):
    """任务已提交（任务 ID 已保存），但查询或下载没完成。重新运行会接着这个任务，不重复提交，
    所以注册表不会对它做模型降级（否则会重复扣费）。"""

    def __init__(self, message: str = "", task_id: str = "", *, actual_cny: float | None = None) -> None:
        super().__init__(message)
        self.task_id = task_id
        self.actual_cny = actual_cny
        self.job: VideoAttempt | None = None  # 还没收回的这条视频是谁接的、什么规格，由注册表填
        self.first_frame = ""  # 它用的首帧，也由注册表填
        self.video_attempts: list[VideoAttempt] = []  # 在它之前已经失败的


# 明说内容不行的，原样再发还是不行。这类回复常常也客套一句“稍后重试”，不能因此当成临时故障。
_REFUSED = re.compile(
    r"审核(?:未|不|没|失败|拒)|未(?:能)?通过.{0,12}审|内容.{0,6}拒绝|内容安全|敏感|违规|违反|违禁|违法|不合规|风控|色情|暴力|侵权|版权|肖像|真人"
    r"|(?:修改|调整|更换).{0,6}(?:提示词|内容|图片)|(?:modify|change|revise|rephrase)\s+(?:your|the)\s+(?:prompt|input)"
    r"|content[ _-]?(?:polic|filter|check|review|security)|usage polic|violat|moderat|safety|guardrail|guideline|sensitive"
    r"|inappropriate|prohibited|illegal|not allowed|nsfw|flagged|filtered|\brejected\b|inspection|risk[ _-]?control"
    r"|copyright|infring|real[ _-]?person", re.I)
_PASSING_FAULT = re.compile(
    r"\bexpired\b|time[d-]?\s?out|overload|at capacity|temporar|service unavailable|rate limit|busy|超时|繁忙|稍后", re.I)


def failure_text(error: object, otherwise: object) -> str:
    """服务端给的失败原因。拒绝的理由有时只写在 code 里，message 只是一句客套话，所以两样都留下。"""
    if isinstance(error, dict):
        error = " ".join(str(error[k]) for k in ("code", "message") if error.get(k)) or error
    return str(error or otherwise)


class ProviderTaskFailedError(RuntimeError):
    """服务端接受了任务，后来明确回报失败 / 取消 / 过期：没有可以续接的，但不等于没有扣费
    （内容审核拦下的成片也可能计费）。没有确切金额时才预占报价，再买一次要先有剩余预算。"""

    def __init__(self, message: str, task_id: str = "", *, actual_cny: float | None = None) -> None:
        super().__init__(message)
        self.task_id = task_id
        self.actual_cny = actual_cny
        self.video_attempts: list[VideoAttempt] = []  # 到这一步为止买过的视频，由注册表和 generate_clip 填

    @property
    def transient(self) -> bool:
        """只有明说是临时故障的才值得再买一次；内容审核、参数问题和说不清的原因，原样重发结果一样。"""
        return not _REFUSED.search(str(self)) and bool(_PASSING_FAULT.search(str(self)))


class ImageProvider(ABC):
    @abstractmethod
    async def text_to_image(
        self, prompt: str, negative_prompt: str = "", aspect_ratio: str = "9:16"
    ) -> ImageResult: ...


class VideoProvider(ABC):
    @abstractmethod
    async def image_to_video(
        self,
        image_path: str,
        prompt: str,
        duration_sec: int = 5,
        aspect_ratio: str = "9:16",
        model_name: str = "standard",
    ) -> VideoResult: ...
