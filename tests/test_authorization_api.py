"""授权书增删改查 / 撤销接口的行为测试（真实 PostgreSQL 16）。"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

from tests.conftest import ACTOR_ID, MEMBER_COMPANY_ID, ORG_ID, OTHER_ORG_ID, SITE_ID

BASE = "/api/admin/podcast/authorizations"


def _create_payload(**overrides) -> dict:
    payload = {
        "guest_display_name": "虚构嘉宾甲",
        "member_company_id": str(MEMBER_COMPANY_ID),
        "scope_voice": True,
        "scope_portrait": True,
        "scope_program": False,
        "usage_channels": ["mini_program", "podcast_platforms"],
        "valid_from": "2026-01-01",
        "valid_until": "2026-12-31",
    }
    payload.update(overrides)
    return payload


def test_create_draft_returns_audit_fields(client, auth_headers):
    resp = client.post(BASE, json=_create_payload(), headers=auth_headers())
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "draft"
    assert body["org_id"] == str(ORG_ID)
    assert body["site_id"] == str(SITE_ID)
    assert body["created_by"] == str(ACTOR_ID)
    assert body["file_available"] is False
    assert body["revoked_reason"] is None
    assert body["deleted_at"] is None
    assert body["usage_channels"] == ["mini_program", "podcast_platforms"]


def test_create_dedupes_channels_and_trims_name(client, auth_headers):
    resp = client.post(
        BASE,
        json=_create_payload(
            guest_display_name="  虚构嘉宾乙  ",
            usage_channels=["mini_program", "mini_program", "official_account"],
        ),
        headers=auth_headers(),
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["guest_display_name"] == "虚构嘉宾乙"
    assert resp.json()["usage_channels"] == ["mini_program", "official_account"]


def test_create_signed_requires_material(client, auth_headers):
    payload = _create_payload(status="signed", signed_at="2026-01-02T10:00:00+08:00")
    resp = client.post(BASE, json=payload, headers=auth_headers())
    assert resp.status_code == 422, resp.text

    resp = client.post(
        BASE,
        json=_create_payload(
            status="signed",
            signed_at="2026-01-02T10:00:00+08:00",
            file_asset_key="podcast/authorizations/guest-b/scan.pdf",
        ),
        headers=auth_headers(),
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "signed"
    assert resp.json()["file_available"] is True


def test_create_rejects_bad_scopes_and_range(client, auth_headers):
    none_scope = _create_payload(scope_voice=False, scope_portrait=False, scope_program=False)
    assert client.post(BASE, json=none_scope, headers=auth_headers()).status_code == 422

    bad_range = _create_payload(valid_from="2026-12-31", valid_until="2026-01-01")
    assert client.post(BASE, json=bad_range, headers=auth_headers()).status_code == 422

    unknown_channel = _create_payload(usage_channels=["mini_program", "tiktok"])
    assert client.post(BASE, json=unknown_channel, headers=auth_headers()).status_code == 422

    naive_time = _create_payload(signed_at="2026-01-02T10:00:00")
    assert client.post(BASE, json=naive_time, headers=auth_headers()).status_code == 422

    extra_field = _create_payload(org_id=str(OTHER_ORG_ID))
    assert client.post(BASE, json=extra_field, headers=auth_headers()).status_code == 422


def test_create_rejects_asset_key_outside_prefix(client, auth_headers):
    resp = client.post(
        BASE,
        json=_create_payload(file_asset_key="other-bucket/../../etc/passwd"),
        headers=auth_headers(),
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "invalid_asset_key"


def test_list_filters_scope_company_and_status(client, auth_headers):
    headers = auth_headers()
    assert client.post(BASE, json=_create_payload(), headers=headers).status_code == 201
    assert (
        client.post(
            BASE,
            json=_create_payload(guest_display_name="虚构嘉宾丙", scope_voice=False, scope_portrait=False, scope_program=True),
            headers=headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            BASE,
            json=_create_payload(
                guest_display_name="虚构嘉宾丁",
                member_company_id=None,
                scope_voice=True,
                scope_portrait=False,
            ),
            headers=headers,
        ).status_code
        == 201
    )

    resp = client.get(BASE, params={"page_size": 50}, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["total"] == 3
    assert resp.json()["page"] == 1

    resp = client.get(BASE, params={"scope_program": "true"}, headers=headers)
    assert [i["guest_display_name"] for i in resp.json()["items"]] == ["虚构嘉宾丙"]

    resp = client.get(BASE, params={"member_company_id": str(MEMBER_COMPANY_ID)}, headers=headers)
    assert resp.json()["total"] == 2

    resp = client.get(BASE, params={"status": "signed"}, headers=headers)
    assert resp.json()["total"] == 0

    page = client.get(BASE, params={"page": 2, "page_size": 2}, headers=headers).json()
    assert page["total"] == 3
    assert len(page["items"]) == 1


def test_list_search_escapes_like_wildcards(client, auth_headers):
    headers = auth_headers()
    assert client.post(BASE, json=_create_payload(guest_display_name="陈%测试"), headers=headers).status_code == 201
    assert client.post(BASE, json=_create_payload(guest_display_name="陈X测试"), headers=headers).status_code == 201
    assert client.post(BASE, json=_create_payload(guest_display_name="陈_下划线"), headers=headers).status_code == 201

    resp = client.get(BASE, params={"guest_name": "%"}, headers=headers)
    assert [i["guest_display_name"] for i in resp.json()["items"]] == ["陈%测试"]

    resp = client.get(BASE, params={"guest_name": "_"}, headers=headers)
    assert [i["guest_display_name"] for i in resp.json()["items"]] == ["陈_下划线"]

    resp = client.get(BASE, params={"guest_name": "陈"}, headers=headers)
    assert resp.json()["total"] == 3


def test_detail_is_org_scoped(client, auth_headers, make_auth):
    row = make_auth()
    assert client.get(f"{BASE}/{row.id}", headers=auth_headers()).status_code == 200
    # 同一个 id 换个机构登录态 → 404，不泄漏"存在但无权"
    other = auth_headers(org_id=OTHER_ORG_ID)
    assert client.get(f"{BASE}/{row.id}", headers=other).status_code == 404
    assert client.get(f"{BASE}/{uuid.uuid4()}", headers=auth_headers()).status_code == 404


def test_requires_authentication_and_podcast_role(client, make_auth):
    row = make_auth()
    assert client.get(BASE).status_code == 401
    assert client.get(BASE, headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401
    viewer = {"Authorization": "Bearer " + _token_with_roles(("podcast_viewer",))}
    assert client.get(BASE, headers=viewer).status_code == 403
    assert client.get(f"{BASE}/{row.id}", headers=viewer).status_code == 403
    assert client.post(BASE, json=_create_payload(), headers=viewer).status_code == 403


def _token_with_roles(roles: tuple[str, ...]) -> str:
    from tests.conftest import make_token

    return make_token(roles=roles)


def test_patch_edits_draft_then_signs(client, auth_headers):
    headers = auth_headers()
    created = client.post(BASE, json=_create_payload(), headers=headers).json()
    auth_id = created["id"]

    resp = client.patch(
        f"{BASE}/{auth_id}",
        json={"guest_display_name": "虚构嘉宾戊", "usage_channels": ["official_account"]},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["guest_display_name"] == "虚构嘉宾戊"
    assert resp.json()["usage_channels"] == ["official_account"]
    assert resp.json()["status"] == "draft"

    resp = client.patch(
        f"{BASE}/{auth_id}",
        json={
            "status": "signed",
            "signed_at": "2026-02-01T09:30:00+08:00",
            "file_asset_key": "podcast/authorizations/guest-e/scan.pdf",
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "signed"
    assert resp.json()["file_available"] is True

    # 签署后不可再改（补签或撤销是正确动作）
    resp = client.patch(
        f"{BASE}/{auth_id}", json={"guest_display_name": "改名"}, headers=headers
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "not_editable"


def test_patch_sign_without_material_conflicts(client, auth_headers):
    headers = auth_headers()
    created = client.post(BASE, json=_create_payload(), headers=headers).json()
    resp = client.patch(f"{BASE}/{created['id']}", json={"status": "signed"}, headers=headers)
    assert resp.status_code == 409
    assert resp.json()["code"] == "signed_incomplete"


def test_patch_rejects_invalid_merged_state(client, auth_headers):
    headers = auth_headers()
    created = client.post(BASE, json=_create_payload(), headers=headers).json()
    auth_id = created["id"]

    resp = client.patch(
        f"{BASE}/{auth_id}", json={"valid_until": "2025-01-01"}, headers=headers
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "invalid_valid_range"

    resp = client.patch(f"{BASE}/{auth_id}", json={"status": "expired"}, headers=headers)
    assert resp.status_code == 422


def test_patch_optimistic_lock(client, auth_headers):
    headers = auth_headers()
    created = client.post(BASE, json=_create_payload(), headers=headers).json()
    auth_id = created["id"]
    stale = created["updated_at"]

    first = client.patch(
        f"{BASE}/{auth_id}",
        json={"guest_display_name": "第一次改名", "expected_updated_at": stale},
        headers=headers,
    )
    assert first.status_code == 200, first.text

    second = client.patch(
        f"{BASE}/{auth_id}",
        json={"guest_display_name": "第二次改名", "expected_updated_at": stale},
        headers=headers,
    )
    assert second.status_code == 409
    assert second.json()["code"] == "stale_write"


def test_revoke_signed_then_terminal(client, auth_headers, reload_auth):
    headers = auth_headers()
    created = client.post(
        BASE,
        json=_create_payload(
            status="signed",
            signed_at="2026-01-02T10:00:00+08:00",
            file_asset_key="podcast/authorizations/guest-f/scan.pdf",
        ),
        headers=headers,
    ).json()

    resp = client.post(
        f"{BASE}/{created['id']}/revoke",
        json={"revoked_reason": "客户要求停止使用声音素材"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "revoked"
    assert body["revoked_reason"] == "客户要求停止使用声音素材"
    assert body["revoked_by"] == str(ACTOR_ID)
    assert body["revoked_at"] is not None
    assert body["file_available"] is False

    again = client.post(
        f"{BASE}/{created['id']}/revoke",
        json={"revoked_reason": "重复撤销应当被拒绝"},
        headers=headers,
    )
    assert again.status_code == 409
    assert again.json()["code"] == "invalid_transition"

    row = reload_auth(uuid.UUID(created["id"]))
    assert row.status == "revoked"


def test_revoke_reason_validation(client, auth_headers, make_auth):
    row = make_auth()
    resp = client.post(
        f"{BASE}/{row.id}/revoke", json={"revoked_reason": "太短"}, headers=auth_headers()
    )
    assert resp.status_code == 422


def test_revoke_expired_conflict(client, auth_headers, make_auth):
    row = make_auth(
        status="expired",
        expired_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        valid_from=date(2024, 1, 1),
        valid_until=date(2025, 12, 31),
    )
    resp = client.post(
        f"{BASE}/{row.id}/revoke",
        json={"revoked_reason": "过期件不能再撤销"},
        headers=auth_headers(),
    )
    assert resp.status_code == 409


def test_delete_soft_deletes_only_admin(client, auth_headers, make_auth):
    row = make_auth(status="draft", signed_at=None, file_asset_key=None)
    assert client.delete(f"{BASE}/{row.id}", headers=auth_headers()).status_code == 403

    admin = auth_headers(roles=("podcast_admin",), actor_id=uuid.UUID("55555555-5555-4555-8555-555555555555"))
    resp = client.delete(f"{BASE}/{row.id}", headers=admin)
    assert resp.status_code == 204
    assert client.get(f"{BASE}/{row.id}", headers=admin).status_code == 404
    listed = client.get(BASE, headers=admin).json()
    assert listed["total"] == 0


def test_delete_blocked_by_published_episode(client, auth_headers, make_auth, make_episode):
    row = make_auth()
    make_episode(row)
    admin = auth_headers(roles=("podcast_admin",))
    resp = client.delete(f"{BASE}/{row.id}", headers=admin)
    assert resp.status_code == 409
    assert resp.json()["code"] == "has_published_episodes"


def test_expire_scan_endpoint_requires_admin(client, auth_headers, make_auth):
    past = datetime.now(timezone.utc).date() - timedelta(days=1)
    row = make_auth(valid_until=past)
    # editor 不能手工触发扫描
    assert client.post(f"{BASE}/expire-scan", headers=auth_headers()).status_code == 403
    admin = auth_headers(roles=("podcast_admin",))
    resp = client.post(f"{BASE}/expire-scan", headers=admin)
    assert resp.status_code == 200, resp.text
    assert resp.json()["expired_count"] == 1
    assert client.get(f"{BASE}/{row.id}", headers=admin).json()["status"] == "expired"
