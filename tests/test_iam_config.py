"""登录态验签与配置装配：夹具/密钥只从环境变量来，缺项必须启动失败。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.config import ConfigError, IamConfig, Settings, StorageConfig
from app.services.iam import AuthenticationError, actor_from_headers, decode_token
from app.services.storage import AssetKeyError, validate_asset_key
from tests.conftest import IAM_SECRET, ORG_ID, SITE_ID, make_token

ISSUER = "clawhunt-test-iam"


def _cfg(**overrides) -> IamConfig:
    values = dict(mode="token", secret=IAM_SECRET, issuer=ISSUER, leeway_seconds=0)
    values.update(overrides)
    return IamConfig(**values)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _sign(claims: dict, *, secret: str = IAM_SECRET, alg: str = "HS256") -> str:
    header = {"alg": alg, "typ": "JWT"}
    signing_input = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(claims).encode())}"
    signature = hmac.new(secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{_b64(signature)}"


def test_valid_token_yields_actor():
    token = make_token(roles=("podcast_editor", "podcast_admin"))
    actor = actor_from_headers({"authorization": f"Bearer {token}"}, _cfg())
    assert actor.org_id == ORG_ID
    assert actor.site_id == SITE_ID
    assert actor.roles == frozenset({"podcast_editor", "podcast_admin"})
    assert actor.is_admin is True


def test_expired_token_rejected():
    token = make_token(exp_delta=-120)
    with pytest.raises(AuthenticationError) as exc:
        decode_token(token, _cfg())
    assert exc.value.code == "token_expired"


def test_tampered_token_rejected():
    token = make_token()
    header, payload, sig = token.split(".")
    forged = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    forged["roles"] = ["podcast_admin"]
    forged_payload = _b64(json.dumps(forged).encode())
    with pytest.raises(AuthenticationError):
        decode_token(f"{header}.{forged_payload}.{sig}", _cfg())


def test_alg_none_rejected():
    now = int(time.time())
    token = _sign(
        {"sub": str(uuid.uuid4()), "org_id": str(ORG_ID), "roles": ["podcast_admin"], "exp": now + 60},
        alg="none",
    )
    with pytest.raises(AuthenticationError):
        decode_token(token, _cfg())


def test_missing_org_rejected():
    token = make_token(include_org=False)
    with pytest.raises(AuthenticationError):
        actor_from_headers({"authorization": f"Bearer {token}"}, _cfg())


def test_issuer_mismatch_rejected():
    token = make_token(issuer="another-issuer")
    with pytest.raises(AuthenticationError):
        decode_token(token, _cfg())


def test_not_yet_valid_token_rejected():
    now = int(time.time())
    token = _sign(
        {
            "sub": str(uuid.uuid4()),
            "org_id": str(ORG_ID),
            "roles": ["podcast_editor"],
            "iat": now,
            "nbf": now + 600,
            "exp": now + 900,
            "iss": ISSUER,
        }
    )
    with pytest.raises(AuthenticationError):
        decode_token(token, _cfg())


def test_non_bearer_scheme_rejected():
    token = make_token()
    with pytest.raises(AuthenticationError):
        actor_from_headers({"authorization": f"Basic {token}"}, _cfg())


def test_header_mode_for_internal_dry_run():
    cfg = IamConfig(mode="header")
    actor = actor_from_headers(
        {
            "x-actor-id": str(uuid.uuid4()),
            "x-actor-roles": "podcast_editor, podcast_admin",
            "x-org-id": str(ORG_ID),
            "x-site-id": str(SITE_ID),
        },
        cfg,
    )
    assert actor.is_admin is True
    assert actor.org_id == ORG_ID

    with pytest.raises(AuthenticationError):
        actor_from_headers({"x-actor-id": str(uuid.uuid4()), "x-org-id": str(ORG_ID)}, cfg)
    with pytest.raises(AuthenticationError):
        actor_from_headers({"x-actor-roles": "podcast_editor"}, cfg)


def test_settings_from_env_and_repr_hides_secrets():
    env = {
        "DATABASE_URL": "postgresql+psycopg://postgres@127.0.0.1:5418/clawhunt2569",
        "IAM_MODE": "token",
        "IAM_HS256_SECRET": "unit-test-iam-hs256-secret-256bit-placeholder",
        "IAM_ISSUER": ISSUER,
        "STORAGE_BUCKET": "member-space-podcast-test",
        "STORAGE_ENDPOINT": "https://s3.example.internal:9000",
        "STORAGE_REGION": "cn-hangzhou",
        "STORAGE_ACCESS_KEY_ID": "TESTACCESSKEYID",
        "STORAGE_ACCESS_KEY_SECRET": "unit-test-storage-secret-placeholder",
        "FILE_URL_TTL_SECONDS": "600",
        "APP_TIMEZONE": "Asia/Shanghai",
    }
    settings = Settings.from_env(env)
    assert settings.file_url_ttl_seconds == 600
    assert settings.storage.key_prefix == "podcast/authorizations/"
    assert "unit-test-storage-secret-placeholder" not in repr(settings)
    assert "unit-test-iam-hs256-secret-256bit-placeholder" not in repr(settings)


def test_settings_rejects_missing_env():
    base = {
        "STORAGE_BUCKET": "b",
        "STORAGE_ENDPOINT": "https://s3.example.internal",
        "STORAGE_ACCESS_KEY_ID": "AK",
        "STORAGE_ACCESS_KEY_SECRET": "SK",
        "IAM_HS256_SECRET": "secret-value-placeholder",
    }
    for missing in ("STORAGE_BUCKET", "STORAGE_ACCESS_KEY_ID", "STORAGE_ACCESS_KEY_SECRET", "IAM_HS256_SECRET"):
        env = dict(base)
        env.pop(missing)
        with pytest.raises(ConfigError):
            Settings.from_env(env)

    with pytest.raises(ConfigError):
        Settings.from_env({**base, "FILE_URL_TTL_SECONDS": "1200"})
    with pytest.raises(ConfigError):
        Settings.from_env({**base, "EXPIRY_SCAN_BATCH": "0"})
    with pytest.raises(ConfigError):
        Settings.from_env({**base, "IAM_MODE": "magic"})


def test_asset_key_validation_rejects_escape():
    cfg = StorageConfig(
        bucket="b", endpoint="https://s3.example.internal", access_key_id="AK", access_key_secret="SK"
    )
    for bad in (
        "",
        "/absolute/path.pdf",
        "podcast/authorizations/../secret.pdf",
        "podcast/authorizations//double.pdf",
        "other-prefix/scan.pdf",
        "podcast/authorizations/scan.pdf?x=1",
        "podcast/authorizations/" + "a" * 600,
    ):
        with pytest.raises(AssetKeyError):
            validate_asset_key(bad, cfg)
    assert (
        validate_asset_key("podcast/authorizations/2026/guest-a/scan.pdf", cfg)
        == "podcast/authorizations/2026/guest-a/scan.pdf"
    )


def test_storage_prefix_must_end_with_slash():
    with pytest.raises(ConfigError):
        StorageConfig(
            bucket="b",
            endpoint="https://s3.example.internal",
            access_key_id="AK",
            access_key_secret="SK",
            key_prefix="podcast/authorizations",
        )


def test_database_url_default_points_to_local_instance():
    from app.config import database_url

    assert database_url({}).endswith("/clawhunt2569")


def test_job_settings_needs_only_database_and_timezone():
    from app.config import JobSettings

    job_cfg = JobSettings.from_env({"DATABASE_URL": "postgresql+psycopg://postgres@127.0.0.1:5418/x"})
    assert job_cfg.timezone == "Asia/Shanghai"
    assert job_cfg.expiry_batch_size == 200
    with pytest.raises(ConfigError):
        JobSettings.from_env({"DATABASE_URL": "postgresql+psycopg://postgres@127.0.0.1:5418/x", "EXPIRY_SCAN_BATCH": "0"})
