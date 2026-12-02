"""业务任务表的 PostgreSQL 实现：与 SQLite ``TaskStore`` 方法面、语义逐条一致。

隔离策略：由后端在连接上 ``SET search_path`` 到项目 schema，所以这里的表名
不加 schema 前缀（与 SQLite 单库同构）。每次操作开新连接：调用方可能是 SSE 泵
线程或启动线程，短连接最省心（与 SQLite 版同款策略）。
"""

from __future__ import annotations

import json
import time
from typing import Any, Protocol

import psycopg

from aitester.storage.task_store import (
    RETENTION_DAYS,
    TERMINAL,
    AgentTask,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_task (
    task_id      TEXT PRIMARY KEY,
    session_id   TEXT NOT NULL,
    agent_id     TEXT NOT NULL,
    project_id   TEXT NOT NULL,
    perm_mode    TEXT NOT NULL,
    status       TEXT NOT NULL,
    request      TEXT NOT NULL,
    prefix_text  TEXT NOT NULL DEFAULT '',
    steps        TEXT NOT NULL DEFAULT '[]',
    queue        TEXT NOT NULL DEFAULT '[]',
    error        TEXT NOT NULL DEFAULT '',
    created_at   BIGINT NOT NULL,
    updated_at   BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_task_status  ON agent_task(status, updated_at);
CREATE INDEX IF NOT EXISTS idx_agent_task_session ON agent_task(session_id);
"""


class ConnectFactory(Protocol):
    def __call__(self) -> psycopg.Connection: ...


def _now_ms() -> int:
    return int(time.time() * 1000)


def _loads(raw: Any) -> list[dict[str, Any]]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


class PostgresTaskStore:
    """项目级任务表（PG 方言）：占位符 ``%s``、``ON CONFLICT DO NOTHING`` 替代 IGNORE。"""

    def __init__(self, connect: ConnectFactory) -> None:
        self._connect = connect
        conn = connect()
        try:
            with conn.cursor() as cur:
                cur.execute(SCHEMA)
        finally:
            conn.close()

    def _write(self, sql: str, params: tuple[Any, ...]) -> int:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return int(cur.rowcount)
        finally:
            conn.close()

    def _query(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return list(cur.fetchall())
        finally:
            conn.close()

    def start(
        self, task_id: str, session_id: str, agent_id: str,
        project_id: str, perm_mode: str, request: str,
    ) -> None:
        """首回合开跑前落一行；同一 run 重入不覆盖已有行。"""
        now = _now_ms()
        self._write(
            "INSERT INTO agent_task"
            " (task_id, session_id, agent_id, project_id, perm_mode, status,"
            "  request, created_at, updated_at)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)"
            " ON CONFLICT (task_id) DO NOTHING",
            (task_id, session_id, agent_id, project_id, perm_mode, "running",
             request, now, now),
        )

    def mark_running(self, task_id: str) -> None:
        """续跑开始：等待态回到 running；终态行不再被唤醒。"""
        self._write(
            "UPDATE agent_task SET status = 'running', error = '', updated_at = %s"
            " WHERE task_id = %s AND status IN ('running','waiting')",
            (_now_ms(), task_id),
        )

    def mark_waiting(
        self, task_id: str, *, prefix_text: str,
        steps: list[dict[str, Any]], queue: list[dict[str, Any]],
    ) -> None:
        """挂起入表：前缀、过程行、待答队列一次性覆盖成当前完整快照。"""
        self._write(
            "UPDATE agent_task SET status = 'waiting', prefix_text = %s,"
            " steps = %s, queue = %s, updated_at = %s"
            " WHERE task_id = %s AND status IN ('running','waiting')",
            (prefix_text, json.dumps(steps, ensure_ascii=False),
             json.dumps(queue, ensure_ascii=False), _now_ms(), task_id),
        )

    def finish(self, task_id: str, status: str, error: str = "") -> int:
        """终态收尾：只允许未终态行转换，重复收尾不覆盖历史。"""
        if status not in TERMINAL:
            raise ValueError(f"非法终态：{status}")
        return self._write(
            "UPDATE agent_task SET status = %s, error = %s, updated_at = %s"
            " WHERE task_id = %s AND status IN ('running','waiting')",
            (status, error, _now_ms(), task_id),
        )

    def abandon(self, task_id: str, error: str) -> int:
        return self.finish(task_id, "abandoned", error)

    def update_session(self, task_id: str, session_id: str) -> None:
        """恢复时原会话未落盘、重新生成了 sess_*：把任务行同步到新会话。"""
        self._write(
            "UPDATE agent_task SET session_id = %s, updated_at = %s WHERE task_id = %s",
            (session_id, _now_ms(), task_id),
        )

    def get(self, task_id: str) -> AgentTask | None:
        rows = self._query(
            "SELECT * FROM agent_task WHERE task_id = %s", (task_id,)
        )
        return _to_task(rows[0]) if rows else None

    def unfinished(self, project_id: str) -> list[AgentTask]:
        rows = self._query(
            "SELECT * FROM agent_task WHERE project_id = %s"
            " AND status IN ('running','waiting') ORDER BY created_at",
            (project_id,),
        )
        return [t for t in (_to_task(row) for row in rows) if t is not None]

    def list_by_session(self, session_id: str) -> list[AgentTask]:
        rows = self._query(
            "SELECT * FROM agent_task WHERE session_id = %s ORDER BY created_at",
            (session_id,),
        )
        return [t for t in (_to_task(row) for row in rows) if t is not None]

    def prune_finished(
        self, project_id: str, retention_days: int = RETENTION_DAYS,
        now_ms: int | None = None,
    ) -> int:
        """清理过期终态行；未完成任务永远不碰。"""
        cutoff = (now_ms if now_ms is not None else _now_ms()) - retention_days * 86_400_000
        return self._write(
            "DELETE FROM agent_task WHERE project_id = %s"
            " AND status IN ('success','stopped','failed','abandoned')"
            " AND updated_at < %s",
            (project_id, cutoff),
        )


def _to_task(row: dict[str, Any]) -> AgentTask | None:
    if row is None:
        return None
    return AgentTask(
        task_id=str(row["task_id"]),
        session_id=str(row["session_id"]),
        agent_id=str(row["agent_id"]),
        project_id=str(row["project_id"]),
        perm_mode=str(row["perm_mode"]),
        status=str(row["status"]),
        request=str(row["request"]),
        prefix_text=str(row["prefix_text"]),
        steps=_loads(row["steps"]),
        queue=_loads(row["queue"]),
        error=str(row["error"]),
        created_at=int(row["created_at"]),
        updated_at=int(row["updated_at"]),
    )