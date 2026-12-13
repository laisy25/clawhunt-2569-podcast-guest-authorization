"""guest_authorizations / podcast_episode(桩) / authorization_expiry_run

Revision ID: 0001_guest_authorizations
Revises:
Create Date: 2026-12-05
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_guest_authorizations"
down_revision = None
branch_labels = None
depends_on = None

CHANNELS = ("mini_program", "podcast_platforms", "official_account", "video_channel")
STATUSES = ("draft", "signed", "revoked", "expired")
EPISODE_STATUSES = ("draft", "scheduled", "published", "archived")


def _check_in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "guest_authorizations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("guest_display_name", sa.String(80), nullable=False),
        sa.Column("member_company_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("scope_voice", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("scope_portrait", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("scope_program", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "usage_channels",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("file_asset_key", sa.String(512), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("revoked_reason", sa.String(500), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "scope_voice OR scope_portrait OR scope_program",
            name="ck_guest_auth_scope_any",
        ),
        sa.CheckConstraint("cardinality(usage_channels) > 0", name="ck_guest_auth_channels_nonempty"),
        sa.CheckConstraint(
            "usage_channels <@ ARRAY["
            + ", ".join(f"'{c}'" for c in CHANNELS)
            + "]::text[]",
            name="ck_guest_auth_channels_allowed",
        ),
        sa.CheckConstraint(
            "valid_until IS NULL OR valid_until >= valid_from",
            name="ck_guest_auth_valid_range",
        ),
        sa.CheckConstraint(_check_in("status", STATUSES), name="ck_guest_auth_status"),
        sa.CheckConstraint(
            "status <> 'signed' OR (signed_at IS NOT NULL AND file_asset_key IS NOT NULL)",
            name="ck_guest_auth_signed_complete",
        ),
        sa.CheckConstraint(
            "status <> 'revoked' OR (revoked_reason IS NOT NULL AND revoked_at IS NOT NULL)",
            name="ck_guest_auth_revoked_complete",
        ),
        sa.CheckConstraint(
            "status <> 'expired' OR expired_at IS NOT NULL",
            name="ck_guest_auth_expired_complete",
        ),
    )
    op.create_index("ix_guest_auth_org_status_until", "guest_authorizations", ["org_id", "status", "valid_until"])
    op.create_index("ix_guest_auth_org_created", "guest_authorizations", ["org_id", "created_at"])
    op.create_index("ix_guest_auth_org_guest", "guest_authorizations", ["org_id", "guest_display_name"])
    op.create_index("ix_guest_auth_member_company", "guest_authorizations", ["org_id", "member_company_id"])
    op.create_index(
        "ix_guest_auth_due",
        "guest_authorizations",
        ["valid_until"],
        postgresql_where=sa.text("status = 'signed' AND valid_until IS NOT NULL AND deleted_at IS NULL"),
    )

    op.create_table(
        "podcast_episode",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "guest_authorization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("guest_authorizations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.CheckConstraint(_check_in("status", EPISODE_STATUSES), name="ck_podcast_episode_status"),
    )
    op.create_index("ix_podcast_episode_auth", "podcast_episode", ["guest_authorization_id", "status"])
    op.create_index("ix_podcast_episode_org_status", "podcast_episode", ["org_id", "status"])

    op.create_table(
        "authorization_expiry_run",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("scan_date", sa.Date(), nullable=False),
        sa.Column("dry_run", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("expired_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "authorization_ids",
            postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
            nullable=False,
            server_default=sa.text("'{}'::uuid[]"),
        ),
        sa.Column(
            "affected_episode_ids",
            postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
            nullable=False,
            server_default=sa.text("'{}'::uuid[]"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_expiry_run_org_date", "authorization_expiry_run", ["org_id", "scan_date"])


def downgrade() -> None:
    op.drop_index("ix_expiry_run_org_date", table_name="authorization_expiry_run")
    op.drop_table("authorization_expiry_run")
    op.drop_index("ix_podcast_episode_org_status", table_name="podcast_episode")
    op.drop_index("ix_podcast_episode_auth", table_name="podcast_episode")
    op.drop_table("podcast_episode")
    op.drop_index("ix_guest_auth_due", table_name="guest_authorizations")
    op.drop_index("ix_guest_auth_member_company", table_name="guest_authorizations")
    op.drop_index("ix_guest_auth_org_guest", table_name="guest_authorizations")
    op.drop_index("ix_guest_auth_org_created", table_name="guest_authorizations")
    op.drop_index("ix_guest_auth_org_status_until", table_name="guest_authorizations")
    op.drop_table("guest_authorizations")
