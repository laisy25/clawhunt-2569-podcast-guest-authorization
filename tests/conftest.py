"""pytest 夹具：真实 PostgreSQL 16 + Alembic 迁移 + HS256 登录态。

测试库默认 postgresql+psycopg://postgres@127.0.0.1:5418/clawhunt2569_test，
可用 TEST_DATABASE_URL 覆盖；库不存在会自动建，建表走与生产同一条 Alembic 迁移。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import pathlib
import time
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.config import IamConfig, Settings, StorageConfig
from app.db.models import GuestAuthorization, PodcastEpisode
from app.main import create_app

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEST_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://postgres@127.0.0.1:5418/clawhunt2569_test",
)

ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
OTHER_ORG_ID = uuid.UUID("33333333-3333-4333-8333-333333333333")
ACTOR_ID = uuid.UUID("44444444-4444-4444-8444-444444444444")
ADMIN_ID = uuid.UUID("55555555-5555-4555-8555-555555555555")
MEMBER_COMPANY_ID = uuid.UUID("66666666-6666-4666-8666-666666666666")
IAM_SECRET = "unit-test-iam-hs256-secret-256bit-placeholder"
STORAGE_SECRET = "unit-test-storage-secret-placeholder"
ASSET_PREFIX = "podcast/authorizations/"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def make_token(
    *,
    roles: tuple[str, ...] = ("podcast_editor",),
    org_id: uuid.UUID = ORG_ID,
    site_id: uuid.UUID | None = SITE_ID,
    actor_id: uuid.UUID = ACTOR_ID,
    secret: str = IAM_SECRET,
    issuer: str = "clawhunt-test-iam",
    exp_delta: int = 600,
    alg: str = "HS256",
    include_org: bool = True,
) -> str:
    """独立实现的 HS256 JWT 生成器（不复用 app 代码，避免自证）。"""
    now = int(time.time())
    header = {"alg": alg, "typ": "JWT"}
    claims: dict = {
        "sub": str(actor_id),
        "site_id": str(site_id) if site_id else None,
        "roles": list(roles),
        "iat": now,
        "exp": now + exp_delta,
        "iss": issuer,
    }
    if include_org:
        claims["org_id"] = str(org_id)
    signing_input = f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}." f"{_b64url(json.dumps(claims, separators=(',', ':')).encode())}"
    signature = hmac.new(secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url(signature)}"


def _ensure_database(url: str) -> None:
    parsed = make_url(url)
    admin = create_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("select 1 from pg_database where datname = :name"), {"name": parsed.database}
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{parsed.database}"'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session")
def engine():
    _ensure_database(TEST_URL)
    cfg = AlembicConfig(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", TEST_URL)
    command.upgrade(cfg, "head")
    eng = create_engine(TEST_URL, pool_pre_ping=True, future=True)
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@pytest.fixture(autouse=True)
def clean_db(engine):
    with engine.begin() as conn:
        conn.execute(
            text("TRUNCATE authorization_expiry_run, podcast_episode, guest_authorizations CASCADE")
        )
    yield


@pytest.fixture()
def settings() -> Settings:
    return Settings(
        database_url=TEST_URL,
        iam=IamConfig(mode="token", secret=IAM_SECRET, issuer="clawhunt-test-iam", leeway_seconds=5),
        storage=StorageConfig(
            bucket="member-space-podcast-test",
            endpoint="https://s3.example.internal:9000",
            region="cn-hangzhou",
            access_key_id="TESTACCESSKEYID",
            access_key_secret=STORAGE_SECRET,
            key_prefix=ASSET_PREFIX,
        ),
        timezone="Asia/Shanghai",
        file_url_ttl_seconds=600,
        expiry_batch_size=100,
    )


@pytest.fixture()
def client(settings, engine) -> TestClient:
    app = create_app(settings=settings, engine=engine)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def auth_headers():
    def _headers(roles: tuple[str, ...] = ("podcast_editor",), **kwargs) -> dict[str, str]:
        return {"Authorization": f"Bearer {make_token(roles=roles, **kwargs)}"}

    return _headers


@pytest.fixture()
def session(session_factory):
    s = session_factory()
    try:
        yield s
    finally:
        s.close()


def _default_auth_values(**overrides) -> dict:
    values = dict(
        org_id=ORG_ID,
        site_id=SITE_ID,
        guest_display_name="虚构嘉宾甲",
        member_company_id=MEMBER_COMPANY_ID,
        scope_voice=True,
        scope_portrait=True,
        scope_program=False,
        usage_channels=["mini_program", "podcast_platforms"],
        valid_from=date(2026, 1, 1),
        valid_until=date(2026, 12, 31),
        signed_at=datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc),
        file_asset_key=ASSET_PREFIX + "guest-a/authorization.pdf",
        status="signed",
    )
    values.update(overrides)
    return values


@pytest.fixture()
def make_auth(session_factory):
    def _make(**overrides) -> GuestAuthorization:
        values = _default_auth_values(**overrides)
        with session_factory() as sess:
            row = GuestAuthorization(**values)
            sess.add(row)
            sess.commit()
            sess.refresh(row)
            return row

    return _make


@pytest.fixture()
def make_episode(session_factory):
    def _make(auth: GuestAuthorization, **overrides) -> PodcastEpisode:
        values = dict(
            org_id=auth.org_id,
            site_id=auth.site_id,
            title="虚构节目一期",
            status="published",
            published_at=datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc),
            guest_authorization_id=auth.id,
        )
        values.update(overrides)
        with session_factory() as sess:
            row = PodcastEpisode(**values)
            sess.add(row)
            sess.commit()
            sess.refresh(row)
            return row

    return _make


@pytest.fixture()
def reload_auth(session_factory):
    def _reload(authorization_id: uuid.UUID) -> GuestAuthorization:
        with session_factory() as sess:
            row = sess.get(GuestAuthorization, authorization_id)
            sess.refresh(row)
            return row

    return _reload


@pytest.fixture()
def future_date() -> date:
    return date(2030, 1, 1)


@pytest.fixture()
def past_date() -> date:
    return date(2020, 1, 1)


@pytest.fixture()
def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def days_ago(days: int) -> date:
    return (datetime.now(timezone.utc) - timedelta(days=days)).date()
