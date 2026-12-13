"""SQLAlchemy 2 模型。

本单交付表：guest_authorizations（嘉宾授权书）、authorization_expiry_run（过期扫描运行记录）。
依赖方桩表：podcast_episode（真实表由节目工单维护，本单只按其字段契约建桩，用于算"受影响的已发布节目"）。

统一约定：id(UUID)、org_id、site_id、created_at、created_by、updated_at、deleted_at（软删除）。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.config import USAGE_CHANNELS

STATUS_DRAFT = "draft"
STATUS_SIGNED = "signed"
STATUS_REVOKED = "revoked"
STATUS_EXPIRED = "expired"
AUTHORIZATION_STATUSES: tuple[str, ...] = (STATUS_DRAFT, STATUS_SIGNED, STATUS_REVOKED, STATUS_EXPIRED)

EPISODE_DRAFT = "draft"
EPISODE_SCHEDULED = "scheduled"
EPISODE_PUBLISHED = "published"
EPISODE_ARCHIVED = "archived"
EPISODE_STATUSES: tuple[str, ...] = (
    EPISODE_DRAFT,
    EPISODE_SCHEDULED,
    EPISODE_PUBLISHED,
    EPISODE_ARCHIVED,
)


class Base(DeclarativeBase):
    pass


def _in_list(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({joined})"


class OrgScopedMixin:
    """业务表公共列。created_by 允许为空：定时任务写入的行没有操作人。"""

    id: Mapped[uuid.UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(PgUUID(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GuestAuthorization(OrgScopedMixin, Base):
    """嘉宾授权书。

    状态机：draft → signed →（revoked | expired）；draft 也可直接撤销。
    expired 只由每日扫描任务写入，接口不能手工置位，避免"过期"被当成一种编辑动作。
    valid_until 为空表示长期授权，不参与过期扫描。
    """

    __tablename__ = "guest_authorizations"

    guest_display_name: Mapped[str] = mapped_column(String(80), nullable=False)
    member_company_id: Mapped[uuid.UUID | None] = mapped_column(PgUUID(as_uuid=True), nullable=True)
    scope_voice: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    scope_portrait: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    scope_program: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    usage_channels: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]"), default=list
    )
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    file_asset_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=STATUS_DRAFT)
    revoked_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(PgUUID(as_uuid=True), nullable=True)
    expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "scope_voice OR scope_portrait OR scope_program",
            name="ck_guest_auth_scope_any",
        ),
        CheckConstraint(
            "cardinality(usage_channels) > 0",
            name="ck_guest_auth_channels_nonempty",
        ),
        CheckConstraint(
            "usage_channels <@ ARRAY["
            + ", ".join(f"'{c}'" for c in USAGE_CHANNELS)
            + "]::text[]",
            name="ck_guest_auth_channels_allowed",
        ),
        CheckConstraint(
            "valid_until IS NULL OR valid_until >= valid_from",
            name="ck_guest_auth_valid_range",
        ),
        CheckConstraint(
            _in_list("status", AUTHORIZATION_STATUSES),
            name="ck_guest_auth_status",
        ),
        CheckConstraint(
            "status <> 'signed' OR (signed_at IS NOT NULL AND file_asset_key IS NOT NULL)",
            name="ck_guest_auth_signed_complete",
        ),
        CheckConstraint(
            "status <> 'revoked' OR (revoked_reason IS NOT NULL AND revoked_at IS NOT NULL)",
            name="ck_guest_auth_revoked_complete",
        ),
        CheckConstraint(
            "status <> 'expired' OR expired_at IS NOT NULL",
            name="ck_guest_auth_expired_complete",
        ),
        Index("ix_guest_auth_org_status_until", "org_id", "status", "valid_until"),
        Index("ix_guest_auth_org_created", "org_id", "created_at"),
        Index("ix_guest_auth_org_guest", "org_id", "guest_display_name"),
        Index("ix_guest_auth_member_company", "org_id", "member_company_id"),
        # 每日扫描只扫 signed 且 valid_until 非空的未删行，用部分索引把扫描成本压在授权书总量的一小部分上
        Index(
            "ix_guest_auth_due",
            "valid_until",
            postgresql_where=text(
                "status = 'signed' AND valid_until IS NOT NULL AND deleted_at IS NULL"
            ),
        ),
    )

    @property
    def file_available(self) -> bool:
        """接口里给前端用的派生字段：已撤销的授权书不再提供扫描件下载。"""
        return bool(self.file_asset_key) and self.status != STATUS_REVOKED

    def __repr__(self) -> str:
        return f"<GuestAuthorization {self.id} status={self.status} valid_until={self.valid_until}>"


class PodcastEpisode(OrgScopedMixin, Base):
    """节目（依赖方桩表）。

    对接点：真实表由节目工单（S6-POD-00x）维护，本表只保证字段契约：
    status='published' 的节目在嘉宾授权过期/撤销时需要被通知下架或补签。
    真实字段接入时不改本单查询逻辑，只换表来源。
    """

    __tablename__ = "podcast_episode"

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=EPISODE_DRAFT)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    guest_authorization_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("guest_authorizations.id", ondelete="SET NULL"),
        nullable=True,
    )

    __table_args__ = (
        CheckConstraint(_in_list("status", EPISODE_STATUSES), name="ck_podcast_episode_status"),
        Index("ix_podcast_episode_auth", "guest_authorization_id", "status"),
        Index("ix_podcast_episode_org_status", "org_id", "status"),
    )


class AuthorizationExpiryRun(Base):
    """一次过期扫描的留痕，供通知工单按 run_id 取"受影响的已发布节目 ID 列表"。

    多机构一起扫时 org_id 为空；单机构扫描时记录该机构。
    """

    __tablename__ = "authorization_expiry_run"

    id: Mapped[uuid.UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID | None] = mapped_column(PgUUID(as_uuid=True), nullable=True)
    scan_date: Mapped[date] = mapped_column(Date, nullable=False)
    dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    expired_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    authorization_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(PgUUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]"), default=list
    )
    affected_episode_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(PgUUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]"), default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (Index("ix_expiry_run_org_date", "org_id", "scan_date"),)

    def __repr__(self) -> str:
        return f"<AuthorizationExpiryRun {self.id} date={self.scan_date} count={self.expired_count}>"
