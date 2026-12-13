"""每日过期扫描任务入口。

用法：
    python -m app.jobs.expire_authorizations                 # 扫描全部机构，输出 JSON 报告
    python -m app.jobs.expire_authorizations --org-id <uuid>  # 只扫某个机构
    python -m app.jobs.expire_authorizations --dry-run        # 只看会过期多少，不写库状态
    python -m app.jobs.expire_authorizations --today 2026-12-04   # 补跑历史日期

报告里的 affected_published_episode_ids 就是通知工单要消费的"受影响的已发布节目 ID 列表"。
退出码：0 正常（含 0 条过期）；1 执行失败（异常信息进 stderr，不含凭据）。
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import date, datetime

from app.config import JobSettings, Settings
from app.db.session import build_engine, build_session_factory
from app.services.expiry import report_to_json, scan_expired, today_in_tz


def _parse_date(raw: str) -> date:
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--today 需要 YYYY-MM-DD") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="嘉宾授权书过期扫描")
    parser.add_argument("--org-id", default=None, help="只扫描指定机构 UUID；缺省扫全部机构")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不修改授权状态")
    parser.add_argument("--today", type=_parse_date, default=None, help="按指定日期判定过期（默认配置时区今天）")
    parser.add_argument("--batch-size", type=int, default=None, help="单批加锁行数，默认取 EXPIRY_SCAN_BATCH")
    return parser


def run(
    argv: list[str] | None = None,
    *,
    settings: Settings | JobSettings | None = None,
    session_factory=None,
    engine=None,
    now: datetime | None = None,
) -> dict:
    args = build_parser().parse_args(argv)
    settings = settings or JobSettings.from_env()
    if session_factory is None:
        engine = engine or build_engine(settings.database_url)
        session_factory = build_session_factory(engine)

    org_id = uuid.UUID(args.org_id) if args.org_id else None
    scan_date = args.today or today_in_tz(settings.timezone, now=now)
    with session_factory() as session:
        report = scan_expired(
            session,
            today=scan_date,
            org_id=org_id,
            dry_run=args.dry_run,
            batch_size=args.batch_size or settings.expiry_batch_size,
            now=now,
        )
        session.commit()
        return report_to_json(report)


def main(argv: list[str] | None = None) -> int:
    try:
        report = run(argv)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - cron 里要看到明确失败原因
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
