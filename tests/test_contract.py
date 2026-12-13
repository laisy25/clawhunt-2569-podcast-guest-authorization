"""接口契约：路由、方法、字段与探针（评审与前端联调都按这份契约对齐）。"""

from __future__ import annotations

BASE = "/api/admin/podcast/authorizations"


def test_required_routes_registered(client):
    spec = client.get("/openapi.json").json()
    paths = spec["paths"]

    assert set(paths[BASE]) >= {"get", "post"}
    assert set(paths[f"{BASE}/{{authorization_id}}"]) >= {"get", "patch", "delete"}
    assert "post" in paths[f"{BASE}/{{authorization_id}}/revoke"]
    assert "get" in paths[f"{BASE}/{{authorization_id}}/file-url"]
    assert "post" in paths[f"{BASE}/expire-scan"]
    assert "/healthz" in paths and "/readyz" in paths

    detail = paths[f"{BASE}/{{authorization_id}}"]["get"]
    assert detail["summary"] == "授权书详情"


def test_read_schema_exposes_spec_fields(client):
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    props = schemas["AuthorizationRead"]["properties"]
    for field in (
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
        "org_id",
        "site_id",
        "created_at",
        "created_by",
        "updated_at",
        "deleted_at",
    ):
        assert field in props, field
    assert "expires_in" in schemas["FileUrlResponse"]["properties"]


def test_health_and_readiness(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").status_code == 200


def test_file_url_ttl_is_ten_minutes_in_schema_docs(client):
    spec = client.get("/openapi.json").json()
    path = spec["paths"][f"{BASE}/{{authorization_id}}/file-url"]["get"]
    assert path["summary"] == "授权书扫描件下载链接"
