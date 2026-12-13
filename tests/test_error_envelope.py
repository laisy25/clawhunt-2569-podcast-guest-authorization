"""错误响应契约：框架层错误（401/403/404/422）与领域错误一样带顶层 code。

联调方按 README §7 的「所有错误响应都有 code / message」写前端分支，这里逐条兜住，
避免只有领域错误是统一包装、鉴权与参数校验却是 FastAPI 原生的 detail 结构。
"""

from __future__ import annotations

import uuid

BASE = "/api/admin/podcast/authorizations"


def test_forbidden_response_has_top_level_code(client, auth_headers, make_auth):
    """验收点 2 的响应契约：403 顶层必须是 forbidden_role（detail 保留，兼容旧解析）。"""
    row = make_auth()
    viewer = auth_headers(roles=("podcast_viewer",))
    resp = client.get(f"{BASE}/{row.id}/file-url", headers=viewer)

    assert resp.status_code == 403
    body = resp.json()
    assert body["code"] == "forbidden_role"
    assert "podcast_editor" in body["message"] and "podcast_admin" in body["message"]
    # 兼容：按 FastAPI 原生 detail 解析的调用方仍能工作
    assert body["detail"]["code"] == "forbidden_role"


def test_unauthenticated_response_has_code_and_www_authenticate(client):
    resp = client.get(f"{BASE}/{uuid.uuid4()}/file-url")

    assert resp.status_code == 401
    body = resp.json()
    assert body["code"] == "unauthenticated"
    assert body["message"]
    assert resp.headers["www-authenticate"] == "Bearer"


def test_validation_error_has_code_and_field_detail(client, auth_headers):
    resp = client.post(
        BASE,
        json={
            "guest_display_name": "虚构嘉宾校验",
            "valid_from": "2026-01-01",
            "usage_channels": [],  # min_length=1
        },
        headers=auth_headers(),
    )

    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "validation_error"
    assert body["message"]
    # 字段级明细：detail 与 errors 同一份，前端两种解析都能拿到 loc/msg
    assert body["detail"] == body["errors"]
    assert any(item["loc"][-1] == "usage_channels" for item in body["errors"])


def test_unknown_route_has_code(client):
    resp = client.get("/api/admin/podcast/does-not-exist")

    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
