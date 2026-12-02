"""SQLite 平台引擎（一期默认）：文档行 + WAL。

一张 ``app_config`` 承载 9 个槽位（每槽位一行整文档 JSON），一张 ``logs``
承载两组日志（scope 隔离）。单连接 + 一把锁串行化（``check_same_thread=False``
是 sqlite3 的支持用法，与项目库 ``open_store`` 同款策略）；``isolation_level=None``
（autocommit）下单行 upsert 天然原子。字段演进零 ALTER：doc 就是整文档。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from aitester.storage.engines import (
    PlatformStorage,
    StorageEngineError,
    StoragePaths,
    register_engine,
)
from aitester.storage.engines.migrate_json import migrate_json_store
from aitester.storage.json_config_repo import ConfigStorageError

BUSY_TIMEOUT_MS = 5000
SCHEMA_VERSION = 1                     # 只保护表结构本身；字段演进靠整文档天然兼容

DDL = """
CREATE TABLE IF NOT EXISTS app_config (
    namespace  TEXT PRIMARY KEY,
    doc        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS logs (
    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,   -- 单调递增 = 全局追加序
    scope    TEXT NOT NULL,                        -- 'deploy' / 'test_run'
    log_key  TEXT NOT NULL,                        -- task_id / run_id
    content  TEXT NOT NULL                         -- 一次 append 的文本块
);
CREATE INDEX IF NOT EXISTS logs_key ON logs(scope, log_key);
CREATE TABLE IF NOT EXISTS store_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class _Conn:
    """单连接 + 锁：跨线程共享由锁串行化。autocommit，免手工事务管理。"""

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(db_path),
            timeout=BUSY_TIMEOUT_MS / 1000,
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        self.lock = threading.Lock()
        with self.lock:
            self._conn.executescript(DDL)
            self._ensure_schema_version()

    def _ensure_schema_version(self) -> None:
        """库比程序新则拒绝启动（绝不按旧结构静默读写）。"""
        row = self._conn.execute(
            "SELECT value FROM store_meta WHERE key = 'schema_version'"
        ).fetchone()
        if row is None:
            self._conn.execute(
                "INSERT INTO store_meta(key, value) VALUES('schema_version', ?)",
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

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self.lock:
            return self._conn.execute(sql, params)

    def close(self) -> None:
        with self.lock:
            self._conn.close()


class SqliteConfigRepository:
    """文档行仓库：save = 单行 upsert；load 缺失 → None，损坏 → ConfigStorageError。"""

    def __init__(self, conn: _Conn, namespace: str) -> None:
        self._conn = conn
        self._ns = namespace

    def load(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT doc FROM app_config WHERE namespace = ?", (self._ns,)
        ).fetchone()
        if row is None:
            return None
        try:
            doc = json.loads(row[0])
        except ValueError as exc:
            # 绝不静默当未写过：否则服务层落回默认值后整存会覆盖掉坏掉的原始数据
            raise ConfigStorageError(
                f"配置行已损坏：namespace={self._ns}（{exc}）"
            ) from exc
        if not isinstance(doc, dict):
            raise ConfigStorageError(
                f"配置行不是 JSON 对象：namespace={self._ns}"
            )
        return doc

    def save(self, config: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT INTO app_config(namespace, doc) VALUES(?, ?)"
            " ON CONFLICT(namespace) DO UPDATE SET doc = excluded.doc",
            (self._ns, json.dumps(config, ensure_ascii=False)),
        )


class SqliteLogStore:
    """日志行仓库：分块行——append = 纯 INSERT，read 按 chunk_id 拼接，delete 整组删。"""

    def __init__(self, conn: _Conn, scope: str) -> None:
        self._conn = conn
        self._scope = scope

    def append(self, key: str, text: str) -> None:
        self._conn.execute(
            "INSERT INTO logs(scope, log_key, content) VALUES(?, ?, ?)",
            (self._scope, key, text),
        )

    def read(self, key: str) -> str:
        rows = self._conn.execute(
            "SELECT content FROM logs WHERE scope = ? AND log_key = ?"
            " ORDER BY chunk_id",
            (self._scope, key),
        ).fetchall()
        return "".join(row[0] for row in rows)

    def delete(self, key: str) -> None:
        self._conn.execute(
            "DELETE FROM logs WHERE scope = ? AND log_key = ?", (self._scope, key)
        )


def _db_path(dsn: str, root: Path) -> Path:
    raw = dsn[len("sqlite://"):].strip() if dsn else ""
    if not raw:
        return root / "platform.db"
    # sqlite:///D:/data.db → strip 三斜杠后多出的前导 /（Windows 盘符）
    if raw.startswith("/") and len(raw) > 2 and raw[1].isalpha() and raw[2] == ":":
        raw = raw[1:]
    return Path(raw)


def sqlite_engine(dsn: str, root: Path, paths: StoragePaths) -> PlatformStorage:
    conn = _Conn(_db_path(dsn, root))
    storage = PlatformStorage(
        engine="sqlite",
        model_config=SqliteConfigRepository(conn, "model_config"),
        capability_config=SqliteConfigRepository(conn, "capability_config"),
        projects=SqliteConfigRepository(conn, "projects"),
        devices=SqliteConfigRepository(conn, "devices"),
        test_projects=SqliteConfigRepository(conn, "test_projects"),
        memory_config=SqliteConfigRepository(conn, "memory_config"),
        knowledge_config=SqliteConfigRepository(conn, "knowledge_config"),
        deploy_records=SqliteConfigRepository(conn, "deploy_records"),
        deploy_logs=SqliteLogStore(conn, "deploy"),
        test_run_records=SqliteConfigRepository(conn, "test_run_records"),
        test_run_logs=SqliteLogStore(conn, "test_run"),
        close=conn.close,
    )
    migrate_json_store(root, paths, storage)   # 幂等：只填空行/空 key
    return storage


register_engine("sqlite", sqlite_engine)