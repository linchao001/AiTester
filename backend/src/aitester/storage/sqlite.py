"""项目级 SQLite 存储：连接管理 + 建表。

单机单进程、服务只绑 127.0.0.1，但仍按多用户可扩展的形态建表：
业务表一律带 `user_id`，本期恒为常量 `local`，将来接鉴权只填值不改结构。

`open_store` 每次返回新连接（sqlite3 连接不可跨线程共享），调用方负责关闭。
写并发靠 WAL + busy_timeout 兜，不引外部依赖。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

DEFAULT_USER_ID = "local"
BUSY_TIMEOUT_MS = 5000

SCHEMA = """
CREATE TABLE IF NOT EXISTS run (
    run_id     TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    agent_id   TEXT NOT NULL,
    project_id TEXT NOT NULL,
    stage      TEXT NOT NULL DEFAULT '',
    user_id    TEXT NOT NULL DEFAULT 'local',
    started_at INTEGER NOT NULL,
    ended_at   INTEGER,
    status     TEXT NOT NULL DEFAULT 'running',
    request    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_run_session ON run (user_id, session_id, started_at);

CREATE TABLE IF NOT EXISTS run_event (
    run_id  TEXT NOT NULL REFERENCES run (run_id) ON DELETE CASCADE,
    seq     INTEGER NOT NULL,
    stage   TEXT NOT NULL DEFAULT '',
    type    TEXT NOT NULL,
    payload TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT 'local',
    PRIMARY KEY (run_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_event_run ON run_event (run_id, seq);
"""


class StoreError(RuntimeError):
    """存储读写失败，detail 面向用户且可照做。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def open_store(db_path: Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=BUSY_TIMEOUT_MS / 1000)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    with conn:
        conn.executescript(SCHEMA)
