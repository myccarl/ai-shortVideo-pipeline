"""Input shapes only. All order, price, permission and media facts come from the server."""
from typing import Annotated, Literal

from pydantic import Field

from services.merchant.contracts import Form, SourceCode, Text, Title

Milliseconds = Annotated[int, Field(ge=0, le=600_000)]
Version = Annotated[int, Field(ge=0, lt=2**31 - 1)]
Id = Annotated[str, Field(max_length=16, pattern="^[a-zA-Z0-9_-]*$")]


class Claim(Form):
    text: Text = ""
    evidence: Text = ""
    grant_id: Id = ""


class Shot(Form):
    source: Literal["", "image", "clip", "ai"] = ""
    visual: Text = ""
    grant_id: Id = ""
    media_id: str = Field(default="", pattern="^([0-9a-f]{64})?$")
    narration: Text = ""
    caption: Text = ""
    duration_ms: Milliseconds = 0
    trim_start_ms: Milliseconds = 0
    trim_end_ms: Milliseconds = 0
    keep_audio: bool = False
    framing: Literal["", "fit", "crop"] = ""
    shortage: Literal["reject", "freeze"] = "reject"
    verified: bool = False


def default_shots():
    return [Shot(duration_ms=t) for t in (3000, 4000, 3400)]


class Draft(Form):
    path: Literal["story", "existing"] = "story"
    product: str = Field(default="", max_length=120)
    audience: Text = ""
    moment: Text = ""
    mode: Literal["local_store", "commerce", "none"] = "none"
    cta: Title = ""
    voice_mode: Literal["", "visual", "record", "provided"] = ""
    voice_grant_id: Id = ""
    opinions: str = Field(default="", max_length=2000)
    claims: list[Claim] = Field(default_factory=list, max_length=20)
    price_type: Literal["", "regular", "promo"] = ""
    unit: Title = ""
    conditions: Text = ""
    price_card: bool = False
    card_ms: Milliseconds = 0
    transition_ms: Milliseconds = 0
    tail_ms: Milliseconds = 0
    shots: list[Shot] = Field(default_factory=default_shots, max_length=3)
    existing_ref: SourceCode = ""
    existing_grant_id: Id = ""
    existing_duration_ms: Milliseconds = 0
    existing_verified: bool = False


class Preview(Form):
    workspace_id: str = Field(min_length=1, max_length=16)
    actor_id: str = Field(min_length=1, max_length=16)
    expected_revision: Version
    expected_profile_revision: Version
    expected_version: Version
    draft: Draft


class Save(Preview):
    action: Literal["save", "confirm", "cancel"]
    request_id: str = Field(pattern="^[A-Za-z0-9_.-]{8,64}$")
    preview_hash: str = Field(default="", pattern="^([a-f0-9]{64})?$")
    script_checked: bool = False
    scope_checked: bool = False
    budget_checked: bool = False
