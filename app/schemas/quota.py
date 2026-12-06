"""Pydantic request/response models."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class QuotaUpsert(BaseModel):
    period: Literal["day", "month"]
    token_limit: int = Field(ge=0, le=10**12)
    call_limit: int = Field(ge=0, le=10**12)
    per_user_daily_tokens: int | None = Field(default=None, ge=0, le=10**12)
    warn_ratio: float = Field(default=0.8, ge=0.0, le=1.0)
    hard_reject: bool = True


class QuotaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    feature_code: str
    period: str
    token_limit: int
    call_limit: int
    per_user_daily_tokens: int | None
    warn_ratio: float
    hard_reject: bool
    created_at: datetime
    created_by: str
    updated_at: datetime


class ReserveRequest(BaseModel):
    feature_code: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.-]*$")
    user_id: str | None = Field(default=None, max_length=64)
    prompt: str = Field(default="", max_length=200_000)
    max_tokens: int = Field(ge=1, le=1_000_000)
    prompt_tokens: int | None = Field(default=None, ge=0, le=1_000_000)


class ReserveOut(BaseModel):
    reservation_id: uuid.UUID
    feature_code: str
    period: str
    window: str
    window_start: datetime
    reset_at: datetime
    reserved_tokens: int
    reserved_calls: int
    token_limit: int
    call_limit: int
    per_user_daily_tokens: int | None
    used_tokens: int
    used_calls: int
    used_user_tokens: int | None
    over_quota: bool
    warning_emitted: bool


class SettleRequest(BaseModel):
    reservation_id: uuid.UUID
    actual_prompt_tokens: int = Field(ge=0, le=1_000_000)
    actual_completion_tokens: int = Field(ge=0, le=1_000_000)


class SettleOut(BaseModel):
    reservation_id: uuid.UUID
    status: str
    reserved_tokens: int
    actual_tokens: int
    refunded_tokens: int
    used_tokens: int
    used_calls: int
    used_user_tokens: int | None
    over_quota: bool
    warning_emitted: bool


class CompleteRequest(BaseModel):
    feature_code: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.-]*$")
    user_id: str | None = Field(default=None, max_length=64)
    prompt: str = Field(default="", max_length=200_000)
    max_tokens: int = Field(ge=1, le=1_000_000)


class CompleteOut(BaseModel):
    reservation_id: uuid.UUID
    completion: str
    quota: ReserveOut
    settle: SettleOut
