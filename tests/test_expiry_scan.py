"""过期扫描：状态置位、受影响已发布节目 ID 列表、幂等、dry-run、机构隔离、CLI。"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from app.config import Settings
from app.db.models import AuthorizationExpiryRun, GuestAuthorization
from app.jobs import expire_authorizations as job
from app.services.expiry import scan_expired, today_in_tz
from tests.conftest import ORG_ID, OTHER_ORG_ID, TEST_URL

PAST = date(2026, 12, 1)
TODAY = date(2026, 12, 10)


def _run(session, *, today=TODAY, org_id=ORG_ID, dry_run=False, batch_size=100) -> dict:
    report = scan_expired(
        session, today=today, org_id=org_id, dry_run=dry_run, batch_size=batch_size
    )
    session.commit()
    return report


def test_expired_authorization_and_affected_published_episodes(
    client, auth_headers, make_auth, make_episode, session, reload_auth
):
    """验收点 1：valid_until 已过的授权在任务运行后为 expired，并返回受影响的节目 ID 列表。"""
    due = make_auth(valid_until=PAST, guest_display_name="虚构嘉宾过期")
    published = make_episode(due, status="published", title="虚构节目·已发布")
    draft_episode = make_episode(due, status="draft", title="虚构节目·草稿")
    archived = make_episode(due, status="archived", title="虚构节目·已归档")

    report = _run(session)

    session.expire_all()
    row = reload_auth(due.id)
    assert row.status == "expired"
    assert row.expired_at is not None
    assert report["expired_count"] == 1
    assert report["expired_authorization_ids"] == [due.id]
    assert report["affected_published_episode_ids"] == [published.id]
    assert published.id not in (draft_episode.id, archived.id)
    assert report["affected"] == [{"authorization_id": due.id, "episode_ids": [published.id]}]

    # 接口侧读到同一个状态，且过期件仍可看历史扫描件
    detail = client.get(
        f"/api/admin/podcast/authorizations/{due.id}", headers=auth_headers()
    ).json()
    assert detail["status"] == "expired"
    assert detail["expired_at"] is not None
    assert detail["file_available"] is True


def test_valid_until_today_is_still_valid(make_auth, session, reload_auth):
    """边界：valid_until 等于今天仍在有效期内，次日才会被扫描置为 expired。"""
    boundary = make_auth(valid_until=TODAY)
    report = _run(session)
    assert report["expired_count"] == 0
    assert reload_auth(boundary.id).status == "signed"

    next_day = _run(session, today=TODAY + timedelta(days=1))
    assert next_day["expired_authorization_ids"] == [boundary.id]
    assert reload_auth(boundary.id).status == "expired"


def test_scan_is_idempotent(make_auth, make_episode, session):
    due = make_auth(valid_until=PAST)
    make_episode(due)
    first = _run(session)
    second = _run(session)
    assert first["expired_count"] == 1
    assert second["expired_count"] == 0
    assert second["affected_published_episode_ids"] == []
    assert second["run_id"] != first["run_id"]


def test_scan_ignores_future_perpetual_draft_and_revoked(make_auth, session):
    make_auth(valid_until=date(2027, 1, 1))  # 未到期
    make_auth(valid_until=None)  # 长期
    make_auth(status="draft", signed_at=None, file_asset_key=None, valid_until=PAST)  # 草稿
    make_auth(
        status="revoked",
        valid_until=PAST,
        revoked_reason="嘉宾撤回授权",
        revoked_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
    )
    report = _run(session)
    assert report["expired_count"] == 0


def test_dry_run_reports_but_does_not_write(client, auth_headers, make_auth, session, reload_auth):
    due = make_auth(valid_until=PAST)
    report = _run(session, dry_run=True)
    assert report["dry_run"] is True
    assert report["expired_authorization_ids"] == [due.id]
    assert reload_auth(due.id).status == "signed"


def test_scan_is_org_scoped(make_auth, session, reload_auth):
    mine = make_auth(valid_until=PAST)
    other = make_auth(valid_until=PAST, org_id=OTHER_ORG_ID, guest_display_name="虚构嘉宾·他机构")
    report = _run(session)
    assert report["expired_authorization_ids"] == [mine.id]
    assert reload_auth(mine.id).status == "expired"
    assert reload_auth(other.id).status == "signed"


def test_scan_multiple_batches(make_auth, make_episode, session):
    rows = [make_auth(valid_until=PAST, guest_display_name=f"虚构嘉宾{i}") for i in range(5)]
    episodes = [make_episode(row, status="published") for row in rows]
    report = _run(session, batch_size=2)
    assert report["expired_count"] == 5
    assert set(report["affected_published_episode_ids"]) == {e.id for e in episodes}
    assert len(report["affected"]) == 5


def test_run_record_persisted(make_auth, make_episode, session):
    due = make_auth(valid_until=PAST)
    episode = make_episode(due)
    report = _run(session)
    run_row = session.execute(
        select(AuthorizationExpiryRun).where(AuthorizationExpiryRun.id == report["run_id"])
    ).scalar_one()
    assert run_row.org_id == ORG_ID
    assert run_row.scan_date == TODAY
    assert run_row.expired_count == 1
    assert run_row.authorization_ids == [due.id]
    assert run_row.affected_episode_ids == [episode.id]
    assert run_row.dry_run is False


def test_affected_episode_list_sorted_and_unique(make_auth, make_episode, session):
    first = make_auth(valid_until=PAST, guest_display_name="虚构嘉宾一")
    second = make_auth(valid_until=date(2026, 11, 1), guest_display_name="虚构嘉宾二")
    e1 = make_episode(first, title="节目 1")
    e2 = make_episode(second, title="节目 2")
    report = _run(session)
    assert report["affected_published_episode_ids"] == sorted([e1.id, e2.id])


def test_cross_org_episode_is_not_reported(make_auth, make_episode, session):
    """关联规范：已发布节目必须与授权书同机构；跨机构脏数据不进通知名单。"""
    due = make_auth(valid_until=PAST)
    same_org = make_episode(due, title="节目·同机构")
    make_episode(due, title="节目·跨机构", org_id=OTHER_ORG_ID)

    report = _run(session)

    assert report["expired_count"] == 1
    assert report["affected_published_episode_ids"] == [same_org.id]
    assert report["affected"] == [{"authorization_id": due.id, "episode_ids": [same_org.id]}]


def test_today_in_timezone_boundary():
    # UTC 17:00 = 上海次日 01:00
    moment = datetime(2026, 12, 5, 17, 0, tzinfo=timezone.utc)
    assert today_in_tz("Asia/Shanghai", now=moment) == date(2026, 12, 6)
    moment = datetime(2026, 12, 5, 15, 59, tzinfo=timezone.utc)
    assert today_in_tz("Asia/Shanghai", now=moment) == date(2026, 12, 5)


def test_concurrent_scan_skips_locked_rows(make_auth, session_factory, reload_auth):
    """多副本并行：被别的实例锁住的行本轮跳过（SKIP LOCKED），既不重复计数也不漏账。

    这条用例替代"只靠注释声称并发安全"：实例 A 起事务锁住两行，实例 B 同时扫描必须拿到 0 条；
    随后 A 在同一个事务里把这两行置为 expired 并提交，最终两条各被置位一次。
    """
    first = make_auth(valid_until=PAST, guest_display_name="并发嘉宾甲")
    second = make_auth(valid_until=PAST, guest_display_name="并发嘉宾乙")

    holder = session_factory()  # 实例 A
    other = session_factory()  # 实例 B
    try:
        # A：dry-run 只报不写，但 FOR UPDATE 的锁是真的，事务保持打开
        held = scan_expired(holder, today=TODAY, org_id=ORG_ID, dry_run=True, batch_size=100)
        assert set(held["expired_authorization_ids"]) == {first.id, second.id}

        # B：同一时刻扫描，两行都被 A 锁着 → SKIP LOCKED 全跳过，本轮 0 条
        skipped = scan_expired(other, today=TODAY, org_id=ORG_ID, batch_size=100)
        other.commit()
        assert skipped["expired_count"] == 0
        assert skipped["expired_authorization_ids"] == []
        assert skipped["affected_published_episode_ids"] == []

        # A：继续在它持有锁的事务里置位并提交（抢到锁的实例负责落库）
        done = scan_expired(holder, today=TODAY, org_id=ORG_ID, batch_size=100)
        holder.commit()
        assert set(done["expired_authorization_ids"]) == {first.id, second.id}
    finally:
        holder.close()
        other.close()

    # 真正落库的只有 A 的第二轮：2 条；B 的 0 条说明锁住的行没有被重复计数
    assert skipped["expired_count"] + done["expired_count"] == 2
    assert reload_auth(first.id).status == "expired"
    assert reload_auth(second.id).status == "expired"


def test_job_run_returns_notification_ready_json(make_auth, make_episode, session_factory, settings):
    due = make_auth(valid_until=PAST)
    episode = make_episode(due)
    report = job.run(
        ["--today", TODAY.isoformat()],
        settings=settings,
        session_factory=session_factory,
    )
    assert report["scan_date"] == TODAY.isoformat()
    assert report["expired_count"] == 1
    assert report["affected_published_episode_ids"] == [str(episode.id)]
    assert report["expired_authorization_ids"] == [str(due.id)]
    assert report["affected"][0]["episode_ids"] == [str(episode.id)]
    json.dumps(report)  # 必须能被通知工单直接序列化消费


def test_job_main_prints_json_with_env(make_auth, monkeypatch, capsys):
    make_auth(valid_until=PAST)
    # 扫描任务只需要库与时区，不需要对象存储/IAM 凭据
    monkeypatch.setenv("DATABASE_URL", TEST_URL)
    monkeypatch.setenv("APP_TIMEZONE", "Asia/Shanghai")
    monkeypatch.delenv("STORAGE_BUCKET", raising=False)
    monkeypatch.delenv("STORAGE_ENDPOINT", raising=False)
    monkeypatch.delenv("STORAGE_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("STORAGE_ACCESS_KEY_SECRET", raising=False)
    monkeypatch.delenv("IAM_HS256_SECRET", raising=False)

    code = job.main(["--today", TODAY.isoformat(), "--org-id", str(ORG_ID)])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["expired_count"] == 1
    assert payload["org_id"] == str(ORG_ID)
