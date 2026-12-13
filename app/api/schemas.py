"""Pydantic v2 请求/响应模型。

约束尽量放在模型层：越界数据在进入服务层之前就变成 422，服务层只处理业务状态机。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

UsageChannel = Literal["mini_program", "podcast_platforms", "official_account", "video_channel"]
CreateStatus = Literal["draft", "signed"]
Ordering = Literal["created_desc", "created_asc", "valid_until_asc", "valid_until_desc"]


def _require_aware(value: datetime | None) -> datetime | None:
    if value is not None and (value.tzinfo is None or value.utcoffset() is None):
        raise ValueError("时间必须带时区（例如 2026-12-05T10:00:00+08:00）")
    return value


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AuthorizationCreate(_StrictModel):
    guest_display_name: str = Field(min_length=1, max_length=80)
    member_company_id: uuid.UUID | None = None
    scope_voice: bool = False
    scope_portrait: bool = False
    scope_program: bool = False
    usage_channels: list[UsageChannel] = Field(min_length=1)
    valid_from: date
    valid_until: date | None = None
    signed_at: datetime | None = None
    file_asset_key: str | None = Field(default=None, max_length=512)
    status: CreateStatus = "draft"

    @field_validator("usage_channels")
    @classmethod
    def _dedupe_channels(cls, value: list[str]) -> list[str]:
        seen: list[str] = []
        for channel in value:
            if channel not in seen:
                seen.append(channel)
        return seen

    _aware = field_validator("signed_at")(_require_aware)

    @model_validator(mode="after")
    def _check_rules(self) -> "AuthorizationCreate":
        if not (self.scope_voice or self.scope_portrait or self.scope_program):
            raise ValueError("声音、肖像、节目三项使用范围至少勾选一项")
        if self.valid_until is not None and self.valid_until < self.valid_from:
            raise ValueError("valid_until 不能早于 valid_from")
        if self.status == "signed" and (self.signed_at is None or not self.file_asset_key):
            raise ValueError("置为 signed 必须同时提供 signed_at 与 file_asset_key")
        return self


class AuthorizationUpdate(_StrictModel):
    guest_display_name: str | None = Field(default=None, min_length=1, max_length=80)
    member_company_id: uuid.UUID | None = None
    scope_voice: bool | None = None
    scope_portrait: bool | None = None
    scope_program: bool | None = None
    usage_channels: list[UsageChannel] | None = Field(default=None, min_length=1)
    valid_from: date | None = None
    valid_until: date | None = None
    signed_at: datetime | None = None
    file_asset_key: str | None = Field(default=None, max_length=512)
    status: Literal["signed"] | None = None
    # 乐观锁：客户端带上读到的 updated_at，服务端不一致就 409，避免两人同时改同一份授权书
    expected_updated_at: datetime | None = None

    @field_validator("usage_channels")
    @classmethod
    def _dedupe_channels(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        seen: list[str] = []
        for channel in value:
            if channel not in seen:
                seen.append(channel)
        return seen

    _aware = field_validator("signed_at", "expected_updated_at")(_require_aware)


class RevokeRequest(_StrictModel):
    revoked_reason: str = Field(min_length=5, max_length=500)


class AuthorizationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    guest_display_name: str
    member_company_id: uuid.UUID | None
    scope_voice: bool
    scope_portrait: bool
    scope_program: bool
    usage_channels: list[str]
    valid_from: date
    valid_until: date | None
    signed_at: datetime | None
    file_asset_key: str | None
    file_available: bool
    status: str
    revoked_reason: str | None
    revoked_at: datetime | None
    revoked_by: uuid.UUID | None
    expired_at: datetime | None
    created_at: datetime
    created_by: uuid.UUID | None
    updated_at: datetime
    deleted_at: datetime | None


class AuthorizationList(BaseModel):
    items: list[AuthorizationRead]
    total: int
    page: int
    page_size: int


class FileUrlResponse(BaseModel):
    url: str
    asset_key: str
    method: Literal["GET"] = "GET"
    expires_in: int
    expires_at: datetime
    bucket: str
    region: str


class AffectedAuthorization(BaseModel):
    authorization_id: uuid.UUID
    episode_ids: list[uuid.UUID]


class ExpireScanReport(BaseModel):
    run_id: uuid.UUID
    org_id: uuid.UUID | None
    scan_date: date
    dry_run: bool
    expired_count: int
    expired_authorization_ids: list[uuid.UUID]
    affected_published_episode_ids: list[uuid.UUID]
    affected: list[AffectedAuthorization]
    scanned_at: datetime
