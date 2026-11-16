"""运行日志：一次 run 的工作过程，逐事件追加。

记录态与执行态刻意分开：这里存的东西**永远不参与 prompt 装配**，
只服务前端回放与人看账。子图上下文隔离靠「没进上下文」成立，不靠「磁盘上没有」。

`delta` 不入库：逐字刷屏没有语义价值，整轮正文由 `turn` 承担。
`seq` 是 run 内单调序号，也是前端排序键——`round` 由各子图独立计数，
跨子图会撞号，不能拿来排序。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from aitester.storage.sqlite import DEFAULT_USER_ID, StoreError, init_schema, open_store


class RunJournal:
    def __init__(self, db_path: Path, user_id: str = DEFAULT_USER_ID) -> None:
        self._db_path = Path(db_path)
        self._user_id = user_id
        conn = open_store(self._db_path)
        try:
            init_schema(conn)
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = open_store(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def open_run(self, run_id: str, session_id: str, agent_id: str,
                 project_id: str, stage: str, started_at: int,
                 request: str = "") -> None:
        """开卷。`request` 存本轮用户那句话：重启重建待批表要拿它重新装配图输入，
        而 `PreparedRun` 是活的、不进数据库。"""
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO run"
                    " (run_id, session_id, agent_id, project_id, stage, user_id,"
                    "  started_at, request) VALUES (?,?,?,?,?,?,?,?)",
                    (run_id, session_id, agent_id, project_id, stage, self._user_id,
                     started_at, request),
                )
        finally:
            conn.close()

    def append(self, run_id: str, stage: str, type: str, payload: dict[str, Any]) -> int:
        conn = self._connect()
        try:
            with conn:
                exists = conn.execute(
                    "SELECT 1 FROM run WHERE run_id = ? AND user_id = ?",
                    (run_id, self._user_id),
                ).fetchone()
                if exists is None:
                    raise StoreError(f"运行记录不存在：{run_id}")
                row = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_event WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
                seq = int(row[0])
                conn.execute(
                    "INSERT INTO run_event (run_id, seq, stage, type, payload, user_id)"
                    " VALUES (?,?,?,?,?,?)",
                    (run_id, seq, stage, type,
                     json.dumps(payload, ensure_ascii=False), self._user_id),
                )
            return seq
        finally:
            conn.close()

    def events(self, run_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT seq, stage, type, payload FROM run_event"
                " WHERE run_id = ? AND user_id = ? ORDER BY seq",
                (run_id, self._user_id),
            ).fetchall()
        finally:
            conn.close()
        return [
            {"seq": int(r["seq"]), "stage": r["stage"], "type": r["type"],
             "payload": json.loads(r["payload"])}
            for r in rows
        ]

    def close_run(self, run_id: str, status: str, ended_at: int) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "UPDATE run SET status = ?, ended_at = ? WHERE run_id = ? AND user_id = ?",
                    (status, ended_at, run_id, self._user_id),
                )
        finally:
            conn.close()

    def runs_for_session(self, session_id: str, limit: int = 50) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT run_id, agent_id, stage, started_at, ended_at, status FROM run"
                " WHERE session_id = ? AND user_id = ? ORDER BY started_at DESC LIMIT ?",
                (session_id, self._user_id, limit),
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def unfinished_runs(self) -> list[dict[str, Any]]:
        """还没走到终态的 run：`running`（进程被杀）与 `pending`（正等人批）。

        两者都要在启动时过一遍：前者要判 abandoned，后者要从检查点重建待批表——
        漏掉 pending 就等于「重启后那张卡凭空消失」，用户的问题永远答不上。
        """
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT run_id, session_id, agent_id, project_id, stage, started_at,"
                "       status, request"
                " FROM run WHERE status IN ('running', 'pending') AND user_id = ?"
                " ORDER BY started_at",
                (self._user_id,),
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT run_id, session_id, agent_id, project_id, stage, started_at,"
                "       ended_at, status, request"
                " FROM run WHERE run_id = ? AND user_id = ?",
                (run_id, self._user_id),
            ).fetchone()
        finally:
            conn.close()
        return dict(row) if row is not None else None

    def delete_session(self, session_id: str) -> int:
        conn = self._connect()
        try:
            with conn:
                rows = conn.execute(
                    "SELECT run_id FROM run WHERE session_id = ? AND user_id = ?",
                    (session_id, self._user_id),
                ).fetchall()
                for row in rows:
                    conn.execute(
                        "DELETE FROM run_event WHERE run_id = ? AND user_id = ?",
                        (row[0], self._user_id),
                    )
                conn.execute(
                    "DELETE FROM run WHERE session_id = ? AND user_id = ?",
                    (session_id, self._user_id),
                )
            return len(rows)
        finally:
            conn.close()
