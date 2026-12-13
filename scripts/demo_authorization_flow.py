"""端到端演示：真 HTTP（uvicorn）+ 真 PostgreSQL（Alembic 迁移后的库）。

覆盖：建单 → 签署 → 10 分钟签名下载链接 → 非编辑角色 403 → 撤销终态 →
过期扫描任务输出受影响节目 ID → 过期后可下载 → 管理员软删除。

用法（先起服务）：
    python scripts/demo_authorization_flow.py --base-url http://127.0.0.1:8819
环境变量：DATABASE_URL、IAM_HS256_SECRET 与所连服务一致。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# 允许 `python scripts/demo_authorization_flow.py` 直接跑：把仓库根加进 sys.path，
# 不依赖调用方先设 PYTHONPATH。
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.config import database_url  # noqa: E402
from app.db.models import PodcastEpisode  # noqa: E402

ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
EDITOR_ID = uuid.UUID("44444444-4444-4444-8444-444444444444")
ADMIN_ID = uuid.UUID("55555555-5555-4555-8555-555555555555")
COMPANY_ID = uuid.UUID("66666666-6666-4666-8666-666666666666")
BASE = "/api/admin/podcast/authorizations"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def token(secret: str, roles: tuple[str, ...], actor_id: uuid.UUID) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    header = {"alg": "HS256", "typ": "JWT"}
    claims = {
        "sub": str(actor_id),
        "org_id": str(ORG_ID),
        "site_id": str(SITE_ID),
        "roles": list(roles),
        "iat": now,
        "exp": now + 900,
        "iss": os.environ.get("IAM_ISSUER") or "demo-iam",
    }
    signing_input = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(claims).encode())}"
    signature = hmac.new(secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{_b64(signature)}"


def show(step: str, detail: str) -> None:
    print(f"[{step}] {detail}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8819")
    args = parser.parse_args()

    secret = os.environ["IAM_HS256_SECRET"]
    editor = {"Authorization": f"Bearer {token(secret, ('podcast_editor',), EDITOR_ID)}"}
    admin = {"Authorization": f"Bearer {token(secret, ('podcast_admin',), ADMIN_ID)}"}
    viewer = {"Authorization": f"Bearer {token(secret, ('podcast_viewer',), EDITOR_ID)}"}

    client = httpx.Client(base_url=args.base_url, timeout=20, trust_env=False)
    failures: list[str] = []

    def expect(label: str, actual, wanted) -> None:
        if actual != wanted:
            failures.append(f"{label}: 期望 {wanted}，实际 {actual}")
            print(f"[FAIL] {label}: 期望 {wanted}，实际 {actual}")
        else:
            print(f"[OK] {label} = {wanted}")

    today_sh = (datetime.now(timezone.utc) + timedelta(hours=8)).date()

    print("== 1. 健康检查 ==")
    expect("GET /healthz", client.get("/healthz").json(), {"status": "ok"})

    print("\n== 2. 建单（draft）与签署 ==")
    today = date(2026, 12, 5)
    payload = {
        "guest_display_name": "虚构嘉宾甲",
        "member_company_id": str(COMPANY_ID),
        "scope_voice": True,
        "scope_portrait": True,
        "scope_program": True,
        "usage_channels": ["mini_program", "podcast_platforms", "official_account"],
        "valid_from": "2026-01-01",
        "valid_until": "2027-12-31",
    }
    resp = client.post(BASE, json=payload, headers=editor)
    expect("POST 建单", resp.status_code, 201)
    created = resp.json()
    auth_id = created["id"]
    show("建单", f"id={auth_id} status={created['status']} org={created['org_id']}")

    resp = client.patch(
        f"{BASE}/{auth_id}",
        json={
            "status": "signed",
            "signed_at": "2026-12-05T10:00:00+08:00",
            "file_asset_key": "podcast/authorizations/2026/guest-a/authorization.pdf",
        },
        headers=editor,
    )
    expect("PATCH 签署", resp.status_code, 200)
    expect("签署后状态", resp.json()["status"], "signed")

    print("\n== 3. 扫描件下载链接 ==")
    resp = client.get(f"{BASE}/{auth_id}/file-url", headers=editor)
    expect("编辑角色取链接", resp.status_code, 200)
    link = resp.json()
    show("链接有效期", f"{link['expires_in']} 秒，expires_at={link['expires_at']}")
    parsed = urlparse(link["url"])
    show("链接形态", f"{parsed.scheme}://{parsed.netloc}{parsed.path}")
    show("签名参数", "X-Amz-Expires=600 & X-Amz-Signature 长度 "
         + str(len(parsed.query.split("X-Amz-Signature=")[-1])))

    resp = client.get(f"{BASE}/{auth_id}/file-url", headers=viewer)
    expect("podcast_viewer 取链接", resp.status_code, 403)
    show("403 返回", json.dumps(resp.json(), ensure_ascii=False))

    print("\n== 4. 状态机守卫 ==")
    resp = client.patch(f"{BASE}/{auth_id}", json={"guest_display_name": "改名"}, headers=editor)
    expect("已签署再编辑", resp.status_code, 409)
    show("409 返回", json.dumps(resp.json(), ensure_ascii=False))

    resp = client.post(
        f"{BASE}/{auth_id}/revoke",
        json={"revoked_reason": "嘉宾书面撤回声音与肖像授权"},
        headers=editor,
    )
    expect("撤销", resp.status_code, 200)
    expect("撤销后状态", resp.json()["status"], "revoked")
    resp = client.post(
        f"{BASE}/{auth_id}/revoke", json={"revoked_reason": "重复撤销应被拒绝"}, headers=editor
    )
    expect("重复撤销", resp.status_code, 409)

    print("\n== 5. 过期扫描任务（含受影响节目 ID）==")
    due_payload = dict(payload)
    due_payload.update(
        {
            "guest_display_name": "虚构嘉宾乙（授权已到期）",
            "valid_from": (today_sh - timedelta(days=400)).isoformat(),
            "valid_until": (today_sh - timedelta(days=2)).isoformat(),
            "status": "signed",
            "signed_at": "2025-10-01T10:00:00+08:00",
            "file_asset_key": "podcast/authorizations/2025/guest-b/authorization.pdf",
        }
    )
    due = client.post(BASE, json=due_payload, headers=editor).json()
    show("到期授权", f"id={due['id']} valid_until={due['valid_until']} status={due['status']}")

    engine = create_engine(database_url(), future=True)
    Session = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    with Session() as session:
        episode = PodcastEpisode(
            org_id=ORG_ID,
            site_id=SITE_ID,
            title="虚构节目·已发布一期",
            status="published",
            published_at=datetime.now(timezone.utc),
            guest_authorization_id=uuid.UUID(due["id"]),
        )
        session.add(episode)
        session.commit()
        episode_id = str(episode.id)
    show("关联已发布节目", episode_id)

    env = dict(os.environ)
    env["DATABASE_URL"] = os.environ["DATABASE_URL"]
    env.setdefault("PYTHONPATH", ROOT)
    out = subprocess.run(
        [sys.executable, "-m", "app.jobs.expire_authorizations", "--today", today_sh.isoformat(),
         "--org-id", str(ORG_ID)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    expect("扫描任务退出码", out.returncode, 0)
    report = json.loads(out.stdout)
    show("扫描报告", json.dumps(
        {k: report[k] for k in ("scan_date", "expired_count", "expired_authorization_ids",
                                "affected_published_episode_ids")},
        ensure_ascii=False,
    ))
    expect("受影响节目包含已发布节目", episode_id in report["affected_published_episode_ids"], True)
    expect("过期条数", report["expired_count"], 1)

    detail = client.get(f"{BASE}/{due['id']}", headers=editor).json()
    expect("扫描后状态", detail["status"], "expired")
    expect("过期件仍可下载", client.get(f"{BASE}/{due['id']}/file-url", headers=editor).status_code, 200)

    print("\n== 6. 手工触发扫描（dry-run）与软删除 ==")
    resp = client.post(f"{BASE}/expire-scan", params={"dry_run": "true"}, headers=admin)
    expect("POST expire-scan", resp.status_code, 200)
    show("dry-run 报告", json.dumps(resp.json()["expired_count"]))

    resp = client.delete(f"{BASE}/{auth_id}", headers=admin)
    expect("管理员软删除", resp.status_code, 204)
    expect("软删除后详情", client.get(f"{BASE}/{auth_id}", headers=admin).status_code, 404)

    engine.dispose()
    print()
    if failures:
        print(f"DEMO FAILED: {len(failures)} 项不通过")
        for item in failures:
            print(" -", item)
        return 1
    print("DEMO OK: 全部断言通过（真 HTTP + 真 PostgreSQL）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
