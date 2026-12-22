"""Immutable input snapshots for offline scene validation. No provider or account lookups."""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^\S+$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def fingerprint(value: dict) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


class Snapshot(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", revalidate_instances="always")


class Shot(Snapshot):
    shot_id: Identifier
    visual: str = Field(min_length=1, max_length=512)
    seconds: int = Field(ge=1, le=15)
    narration: str = ""


class SubjectVersion(Snapshot):
    """Lineage of the shared frame. Never interpreted as a request for extra references."""
    kind: Literal["product", "character"]
    subject_id: Identifier
    version: Identifier
    authorized: bool


class TailSource(Snapshot):
    shot_id: Identifier
    video_version: Identifier


class FirstFrame(Snapshot):
    candidate_id: Identifier
    sha256: Digest
    from_tail: TailSource | None = None


class SceneSettings(Snapshot):
    config_version: Identifier
    model: Literal["kling-3.0"] = "kling-3.0"
    region: Literal["singapore", "beijing"] = "singapore"
    resolution: Literal["720p"] = "720p"
    aspect_ratio: Literal["9:16", "16:9", "1:1"] = "9:16"
    audio: Literal["off"] = "off"
    seed: None = None  # No documented fixed seed for this endpoint.


class SceneInput(Snapshot):
    workspace_id: Identifier
    project_id: Identifier
    scene_id: Identifier
    shots: tuple[Shot, ...] = Field(min_length=2, max_length=6)
    duration: int = Field(ge=3, le=15)
    subjects: tuple[SubjectVersion, ...]
    first_frame: FirstFrame
    settings: SceneSettings

    @model_validator(mode="after")
    def check_scene(self) -> SceneInput:
        ids = {shot.shot_id for shot in self.shots}
        if len(ids) != len(self.shots):
            raise ValueError("镜头 ID 重复")
        if sum(shot.seconds for shot in self.shots) != self.duration:
            raise ValueError("逐镜时长之和须等于整场时长")
        tail = self.first_frame.from_tail
        if tail and tail.shot_id in ids:
            raise ValueError("首帧不能接续本场内部镜头")
        if any(not s.authorized for s in self.subjects):
            raise ValueError("主体未授权")
        if len({(s.kind, s.subject_id) for s in self.subjects}) != len(self.subjects):
            raise ValueError("主体版本冲突")
        return self

    @property
    def render_hash(self) -> str:
        visual = self.model_dump(mode="json", exclude={"shots": {"__all__": {"narration"}}})
        return fingerprint({"schema": "scene-visual-v1", "input": visual})

    @property
    def narration_hash(self) -> str:
        rows = [shot.model_dump(exclude={"visual"}) for shot in self.shots]
        return fingerprint({"schema": "scene-narration-v1", "shots": rows})


class ExampleRates(Snapshot):
    """Offline arithmetic only. Neither a live price nor a purchase token."""
    version: Identifier
    single_usd_per_sec: Decimal = Field(gt=0, allow_inf_nan=False)
    cny_per_usd: Decimal = Field(gt=0, allow_inf_nan=False)


def example_quote(scene: SceneInput, rates: ExampleRates) -> dict:
    """Compare video costs with the selected frame reused. Round per submission."""
    def money(seconds: int) -> str:
        amount = rates.single_usd_per_sec * rates.cny_per_usd * seconds
        return str(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    basis = {"render_hash": scene.render_hash, "rates": rates.model_dump(mode="json"),
             "schema": "video-only-reuse-first-frame-v1"}
    # A valid scene can contain shots shorter than the single-shot endpoint permits.
    supported = all(s.seconds >= 3 for s in scene.shots)
    return {
        **basis,
        "per_shot": {
            "quote_hash": fingerprint({**basis, "mode": "per_shot"}),
            "example_cny": [money(s.seconds) for s in scene.shots] if supported else None,
            "duration_supported": supported,
        },
        "whole_scene": {
            "quote_hash": fingerprint({**basis, "mode": "whole_scene"}),
            "if_same_rate_cny": money(scene.duration),
            "price_verified": False,
            "payable_cny": None,
        },
        "purchasable": False,
    }
