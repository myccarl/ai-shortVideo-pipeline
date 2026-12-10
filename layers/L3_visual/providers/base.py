from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class ImageResult:
    url: str
    local_path: str | None = None
    width: int = 0
    height: int = 0
    model: str = ""
    clip_score: float | None = None
    clip_passed: bool = True
    clip_warning: str = ""


@dataclass
class VideoResult:
    url: str
    local_path: str | None = None
    duration_sec: float = 0
    task_id: str = ""
    model: str = ""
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
