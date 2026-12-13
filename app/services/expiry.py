"""每日过期扫描：把 valid_until 已过的 signed 授权置为 expired，并输出受影响的已发布节目 ID。

可重入：同一份授权第二次扫描时状态已是 expired，不再命中；多实例同时跑靠
`FOR UPDATE SKIP LOCKED` 分批抢锁，抢不到的行由另一实例处理，不会重复计数。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models import (
    EPISODE_PUBLISHED,
    STATUS_EXPIRED,
    STATUS_SIGNED,
    AuthorizationExpiryRun,
    GuestAuthorization,
    PodcastEpisode,
)


def today_in_tz(tz_name: str, now: datetime | None = None) -> date:
    """按配置时区取"今天"。Windows 缺 IANA 数据库时退化为固定 +08:00（本平台唯一时区）。"""
    moment = now or datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo

        return moment.astimezone(ZoneInfo(tz_name)).date()
    except Exception:  # pragma: no cover - 仅在缺 tzdata 的机器上走到
        offset = timedelta(hours=8) if tz_name == "Asia/Shanghai" else timedelta(0)
        return moment.astimezone(timezone(offset)).date()


def _due_ids(
    session: Session,
    *,
    today: date,
    org_id: uuid.UUID | None,
    batch_size: int,
) -> list[uuid.UUID]:
    stmt = (
        select(GuestAuthorization.id)
        .where(
            GuestAuthorization.status == STATUS_SIGNED,
            GuestAuthorization.valid_until.isnot(None),
            GuestAuthorization.valid_until < today,
            GuestAuthorization.deleted_at.is_(None),
        )
        .order_by(GuestAuthorization.valid_until.asc(), GuestAuthorization.id.asc())
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    if org_id is not None:
        stmt = stmt.where(GuestAuthorization.org_id == org_id)
    return list(session.execute(stmt).scalars())


def scan_expired(
    session: Session,
    *,
    today: date,
    org_id: uuid.UUID | None = None,
    dry_run: bool = False,
    batch_size: int = 200,
    now: datetime | None = None,
    max_batches: int = 1000,
) -> dict:
    """返回可直接 JSON 序列化的报告；同时落一行 authorization_expiry_run 供通知工单取数。"""
    if batch_size <= 0:
        raise ValueError("batch_size 必须为正整数")
    now = now or datetime.now(timezone.utc)

    expired_ids: list[uuid.UUID] = []
    batches = 0
    while batches < max_batches:
        batches += 1
        ids = _due_ids(session, today=today, org_id=org_id, batch_size=batch_size)
        if not ids:
            break
        if not dry_run:
            session.execute(
                update(GuestAuthorization)
                .where(
                    GuestAuthorization.id.in_(ids),
                    GuestAuthorization.status == STATUS_SIGNED,
                )
                .values(status=STATUS_EXPIRED, expired_at=now)
                .execution_options(synchronize_session=False)
            )
        expired_ids.extend(ids)
        if len(ids) < batch_size:
            break
    session.flush()

    affected: list[dict] = []
    episode_ids: list[uuid.UUID] = []
    if expired_ids:
        # "已发布"按三个条件取：status='published'、未软删除、且与授权书同机构。
        # 同机构这一条要 join 授权表比较 org_id：外键只能保证 id 存在，跨机构脏数据不该被通知到。
        rows = session.execute(
            select(PodcastEpisode.guest_authorization_id, PodcastEpisode.id)
            .join(
                GuestAuthorization,
                GuestAuthorization.id == PodcastEpisode.guest_authorization_id,
            )
            .where(
                PodcastEpisode.guest_authorization_id.in_(expired_ids),
                PodcastEpisode.status == EPISODE_PUBLISHED,
                PodcastEpisode.deleted_at.is_(None),
                PodcastEpisode.org_id == GuestAuthorization.org_id,
            )
            .order_by(PodcastEpisode.id)
        ).all()
        by_auth: dict[uuid.UUID, list[uuid.UUID]] = {}
        for auth_id, episode_id in rows:
            by_auth.setdefault(auth_id, []).append(episode_id)
            if episode_id not in episode_ids:
                episode_ids.append(episode_id)
        for auth_id in expired_ids:
            affected.append(
                {"authorization_id": auth_id, "episode_ids": by_auth.get(auth_id, [])}
            )
        episode_ids.sort()

    run = AuthorizationExpiryRun(
        org_id=org_id,
        scan_date=today,
        dry_run=dry_run,
        expired_count=len(expired_ids),
        authorization_ids=expired_ids,
        affected_episode_ids=episode_ids,
    )
    session.add(run)
    session.flush()

    return {
        "run_id": run.id,
        "org_id": org_id,
        "scan_date": today,
        "dry_run": dry_run,
        "expired_count": len(expired_ids),
        "expired_authorization_ids": expired_ids,
        "affected_published_episode_ids": episode_ids,
        "affected": affected,
        "scanned_at": now,
    }


def report_to_json(report: dict) -> dict:
    """把 UUID/date/datetime 转成字符串，供 CLI 输出与通知工单直接消费。"""
    def _iso(value):
        return value.isoformat() if hasattr(value, "isoformat") else value

    return {
        "run_id": str(report["run_id"]),
        "org_id": str(report["org_id"]) if report["org_id"] else None,
        "scan_date": _iso(report["scan_date"]),
        "dry_run": report["dry_run"],
        "expired_count": report["expired_count"],
        "expired_authorization_ids": [str(i) for i in report["expired_authorization_ids"]],
        "affected_published_episode_ids": [str(i) for i in report["affected_published_episode_ids"]],
        "affected": [
            {
                "authorization_id": str(item["authorization_id"]),
                "episode_ids": [str(e) for e in item["episode_ids"]],
            }
            for item in report["affected"]
        ],
        "scanned_at": _iso(report["scanned_at"]),
    }
