"""Intake fields only. No arbitrary file paths, account switching or model options."""
from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    @field_validator("*")
    @classmethod
    def no_nul(cls, value):
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("不允许空字符")
        return value


Code = Annotated[str, Field(max_length=64, pattern=r"^[\p{Han}A-Za-z0-9_.-]*$")]
# E-commerce job IDs may be longer than internal evidence codes. Keep the full
# source identifier in both grants and briefs without widening other fields.
SourceCode = Annotated[str, Field(max_length=80, pattern=r"^(?:web-[A-Za-z0-9_-]{1,76}|[\p{Han}A-Za-z0-9_.-]{0,64})$")]
Title = Annotated[str, Field(max_length=80)]
Text = Annotated[str, Field(max_length=500)]
Money = Annotated[str, Field(pattern=r"^(?:[0-9]{1,8}(?:\.[0-9]{1,2})?)?$")]
Target = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^\x00\r\n]+$")]
Purpose = Literal["production", "service", "review", "showcase"]


def _day(value: str) -> str:
    if value and date.fromisoformat(value).isoformat() != value:
        raise ValueError("日期格式应为 YYYY-MM-DD")
    return value


class Profile(Form):
    name: str = Field(min_length=1, max_length=80)
    industry: Title = ""
    audience: Text = ""
    tone: Text = ""
    cta: Literal["visit", "none", "cart"] = "none"
    forbidden: Text = ""
    brand_id: Code = ""
    asset_scope: Text = ""


class OrderFields(Form):
    assignee_id: str = Field(default="", max_length=16)
    approver_code: Code = ""
    contact_ref: Code = ""
    product: str = Field(default="", max_length=120)
    product_id: Code = ""
    goal: Text = ""
    channel: Title = ""
    seconds: int | None = Field(default=None, ge=1, le=600)
    due_date: str = ""
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    fee_mode: Literal["", "free", "paid"] = ""
    rounds: int | None = Field(default=None, ge=0, le=99)
    budget_cny: Money = ""
    request_text: str = Field(default="", max_length=2000)
    price_cny: Money = ""
    promo_start: str = ""
    promo_end: str = ""

    _dates = field_validator("due_date", "promo_start", "promo_end")(_day)

    @field_validator("contact_ref", "approver_code")
    @classmethod
    def codes_only(cls, value):
        if re.search(r"[0-9]{11}", value.replace("-", "")):
            raise ValueError("请仅填写代号，不填联系电话")
        return value

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("请填写有效时区") from exc
        return value

    @model_validator(mode="after")
    def range_check(self):
        if self.promo_start and self.promo_end and self.promo_start > self.promo_end:
            raise ValueError("活动结束日早于开始日")
        return self


class GrantTerms(Form):
    kind: Literal["product", "brand", "scene", "prop", "manual"]
    source_id: SourceCode
    source_digest: str = Field(default="", pattern="^([a-f0-9]{64})?$")
    owner: str = Field(default="", max_length=100)
    evidence_ref: Code = ""
    expires_on: str = ""
    production: bool = False
    services: list[Target] = Field(default_factory=list, max_length=20)
    reviewers: list[Target] = Field(default_factory=list, max_length=20)
    showcase: bool = False

    _dates = field_validator("expires_on")(_day)

    @model_validator(mode="after")
    def validate_grant(self):
        if self.source_id in {"", ".", ".."} or (self.kind == "manual" and self.source_digest):
            raise ValueError("请使用有效的素材编号")
        for values in (self.services, self.reviewers):
            if len(values) != len(set(values)) or "*" in values:
                raise ValueError("请逐一指定服务或人员，勿重复或使用通配符")
        if self.production or self.services or self.reviewers or self.showcase:
            if not (self.owner and self.evidence_ref and self.expires_on):
                raise ValueError("授权必须记录权属、凭证编号和保留期限")
        return self


class Command(Form):
    workspace_id: str = Field(min_length=1, max_length=16)
    actor_id: str = Field(min_length=1, max_length=16)
    request_id: str = Field(pattern="^[A-Za-z0-9_.-]{8,64}$")
    expected_revision: int = Field(ge=0, lt=2**31-1)


class EditProfile(Command):
    profile: Profile
    source_digest: str = Field(default="", max_length=64)


class EditOrder(Command):
    fields: OrderFields
    source_digest: str = Field(default="", max_length=64)


class AddGrant(Command):
    grant: GrantTerms


class DetachGrant(Command):
    """Stop using a supplemental asset without changing its permission history."""


class Withdraw(Command):
    purposes: list[Purpose] = Field(min_length=1, max_length=4)
    reason: str = Field(min_length=1, max_length=300)
