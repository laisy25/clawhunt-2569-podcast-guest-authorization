"""扫描件下载链接：角色闸门、10 分钟有效期、SigV4 签名正确性。"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest

from app.config import ConfigError, IamConfig, Settings, StorageConfig
from tests.conftest import ORG_ID, STORAGE_SECRET

BASE = "/api/admin/podcast/authorizations"


def _signing_key(secret: str, datestamp: str, region: str, service: str) -> bytes:
    def _hmac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    k_date = _hmac(("AWS4" + secret).encode(), datestamp)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, service)
    return _hmac(k_service, "aws4_request")


def verify_presigned_get(url: str, *, secret: str, region: str = "cn-hangzhou") -> bool:
    """独立实现的 SigV4 校验（不复用 app/services/storage.py，避免自证）。"""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        return False
    raw_pairs = [p for p in parsed.query.split("&") if p]
    signature = ""
    unsigned = []
    for pair in raw_pairs:
        name, _, value = pair.partition("=")
        if name == "X-Amz-Signature":
            signature = value
        else:
            unsigned.append(pair)
    if not signature:
        return False
    claims = dict(p.split("=", 1) for p in unsigned)
    amz_date = claims.get("X-Amz-Date", "")
    datestamp = amz_date[:8]
    scope = f"{datestamp}/{region}/s3/aws4_request"
    canonical_query = "&".join(sorted(unsigned))
    canonical_request = "\n".join(
        ["GET", parsed.path, canonical_query, f"host:{parsed.netloc}", "", "host", "UNSIGNED-PAYLOAD"]
    )
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode()).hexdigest(),
        ]
    )
    expected = hmac.new(
        _signing_key(secret, datestamp, region, "s3"),
        string_to_sign.encode(),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def test_file_url_returns_ten_minute_signed_link(client, auth_headers, make_auth):
    row = make_auth()
    resp = client.get(f"{BASE}/{row.id}/file-url", headers=auth_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["method"] == "GET"
    assert body["expires_in"] == 600
    assert body["asset_key"] == row.file_asset_key
    assert body["bucket"] == "member-space-podcast-test"
    assert body["region"] == "cn-hangzhou"
    assert body["url"].startswith(
        "https://s3.example.internal:9000/member-space-podcast-test/podcast/authorizations/"
    )
    assert "X-Amz-Expires=600" in body["url"]
    assert "X-Amz-Credential=TESTACCESSKEYID%2F" in body["url"]
    assert verify_presigned_get(body["url"], secret=STORAGE_SECRET) is True
    # 密钥本身永远不出现在 URL 里
    assert STORAGE_SECRET not in body["url"]

    expires_at = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
    delta = expires_at - datetime.now(timezone.utc)
    assert timedelta(minutes=9) < delta <= timedelta(minutes=10, seconds=5)


def test_file_url_signature_changes_when_expiry_tampered(client, auth_headers, make_auth):
    row = make_auth()
    url = client.get(f"{BASE}/{row.id}/file-url", headers=auth_headers()).json()["url"]
    tampered = url.replace("X-Amz-Expires=600", "X-Amz-Expires=3600")
    assert tampered != url
    assert verify_presigned_get(tampered, secret=STORAGE_SECRET) is False
    assert verify_presigned_get(url, secret="wrong-secret") is False


def test_file_url_forbidden_for_non_podcast_roles(client, auth_headers, make_auth):
    """验收点 2：非 podcast_editor / podcast_admin 请求下载链接必须 403。"""
    row = make_auth()
    viewer = auth_headers(roles=("podcast_viewer",))
    resp = client.get(f"{BASE}/{row.id}/file-url", headers=viewer)
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "forbidden_role"

    # 有别的业务角色也不行；一个角色都没有也不行
    assert client.get(f"{BASE}/{row.id}/file-url", headers=auth_headers(roles=("crm_admin",))).status_code == 403
    assert client.get(f"{BASE}/{row.id}/file-url", headers=auth_headers(roles=())).status_code == 403
    # 角色不足时优先 403，连资源都不查（不泄漏 id 是否存在）
    assert client.get(f"{BASE}/{uuid.uuid4()}/file-url", headers=viewer).status_code == 403

    admin = auth_headers(roles=("podcast_admin",))
    assert client.get(f"{BASE}/{row.id}/file-url", headers=admin).status_code == 200


def test_file_url_requires_authentication(client, make_auth):
    row = make_auth()
    assert client.get(f"{BASE}/{row.id}/file-url").status_code == 401


def test_file_url_org_scope_and_missing_resource(client, auth_headers, make_auth):
    row = make_auth()
    other = auth_headers(org_id=uuid.UUID("33333333-3333-4333-8333-333333333333"))
    assert client.get(f"{BASE}/{row.id}/file-url", headers=other).status_code == 404
    assert client.get(f"{BASE}/{uuid.uuid4()}/file-url", headers=auth_headers()).status_code == 404


def test_file_url_rejects_revoked_and_missing_file(client, auth_headers, make_auth):
    revoked = make_auth(
        status="revoked",
        revoked_reason="嘉宾撤回授权",
        revoked_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
    )
    resp = client.get(f"{BASE}/{revoked.id}/file-url", headers=auth_headers())
    assert resp.status_code == 409
    assert resp.json()["code"] == "revoked"

    no_file = make_auth(status="draft", signed_at=None, file_asset_key=None)
    resp = client.get(f"{BASE}/{no_file.id}/file-url", headers=auth_headers())
    assert resp.status_code == 409
    assert resp.json()["code"] == "file_missing"


def test_file_url_available_for_draft_scan_and_expired(client, auth_headers, make_auth):
    draft_with_scan = make_auth(
        status="draft", signed_at=None, file_asset_key="podcast/authorizations/guest-g/scan.pdf"
    )
    assert client.get(f"{BASE}/{draft_with_scan.id}/file-url", headers=auth_headers()).status_code == 200

    expired = make_auth(
        status="expired",
        valid_until=datetime.now(timezone.utc).date() - timedelta(days=1),
        expired_at=datetime.now(timezone.utc),
    )
    resp = client.get(f"{BASE}/{expired.id}/file-url", headers=auth_headers())
    assert resp.status_code == 200
    assert verify_presigned_get(resp.json()["url"], secret=STORAGE_SECRET) is True


def test_ttl_config_upper_bound():
    base = dict(
        bucket="b",
        endpoint="https://s3.example.internal",
        access_key_id="AK",
        access_key_secret="SK",
    )
    with pytest.raises(ConfigError):
        Settings(
            database_url="postgresql+psycopg://postgres@127.0.0.1:5418/x",
            iam=IamConfig(mode="header"),
            storage=StorageConfig(**base),
            file_url_ttl_seconds=1200,
        )


def test_ttl_is_fixed_at_ten_minutes():
    """需求写死 10 分钟：300 秒/601 秒都不允许，避免上线后配置被放宽。"""
    from app.services.storage import presign_get

    base = dict(
        bucket="b",
        endpoint="https://s3.example.internal",
        access_key_id="AK",
        access_key_secret="SK",
    )
    for ttl in (300, 599, 601, 900):
        with pytest.raises(ConfigError):
            Settings(
                database_url="postgresql+psycopg://postgres@127.0.0.1:5418/x",
                iam=IamConfig(mode="header"),
                storage=StorageConfig(**base),
                file_url_ttl_seconds=ttl,
            )
        with pytest.raises(ValueError):
            presign_get(StorageConfig(**base), "podcast/authorizations/a.pdf", expires_in=ttl)

    signed = presign_get(StorageConfig(**base), "podcast/authorizations/a.pdf", expires_in=600)
    assert signed.expires_in == 600
    assert verify_presigned_get(signed.url, secret="SK") is True


def test_storage_config_rejects_bad_values():
    with pytest.raises(ConfigError):
        StorageConfig(bucket="", endpoint="https://s3.example.internal", access_key_id="AK", access_key_secret="SK")
    with pytest.raises(ConfigError):
        StorageConfig(bucket="b", endpoint="ftp://s3.example.internal", access_key_id="AK", access_key_secret="SK")
    with pytest.raises(ConfigError):
        StorageConfig(bucket="b", endpoint="https://s3.example.internal", access_key_id="", access_key_secret="")
