"""初始化外部数据库（PostgreSQL / MariaDB）：只建库，不建表。

表结构由应用启动时自动创建（``CREATE TABLE IF NOT EXISTS`` + schema 版本保护），
本脚本只负责创建 DSN 指向的 database——此前需要 DBA 手工执行的那一步。

用法（在 ``backend`` 目录执行；不带参数时读取 ``.env`` 的
``STORAGE_DSN`` / ``CHECKPOINT_DSN``，两者都配则各建一次）：

    uv run python scripts/init_db.py
    uv run python scripts/init_db.py "postgresql://user:pass@127.0.0.1:5432/aitester"
    uv run python scripts/init_db.py "mariadb://user:pass@127.0.0.1:3306/aitester"

所需权限：PostgreSQL 账号需 ``CREATEDB``（或超级用户），MariaDB 账号需
``CREATE DATABASE``。密码中的特殊字符须 URL 编码（``@`` 写成 ``%40``）。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

import psycopg
import pymysql
from psycopg import sql

from aitester.config import get_settings
from aitester.storage.engines.mariadb.connection import parse_dsn as parse_mariadb
from aitester.storage.engines.postgres.connection import parse_dsn as parse_postgres


def _create_postgres(dsn: str) -> str:
    t = parse_postgres(dsn)
    # 连维护库 postgres 建目标库；CREATE DATABASE 不能在事务里，靠 autocommit
    with psycopg.connect(
        host=t.host,
        port=t.port,
        user=t.user,
        password=t.password,
        dbname="postgres",
        connect_timeout=5,
        autocommit=True,
        prepare_threshold=0,
    ) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (t.database,))
        if cur.fetchone() is not None:
            return f"PostgreSQL 数据库 {t.database} 已存在，无需创建"
        cur.execute(
            sql.SQL("CREATE DATABASE {} ENCODING 'UTF8'").format(
                sql.Identifier(t.database)
            )
        )
    return f"PostgreSQL 数据库 {t.database} 创建成功"


def _create_mariadb(dsn: str) -> str:
    t = parse_mariadb(dsn)
    # 不指定 database 连服务端：目标库尚不存在
    conn = pymysql.connect(
        host=t.host,
        port=t.port,
        user=t.user,
        password=t.password,
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=5,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA"
                " WHERE SCHEMA_NAME = %s",
                (t.database,),
            )
            if cur.fetchone() is not None:
                return f"MariaDB 数据库 {t.database} 已存在，无需创建"
            quoted = "`" + t.database.replace("`", "``") + "`"
            cur.execute(
                f"CREATE DATABASE {quoted}"
                " CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
    finally:
        conn.close()
    return f"MariaDB 数据库 {t.database} 创建成功"


def _run_one(dsn: str) -> str:
    scheme = dsn.split(":", 1)[0].lower()
    if scheme in ("postgresql", "postgres"):
        return _create_postgres(dsn)
    if scheme == "mariadb":
        return _create_mariadb(dsn)
    if scheme in ("sqlite", "json"):
        return f"{scheme} 为本地文件引擎，无需建库"
    raise ValueError(f"不支持的 DSN scheme：{scheme}（可用：postgresql、mariadb）")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="创建 STORAGE_DSN / CHECKPOINT_DSN 指向的数据库（表由应用自动创建）"
    )
    parser.add_argument(
        "dsn",
        nargs="?",
        help="数据库 DSN；省略时读取 .env 里的 STORAGE_DSN 与 CHECKPOINT_DSN",
    )
    args = parser.parse_args(argv)

    dsns = [args.dsn] if args.dsn else [
        s for s in (get_settings().storage_dsn, get_settings().checkpoint_dsn) if s
    ]
    if not dsns:
        print("未配置 STORAGE_DSN / CHECKPOINT_DSN：默认使用 SQLite，无需建库。")
        return 0

    failed = False
    for dsn in dict.fromkeys(dsns):          # 两条轴指向同一库时只建一次
        try:
            print(f"[完成] {_run_one(dsn)}")
        except Exception as exc:             # noqa: BLE001  逐条报告，继续处理下一条
            # 不打印 DSN：可能含密码。驱动异常信息不含密码本身
            print(f"[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())