"""项目级 SQLite 连接：检查点 saver 与后续持久化共用的建库口。

单机单进程、服务只绑 127.0.0.1。`open_store` 每次返回新连接（sqlite3 连接不可跨线程共享），
调用方负责关闭；写并发靠 WAL + busy_timeout 兜，不引外部依赖。

表结构由使用方自带：检查点表由官方 `langgraph-checkpoint-sqlite` 建，任务表由 `task_store` 建。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

BUSY_TIMEOUT_MS = 5000


def open_store(db_path: Path, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """打开项目库。`check_same_thread=False` 只给 LangGraph 检查点 saver 用：
    它自带一把锁串行化访问，而一次 run 的装配与执行发生在 SSE 泵线程。"""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(db_path), timeout=BUSY_TIMEOUT_MS / 1000,
        check_same_thread=check_same_thread,
    )
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn
