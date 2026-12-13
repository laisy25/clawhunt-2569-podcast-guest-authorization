"""循环验证：任意输入 + 标准答案可复算。

做法：按固定 seed 随机生成 K 份数据集，每份都包含 signed / draft / revoked / expired /
长期 / 软删除 的授权，以及 published / draft / archived / 软删除 / 跨机构 / 挂在别人授权上的
节目。标准答案（期望过期集合、期望受影响的已发布节目 ID）由本脚本里一段**纯 Python 的独立
口径**算出，不调用 app.services.expiry 的任何代码，避免"用实现证明实现"。然后把数据写进真实
PostgreSQL，跑扫描任务，逐条比对：

  1. expired_authorization_ids 与标准答案集合一致；
  2. affected_published_episode_ids 与标准答案一致且升序去重；
  3. affected 按授权分组的节目 ID 一致；
  4. 库里被置位成 expired 的行集合与标准答案一致；
  5. authorization_expiry_run 落了一行，且计数与报告一致。

用法（同一 seed 任何机器上结果相同，标准答案可手工复算）：
    python scripts/verify_loop.py                      # 20 份数据集，seed=20261212
    python scripts/verify_loop.py --cases 50 --seed 7  # 换输入规模
    python scripts/verify_loop.py --dump-json out.json # 把每份输入与标准答案落盘

退出码：0 = K 份全部一致；1 = 有分歧（逐条打印差异）。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import sys as _sys

ROOT = Path(__file__).resolve().parents[1]
_sys.path.insert(0, str(ROOT))

from alembic import command  # noqa: E402
from alembic.config import Config as AlembicConfig  # noqa: E402
from sqlalchemy import create_engine, select, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.db.models import (  # noqa: E402
    AuthorizationExpiryRun,
    GuestAuthorization,
    PodcastEpisode,
)
from app.services.expiry import report_to_json, scan_expired  # noqa: E402

DEFAULT_URL = "postgresql+psycopg://postgres@127.0.0.1:5418/clawhunt2569_test"
ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE = uuid.UUID("22222222-2222-4222-8222-222222222222")
OTHER_ORG = uuid.UUID("33333333-3333-4333-8333-333333333333")
CHANNELS = ["mini_program", "podcast_platforms", "official_account", "video_channel"]


def ensure_database(url: str) -> None:
    parsed = make_url(url)
    admin = create_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            if not conn.execute(
                text("select 1 from pg_database where datname = :n"), {"n": parsed.database}
            ).scalar():
                conn.execute(text(f'CREATE DATABASE "{parsed.database}"'))
    finally:
        admin.dispose()


def upgrade(url: str) -> None:
    cfg = AlembicConfig(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")


def build_case(rng: random.Random, today: date) -> dict:
    """生成一份随机输入（只用虚构数据），返回可直接写库的原始行描述。"""
    offices = [ORG, OTHER_ORG]
    auths, episodes = [], []
    for index in range(rng.randint(4, 14)):
        org = rng.choice(offices)
        status = rng.choices(
            ["signed", "draft", "revoked", "expired"], weights=[6, 2, 1, 1]
        )[0]
        # valid_until：已过 / 等于今天 / 未来 / 长期（None）
        until_kind = rng.choices(["past", "today", "future", "none"], weights=[5, 2, 3, 1])[0]
        if until_kind == "past":
            valid_until = today - timedelta(days=rng.randint(1, 400))
        elif until_kind == "today":
            valid_until = today
        elif until_kind == "future":
            valid_until = today + timedelta(days=rng.randint(1, 400))
        else:
            valid_until = None
        valid_from = (valid_until or today) - timedelta(days=rng.randint(1, 300))
        deleted_at = (
            datetime.now(timezone.utc) - timedelta(days=rng.randint(1, 9))
            if rng.random() < 0.15
            else None
        )
        auths.append(
            dict(
                key=f"auth-{index}",
                org_id=org,
                site_id=SITE,
                guest_display_name=f"虚构嘉宾{index}",
                member_company_id=None,
                scope_voice=rng.random() < 0.8,
                scope_portrait=rng.random() < 0.5,
                scope_program=rng.random() < 0.5,
                usage_channels=rng.sample(CHANNELS, rng.randint(1, 4)),
                valid_from=valid_from,
                valid_until=valid_until,
                signed_at=datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc)
                if status != "draft"
                else None,
                file_asset_key="podcast/authorizations/" + uuid.UUID(int=rng.getrandbits(128)).hex + ".pdf"
                if status != "draft"
                else None,
                status=status,
                revoked_reason="虚构撤销原因" if status == "revoked" else None,
                revoked_at=datetime(2026, 2, 2, 10, 0, tzinfo=timezone.utc)
                if status == "revoked"
                else None,
                expired_at=datetime(2026, 3, 2, 10, 0, tzinfo=timezone.utc)
                if status == "expired"
                else None,
                deleted_at=deleted_at,
            )
        )
    for auth in auths:  # 库层 CHECK：三项范围至少一项为真
        if not (auth["scope_voice"] or auth["scope_portrait"] or auth["scope_program"]):
            auth["scope_voice"] = True
    for index in range(rng.randint(6, 26)):
        link_key = rng.choice([a["key"] for a in auths] + [None])
        owner = next((a for a in auths if a["key"] == link_key), None)
        entries = rng.choices(["published", "draft", "scheduled", "archived"], weights=[6, 2, 1, 1])[0]
        episodes.append(
            dict(
                key=f"ep-{index}",
                org_id=owner["org_id"] if owner else rng.choice(offices),
                site_id=SITE,
                title=f"虚构节目{index}",
                status=entries,
                published_at=datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc) if entries == "published" else None,
                guest_authorization_key=link_key,
                deleted_at=datetime.now(timezone.utc) - timedelta(days=rng.randint(1, 5))
                if rng.random() < 0.12
                else None,
            )
        )
    return dict(auths=auths, episodes=episodes, batch_size=rng.randint(1, 5))


def oracle(case: dict, today: date) -> dict:
    """标准答案：照任务需求用纯 Python 复算，不 import 扫描实现。"""
    due = [
        a
        for a in case["auths"]
        if a["status"] == "signed"
        and a["valid_until"] is not None
        and a["valid_until"] < today
        and a["deleted_at"] is None
    ]
    due_keys = {a["key"] for a in due}
    org_of = {a["key"]: a["org_id"] for a in case["auths"]}
    hit = [
        e
        for e in case["episodes"]
        if e["guest_authorization_key"] in due_keys
        and e["status"] == "published"
        and e["deleted_at"] is None
        and e["org_id"] == org_of[e["guest_authorization_key"]]
    ]
    return {
        "expired_keys": due_keys,
        "episode_keys": sorted(e["key"] for e in hit),
        "by_auth": {
            key: sorted(e["key"] for e in hit if e["guest_authorization_key"] == key)
            for key in sorted(due_keys)
        },
    }


def load_case(session, case: dict) -> dict:
    ids = {}
    for row in case["auths"]:
        values = {k: v for k, v in row.items() if k not in ("key",)}
        obj = GuestAuthorization(**values)
        session.add(obj)
        session.flush()
        ids[row["key"]] = obj.id
    for row in case["episodes"]:
        values = {k: v for k, v in row.items() if k not in ("key", "guest_authorization_key")}
        values["guest_authorization_id"] = ids.get(row["guest_authorization_key"])
        obj = PodcastEpisode(**values)
        session.add(obj)
        session.flush()
        ids[row["key"]] = obj.id
    session.commit()
    return ids


def main() -> int:
    parser = argparse.ArgumentParser(description="过期扫描循环验证（随机输入 + 独立标准答案复算）")
    parser.add_argument("--cases", type=int, default=20)
    parser.add_argument("--seed", type=int, default=20261212)
    parser.add_argument("--database-url", default=os.environ.get("TEST_DATABASE_URL")
                        or os.environ.get("DATABASE_URL") or DEFAULT_URL)
    parser.add_argument("--dump-json", default=None)
    args = parser.parse_args()

    url = args.database_url
    ensure_database(url)
    upgrade(url)
    engine = create_engine(url, pool_pre_ping=True, future=True)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    today = date.today()

    mismatches = 0
    dumps = []
    for case_no in range(1, args.cases + 1):
        rng = random.Random(args.seed * 1000 + case_no)
        case = build_case(rng, today)
        expected = oracle(case, today)
        with session_factory() as session:
            session.execute(
                text("TRUNCATE authorization_expiry_run, podcast_episode, guest_authorizations CASCADE")
            )
            session.commit()
            ids = load_case(session, case)
            report = scan_expired(
                session, today=today, batch_size=case["batch_size"]
            )
            session.commit()
            got_expired = sorted(report_to_json(report)["expired_authorization_ids"])
            got_episodes = report_to_json(report)["affected_published_episode_ids"]
            got_by_auth = {
                item["authorization_id"]: sorted(item["episode_ids"])
                for item in report_to_json(report)["affected"]
            }
            rows = session.execute(
                select(GuestAuthorization.id).where(GuestAuthorization.status == "expired")
            ).scalars().all()
            runs = session.execute(select(AuthorizationExpiryRun)).scalars().all()

        want_expired = sorted(str(ids[k]) for k in expected["expired_keys"])
        want_episodes = [str(ids[k]) for k in expected["episode_keys"]]
        want_by_auth = {
            str(ids[k]): sorted(str(ids[e]) for e in v) for k, v in expected["by_auth"].items()
        }
        # 数据集里本来就写成 expired 的行也留在库里；比对时把扫描之外的既有行算进期望
        preexisting = {str(ids[row["key"]]) for row in case["auths"] if row["status"] == "expired"}
        problems = []
        if got_expired != want_expired:
            problems.append(f"过期集合 {got_expired} != {want_expired}")
        if sorted(got_episodes) != sorted(want_episodes):
            problems.append(f"节目列表 {sorted(got_episodes)} != {sorted(want_episodes)}")
        if {k: sorted(v) for k, v in got_by_auth.items()} != want_by_auth:
            problems.append(f"分组 {got_by_auth} != {want_by_auth}")
        if {str(r) for r in rows} != set(want_expired) | preexisting:
            problems.append("库里 expired 行集合与标准答案不一致")
        if len(runs) != 1 or runs[0].expired_count != len(want_expired):
            problems.append("authorization_expiry_run 留痕缺失或计数不符")
        if report_to_json(report)["expired_count"] != len(want_expired):
            problems.append("报告 expired_count 与标准答案不一致")

        if problems:
            mismatches += 1
            print(f"case {case_no:02d}: ❌ " + "；".join(problems))
        else:
            print(
                f"case {case_no:02d}: ✅ 授权 {len(case['auths']):2d} / 应过期 {len(want_expired):2d} "
                f"/ 节目 {len(case['episodes']):2d} / 命中 {len(want_episodes):2d} / batch={case['batch_size']} 一致"
            )
        dumps.append(
            {
                "case": case_no,
                "seed": args.seed * 1000 + case_no,
                "batch_size": case["batch_size"],
                "expected": {k: sorted(v) if isinstance(v, set) else v for k, v in expected.items()},
                "report": report_to_json(report),
                "ok": not problems,
            }
        )

    engine.dispose()
    if args.dump_json:
        Path(args.dump_json).write_text(
            json.dumps(dumps, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        print(f"输入与标准答案已写入 {args.dump_json}")
    ok = args.cases - mismatches
    print(f"\n{ok}/{args.cases} 一致（seed={args.seed}，库 {url.split('@')[-1]}）")
    return 0 if mismatches == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
