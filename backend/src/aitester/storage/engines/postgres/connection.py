"""PostgreSQL 连接与 DDL：DSN 解析、psycopg 连接、文档行建表。

单机单进程部署：单连接 + 锁串行化（与 SQLite/MariaDB 平台引擎同款策略），
autocommit——单行 upsert 天然原子，不需要显式事务。UTF-8 原生保证中文与 emoji 无损。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

import psycopg

from aitester.storage.engines import StorageEngineError

SCHEMA_VERSION = 1

# 文档行设计：一张表承载全部 9 个配置/台账/记录槽位，一张表承载两组日志（分块行），
# 一张 store_meta 承载 schema 版本。TEXT 无长度上限；BIGSERIAL 提供全局追加序。
DDL = (
    (
        "CREATE TABLE IF NOT EXISTS app_config ("
        " namespace TEXT NOT NULL,"
        " doc TEXT NOT NULL,"
        " PRIMARY KEY (namespace)"
        ")"
    ),
    (
        "CREATE TABLE IF NOT EXISTS logs ("
        " chunk_id BIGSERIAL NOT NULL,"
        " scope TEXT NOT NULL,"
        " log_key TEXT NOT NULL,"
        " content TEXT NOT NULL,"
        " PRIMARY KEY (chunk_id)"
        ")"
    ),
    "CREATE INDEX IF NOT EXISTS logs_key ON logs(scope, log_key)",
    (
        "CREATE TABLE IF NOT EXISTS store_meta ("
        " \"key\" TEXT NOT NULL,"
        " \"value\" TEXT NOT NULL,"
        " PRIMARY KEY (\"key\")"
        ")"
    ),
)


@dataclass(frozen=True)
class PostgresTarget:
    host: str
    port: int
    user: str
    password: str
    database: str


def parse_dsn(dsn: str) -> PostgresTarget:
    """解析 ``postgresql://user:password@host:port/database``。

    密码里的特殊字符必须 URL 编码（``@`` 写 ``%40``），这里统一 unquote 还原。
    """
    parsed = urlparse(dsn)
    database = parsed.path.lstrip("/")
    if not parsed.hostname or not database:
        raise ValueError("PostgreSQL DSN 缺 host 或 database")
    return PostgresTarget(
        host=parsed.hostname,
        port=parsed.port or 5432,
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        database=database,
    )


class PostgresConn:
    """单连接 + 锁：psycopg 连接不跨线程并发使用，串行化策略与 SQLite 版一致。"""

    def __init__(self, target: PostgresTarget) -> None:
        self._target = target
        self._conn = self._connect()
        self.lock = threading.Lock()
        with self.lock:
            with self._conn.cursor() as cur:
                for stmt in DDL:
                    cur.execute(stmt)
            self._ensure_schema_version()

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(
            host=self._target.host,
            port=self._target.port,
            user=self._target.user,
            password=self._target.password,
            dbname=self._target.database,
            connect_timeout=5,
            autocommit=True,          # 单行 upsert 自带原子性
            prepare_threshold=0,
        )

    def _ensure_schema_version(self) -> None:
        """库比程序新则拒绝启动（与 SQLite 版同规则，绝不静默降级）。"""
        with self._conn.cursor() as cur:
            cur.execute("SELECT \"value\" FROM store_meta WHERE \"key\" = 'schema_version'")
            row = cur.fetchone()
            if row is None:
                cur.execute(
                    "INSERT INTO store_meta(\"key\", \"value\")"
                    " VALUES('schema_version', %s)",
                    (str(SCHEMA_VERSION),),
                )
                return
        try:
            found = int(row[0])
        except (TypeError, ValueError):
            raise StorageEngineError(f"store_meta.schema_version 非法：{row[0]!r}") from None
        if found > SCHEMA_VERSION:
            raise StorageEngineError(
                f"数据库 schema 版本 {found} 高于程序支持的 {SCHEMA_VERSION}，"
                "请升级程序后再启动"
            )

    def execute(self, sql: str, params: tuple = ()):
        """锁内执行；psycopg 默认游标在 execute 时已取回结果，锁外 fetch 也安全。"""
        with self.lock:
            if self._conn.closed:
                self._conn = self._connect()   # 服务端掐断连接时重连
            cur = self._conn.cursor()
            cur.execute(sql, params)
            return cur

    def close(self) -> None:
        with self.lock:
            self._conn.close()