"""MariaDB 连接与 DDL：DSN 解析、pymysql 连接、文档行建表。

单机单进程部署：单连接 + 锁串行化（与 SQLite 平台引擎同款策略），autocommit——
单行 upsert 天然原子，不需要显式事务。utf8mb4 保证中文与 emoji 无损。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

import pymysql

from aitester.storage.engines import StorageEngineError

SCHEMA_VERSION = 1

# 文档行设计：一张表承载全部 9 个配置/台账/记录槽位，一张表承载两组日志（分块行），
# 一张 store_meta 承载 schema 版本。InnoDB + utf8mb4；doc/content 用 LONGTEXT。
DDL = (
    (
        "CREATE TABLE IF NOT EXISTS app_config ("
        " namespace VARCHAR(64) NOT NULL,"
        " doc LONGTEXT NOT NULL,"
        " PRIMARY KEY (namespace)"
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
    ),
    (
        "CREATE TABLE IF NOT EXISTS logs ("
        " chunk_id BIGINT NOT NULL AUTO_INCREMENT,"
        " scope VARCHAR(32) NOT NULL,"
        " log_key VARCHAR(191) NOT NULL,"
        " content LONGTEXT NOT NULL,"
        " PRIMARY KEY (chunk_id),"
        " INDEX logs_key (scope, log_key)"
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
    ),
    (
        "CREATE TABLE IF NOT EXISTS store_meta ("
        " `key` VARCHAR(64) NOT NULL,"
        " `value` VARCHAR(255) NOT NULL,"
        " PRIMARY KEY (`key`)"
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
    ),
)


@dataclass(frozen=True)
class MariadbTarget:
    host: str
    port: int
    user: str
    password: str
    database: str


def parse_dsn(dsn: str) -> MariadbTarget:
    """解析 ``mariadb://user:password@host:port/database``。

    密码里的特殊字符必须 URL 编码（``@`` 写 ``%40``），这里统一 unquote 还原。
    """
    parsed = urlparse(dsn)
    database = parsed.path.lstrip("/")
    if not parsed.hostname or not database:
        raise ValueError("MariaDB DSN 缺 host 或 database")
    return MariadbTarget(
        host=parsed.hostname,
        port=parsed.port or 3306,
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        database=database,
    )


class MariadbConn:
    """单连接 + 锁：pymysql 连接非线程安全，与 SQLite ``_Conn`` 同款串行化。"""

    def __init__(self, target: MariadbTarget) -> None:
        self._conn = pymysql.connect(
            host=target.host,
            port=target.port,
            user=target.user,
            password=target.password,
            database=target.database,
            charset="utf8mb4",
            autocommit=True,          # 单行 upsert 自带原子性
            connect_timeout=5,
            read_timeout=10,          # 长驻进程：防止半开连接把请求挂死
            write_timeout=10,
        )
        self.lock = threading.Lock()
        with self.lock:
            for stmt in DDL:
                with self._conn.cursor() as cur:
                    cur.execute(stmt)
            self._ensure_schema_version()

    def _ensure_schema_version(self) -> None:
        """库比程序新则拒绝启动（与 SQLite 版同规则，绝不静默降级）。"""
        with self._conn.cursor() as cur:
            cur.execute("SELECT `value` FROM store_meta WHERE `key` = 'schema_version'")
            row = cur.fetchone()
            if row is None:
                cur.execute(
                    "INSERT INTO store_meta(`key`, `value`) VALUES('schema_version', %s)",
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

    def execute(self, sql: str, params: tuple):
        """锁内执行；pymysql 默认游标在 execute 时已全量缓冲结果，
        返回后锁外 fetch 也安全（不与后续 execute 争连接）。"""
        with self.lock:
            self._conn.ping(reconnect=True)   # 保活：服务端掐断连接时自动重连
            cur = self._conn.cursor()
            cur.execute(sql, params)
            return cur

    def close(self) -> None:
        self._conn.close()