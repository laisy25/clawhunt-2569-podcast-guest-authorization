"""数据库约束：坏数据在库层就被挡住，不只靠接口校验。"""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.conftest import ASSET_PREFIX, ORG_ID, SITE_ID


def test_columns_match_spec(engine):
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "select column_name, data_type from information_schema.columns "
                "where table_name = 'guest_authorizations'"
            )
        ).all()
    columns = {name: dtype for name, dtype in rows}
    expected = {
        "id",
        "org_id",
        "site_id",
        "created_at",
        "created_by",
        "updated_at",
        "deleted_at",
        "guest_display_name",
        "member_company_id",
        "scope_voice",
        "scope_portrait",
        "scope_program",
        "usage_channels",
        "valid_from",
        "valid_until",
        "signed_at",
        "file_asset_key",
        "status",
        "revoked_reason",
    }
    assert expected.issubset(columns.keys())
    assert columns["usage_channels"] == "ARRAY"
    assert columns["valid_from"] == "date"
    assert columns["valid_until"] == "date"
    assert columns["file_asset_key"] == "character varying"
    assert columns["scope_voice"] == "boolean"
    assert columns["status"] == "character varying"


def test_status_check_constraint_exists(engine):
    with engine.connect() as conn:
        names = {
            r[0]
            for r in conn.execute(
                text(
                    "select conname from pg_constraint "
                    "where conrelid = 'guest_authorizations'::regclass and contype = 'c'"
                )
            ).all()
        }
    assert {
        "ck_guest_auth_scope_any",
        "ck_guest_auth_channels_allowed",
        "ck_guest_auth_channels_nonempty",
        "ck_guest_auth_valid_range",
        "ck_guest_auth_status",
        "ck_guest_auth_signed_complete",
        "ck_guest_auth_revoked_complete",
        "ck_guest_auth_expired_complete",
    }.issubset(names)


def test_no_scope_rejected(make_auth):
    with pytest.raises(IntegrityError):
        make_auth(scope_voice=False, scope_portrait=False, scope_program=False)


def test_empty_channels_rejected(make_auth):
    with pytest.raises(IntegrityError):
        make_auth(usage_channels=[])


def test_unknown_channel_rejected(make_auth):
    with pytest.raises(IntegrityError):
        make_auth(usage_channels=["mini_program", "weibo"])


def test_invalid_valid_range_rejected(make_auth):
    with pytest.raises(IntegrityError):
        make_auth(valid_from=date(2026, 12, 31), valid_until=date(2026, 1, 1))


def test_signed_without_file_rejected(make_auth):
    with pytest.raises(IntegrityError):
        make_auth(status="signed", file_asset_key=None)
    with pytest.raises(IntegrityError):
        make_auth(status="signed", signed_at=None)


def test_invalid_status_rejected(make_auth):
    with pytest.raises(IntegrityError):
        make_auth(status="approved")


def test_revoked_without_reason_rejected(make_auth):
    with pytest.raises(IntegrityError):
        make_auth(status="revoked", revoked_reason=None, revoked_at=datetime.now(timezone.utc))


def test_expired_without_timestamp_rejected(make_auth):
    with pytest.raises(IntegrityError):
        make_auth(status="expired", valid_until=date(2025, 1, 1), expired_at=None)


def test_episode_status_constraint(make_auth, make_episode):
    row = make_auth()
    with pytest.raises(IntegrityError):
        make_episode(row, status="online")


def test_episode_guest_authorization_fk_set_null(make_auth, make_episode, session_factory):
    row = make_auth()
    episode = make_episode(row)
    with session_factory() as sess:
        sess.execute(text("delete from guest_authorizations where id = :id"), {"id": row.id})
        sess.commit()
        remaining = sess.execute(
            text("select guest_authorization_id from podcast_episode where id = :id"),
            {"id": episode.id},
        ).scalar_one()
        assert remaining is None


def test_defaults_materialized_in_db(session_factory):
    """只给必填字段也应该能建出 draft：说明库层默认值与契约一致。"""
    with session_factory() as sess:
        sess.execute(
            text(
                "insert into guest_authorizations "
                "(id, org_id, site_id, guest_display_name, scope_voice, usage_channels, valid_from) "
                "values (gen_random_uuid(), :org, :site, '虚构嘉宾默认值', true, "
                "array['mini_program'], date '2026-01-01')"
            ),
            {"org": ORG_ID, "site": SITE_ID},
        )
        sess.commit()
        row = sess.execute(
            text("select status, scope_portrait, file_asset_key, deleted_at from guest_authorizations")
        ).one()
        assert row.status == "draft"
        assert row.scope_portrait is False
        assert row.file_asset_key is None
        assert row.deleted_at is None
