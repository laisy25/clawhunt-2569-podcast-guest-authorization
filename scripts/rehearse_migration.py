"""迁移演练：一条命令复现「全新库 upgrade -> check -> 对象清单 -> downgrade -> 再 upgrade」。

只用真实 PostgreSQL 16。脚本自己建/删一个演练库，所有 alembic 命令都以子进程真实执行并原样
打印输出与退出码，便于评审对照。

**演练库名固定为 `clawhunt2569_mig`，绝不复用环境变量 DATABASE_URL 指向的库名**（脚本会先 DROP
再 CREATE 目标库）；只从 DATABASE_URL 借用主机/端口/账号，所以 `export DATABASE_URL=<业务库>`
之后直接跑本脚本也不会误删业务库。

用法：
    python scripts/rehearse_migration.py                      # 演练库 = <DATABASE_URL 的主机端口>/clawhunt2569_mig
    python scripts/rehearse_migration.py --database-url postgresql+psycopg://postgres@127.0.0.1:5418/clawhunt2569_mig
    python scripts/rehearse_migration.py --keep     # 演练完保留库，便于手工核查

退出码：0 = 全部步骤成功且回滚干净；1 = 任一步失败。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_URL = "postgresql+psycopg://postgres@127.0.0.1:5418/clawhunt2569_mig"
REHEARSAL_DB = "clawhunt2569_mig"
# downgrade base 之后 alembic_version 会保留（Alembic 自身的行为），所以要核对的是三张业务表。
BUSINESS_TABLES = ("authorization_expiry_run", "guest_authorizations", "podcast_episode")


def default_rehearsal_url() -> str:
    """默认演练库：沿用 DATABASE_URL 的主机/端口/账号，但库名固定为 clawhunt2569_mig。

    关键点：只借坐标，不借库名。本脚本会 DROP/CREATE 目标库，如果沿用 DATABASE_URL 的库名，
    在业务库环境里跑一次演练就会把业务库删掉。没设 DATABASE_URL 时退回本地默认值。
    """
    base = os.environ.get("DATABASE_URL")
    if not base:
        return DEFAULT_URL
    try:
        return make_url(base).set(database=REHEARSAL_DB).render_as_string(hide_password=False)
    except Exception:  # 连接串不合法时退回默认值，由后续连接报错
        return DEFAULT_URL


def say(line: str = "") -> None:
    print(line, flush=True)


def run(cmd: list[str], url: str) -> int:
    """真实执行一条命令，原样打印命令行、stdout+stderr 与退出码。"""
    env = dict(os.environ)
    env["DATABASE_URL"] = url
    env.setdefault("PYTHONPATH", str(ROOT))
    say(f"$ {' '.join(cmd)}")
    proc = subprocess.run(
        cmd, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    for line in output.rstrip().splitlines():
        say(line)
    say(f"[exit {proc.returncode}]")
    say()
    return proc.returncode


def admin_engine(url: str):
    parsed = make_url(url)
    return create_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT", future=True)


def recreate_database(url: str) -> None:
    parsed = make_url(url)
    name = parsed.database
    eng = admin_engine(url)
    try:
        with eng.connect() as conn:
            say(f"$ dropdb --if-exists {name} && createdb {name}")
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        say("全新空库已建（无任何表）")
        say("[exit 0]")
        say()
    finally:
        eng.dispose()


def drop_database(url: str) -> None:
    parsed = make_url(url)
    name = parsed.database
    eng = admin_engine(url)
    try:
        with eng.connect() as conn:
            say(f"$ dropdb {name}  —— 演练库已删除")
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        say("[exit 0]")
        say()
    finally:
        eng.dispose()


def dump_catalog(url: str) -> None:
    """打印表、列、CHECK 约束与索引，证明库结构与模型一致。"""
    eng = create_engine(url, future=True)
    try:
        with eng.connect() as conn:
            tables = conn.execute(
                text(
                    "select table_name from information_schema.tables "
                    "where table_schema = 'public' order by table_name"
                )
            ).scalars().all()
            say("$ psql -c \"\\dt\"  —— public schema 表")
            for table in tables:
                say(table)
            say(f"[共 {len(tables)} 张表]")
            say()

            columns = conn.execute(
                text(
                    "select column_name, data_type, is_nullable from information_schema.columns "
                    "where table_schema = 'public' and table_name = 'guest_authorizations' "
                    "order by ordinal_position"
                )
            ).all()
            say(f"guest_authorizations 字段（{len(columns)} 列）")
            for name, dtype, nullable in columns:
                say(f"  {name:<22} {dtype:<27} null={nullable}")
            say()

            checks = conn.execute(
                text(
                    "select conname, pg_get_constraintdef(oid) from pg_constraint "
                    "where conrelid = 'public.guest_authorizations'::regclass and contype = 'c' "
                    "order by conname"
                )
            ).all()
            say(f"guest_authorizations CHECK 约束（{len(checks)} 条）")
            for name, definition in checks:
                say(f"  {name}: {definition}")
            say()

            indexes = conn.execute(
                text(
                    "select indexdef from pg_indexes where schemaname = 'public' order by indexname"
                )
            ).scalars().all()
            say(f"索引（{len(indexes)} 条，含部分索引）")
            for definition in indexes:
                say(f"  {definition}")
            say()
    finally:
        eng.dispose()


def count_tables(url: str) -> int:
    eng = create_engine(url, future=True)
    try:
        with eng.connect() as conn:
            return conn.execute(
                text(
                    "select count(*) from information_schema.tables "
                    "where table_schema = 'public' and table_name = any(:names)"
                ),
                {"names": list(BUSINESS_TABLES)},
            ).scalar_one()
    finally:
        eng.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Alembic 迁移演练（真实 PostgreSQL 16）")
    parser.add_argument(
        "--database-url",
        default=None,
        help="演练库连接串（会被 DROP/CREATE）；不传则用 DATABASE_URL 的主机端口 + clawhunt2569_mig 库名",
    )
    parser.add_argument("--keep", action="store_true", help="演练结束后保留演练库")
    args = parser.parse_args()
    url = args.database_url or default_rehearsal_url()

    py = sys.executable
    say(f"# 迁移演练（本机真跑，生成时间 {datetime.now():%Y-%m-%d %H:%M:%S}，"
        f"库 {make_url(url).render_as_string(hide_password=True)}）")
    say(f"# 目标库 {make_url(url).database} 将被 DROP 后重建（演练库专用，不复用 DATABASE_URL 的库名）")
    say("顺序：全新库 upgrade head -> current -> alembic check（模型与库零漂移）-> 库内对象清单")
    say("     -> downgrade base（可回滚）-> 再 upgrade head -> current")
    say()

    recreate_database(url)

    if run([py, "-m", "alembic", "upgrade", "head"], url) != 0:
        return 1
    if run([py, "-m", "alembic", "current"], url) != 0:
        return 1
    if run([py, "-m", "alembic", "check"], url) != 0:
        return 1

    dump_catalog(url)

    if run([py, "-m", "alembic", "downgrade", "base"], url) != 0:
        return 1

    leftover = count_tables(url)
    say(f"$ 回滚后核对：业务表残留数 = {leftover}（0 表示 downgrade 干净）")
    say(f"[exit {0 if leftover == 0 else 1}]")
    say()
    if leftover != 0:
        return 1

    if run([py, "-m", "alembic", "upgrade", "head"], url) != 0:
        return 1
    if run([py, "-m", "alembic", "current"], url) != 0:
        return 1

    if args.keep:
        say("$ --keep：演练库已保留，供手工核查")
    else:
        drop_database(url)

    say("REHEARSAL OK：全新库建表、模型零漂移、回滚干净、可再次升级")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
