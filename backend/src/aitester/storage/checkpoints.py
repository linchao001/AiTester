"""智能体存储后端：LangGraph 检查点 + 业务任务表的项目级实现（SQLite / PostgreSQL）。

SQLite 版从 services/checkpoint_registry 搬家而来（实现原样，只挪位置）：
``open_saver`` / ``store_path_for`` / ``STORE_FILENAME`` 在原模块保留兼容 re-export。
方言细节（saver 构造、``checkpoints``/``checkpoint_writes`` 表名、隔离策略）收在
各自后端里——``ProjectCheckpoints`` 只依赖 ``ProjectStoreBackend`` 端口。
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path

import psycopg
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from psycopg import sql
from psycopg.rows import dict_row

from aitester.project_runtime import project_runtime_root
from aitester.storage.engines import StorageEngineError
from aitester.storage.ports import ProjectStoreBackend, TaskStoreProtocol
from aitester.storage.sqlite import open_store
from aitester.storage.task_store import TaskStore
from aitester.storage.task_store_pg import PostgresTaskStore

logger = logging.getLogger(__name__)

STORE_FILENAME = "store.db"


def store_path_for(project_dir: str | Path) -> Path:
    """`{project.dir}/.AiTester/store.db`：检查点与任务表同库，跟着项目目录走。"""
    return project_runtime_root(project_dir) / STORE_FILENAME


def open_saver(db_path: str | Path) -> SqliteSaver:
    """官方 SQLite saver + 跨线程连接。

    `SqliteSaver` 内部用一把锁串行化访问，`check_same_thread=False` 正是它文档
    推荐的「单连接多线程」用法；而一次 run 的图装配与执行发生在 SSE 泵线程，
    与 `prepare` 所在线程不同，所以不能退到默认的 `check_same_thread=True`。
    """
    return SqliteSaver(open_store(Path(db_path), check_same_thread=False))


class SqliteProjectBackend:
    """每项目一个 store.db：检查点与任务表同库，跟着项目目录走（现行为不变）。

    `project_id` 参数在本实现里用不上（路径由 `project_dir` 决定）；PG 后端会用
    它做 schema 隔离——端口同时收两个标识正是为此。
    """

    def open_saver(self, project_id: str, project_dir: str) -> BaseCheckpointSaver:
        return open_saver(store_path_for(project_dir))

    def open_tasks(self, project_id: str, project_dir: str) -> TaskStoreProtocol:
        return TaskStore(store_path_for(project_dir))

    def list_thread_ids(self, project_id: str, project_dir: str) -> list[str]:
        """LangGraph 没有「列出全部线程」的公共 API：方言 SQL 查库内表。

        自开一条连接（WAL 下与 saver 连接互不阻塞），查完即关——不窥探
        saver 的 ``conn`` / ``lock`` 私有结构（换引擎后那些属性不存在）。
        """
        conn = open_store(store_path_for(project_dir))
        try:
            rows = conn.execute(
                "SELECT DISTINCT thread_id FROM checkpoints"
                " UNION SELECT DISTINCT thread_id FROM writes").fetchall()
        finally:
            conn.close()
        return [str(row[0]) for row in rows]

    def close_saver(self, saver: BaseCheckpointSaver) -> None:
        conn = getattr(saver, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                logger.warning("关闭检查点连接失败", exc_info=True)

    def close(self) -> None:
        """无进程级共享资源（每项目自开连接），无需收尾。"""


def _project_schema(project_id: str) -> str:
    """项目 → PG schema 名：标识符安全、确定性、碰撞可控（40 + '_' + 10 位摘要）。"""
    raw = project_id or "default"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
    base = re.sub(r"[^0-9a-zA-Z_]", "_", raw)[:40]
    if not base or base[0].isdigit():
        base = f"p_{base}"
    return f"{base}_{digest}"


class PostgresProjectBackend:
    """每项目一个 PG schema：检查点与任务表同 schema，按 ``project_id`` 隔离。"""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self, project_id: str) -> psycopg.Connection:
        """开一条项目连接：建 schema（幂等）并把 search_path 定到该项目。"""
        schema = _project_schema(project_id)
        conn = psycopg.connect(
            self._dsn,
            autocommit=True,          # PostgresSaver.setup 需要 CONCURRENTLY
            prepare_threshold=0,
            row_factory=dict_row,
        )
        try:
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                        sql.Identifier(schema)
                    )
                )
                cur.execute(
                    sql.SQL("SET search_path TO {}").format(sql.Identifier(schema))
                )
        except Exception:
            conn.close()
            raise
        return conn

    def open_saver(self, project_id: str, project_dir: str) -> BaseCheckpointSaver:
        return PostgresSaver(self._connect(project_id))

    def open_tasks(self, project_id: str, project_dir: str) -> TaskStoreProtocol:
        return PostgresTaskStore(lambda: self._connect(project_id))

    def list_thread_ids(self, project_id: str, project_dir: str) -> list[str]:
        """PG 表名是 ``checkpoints`` / ``checkpoint_writes``；自开连接查完即关。"""
        conn = self._connect(project_id)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT DISTINCT thread_id FROM checkpoints"
                    " UNION SELECT DISTINCT thread_id FROM checkpoint_writes"
                )
                return [str(row["thread_id"]) for row in cur.fetchall()]
        finally:
            conn.close()

    def close_saver(self, saver: BaseCheckpointSaver) -> None:
        conn = getattr(saver, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                logger.warning("关闭检查点连接失败", exc_info=True)

    def close(self) -> None:
        """无进程级共享资源（每项目自开连接），无需收尾。"""


def build_checkpoint_backend(dsn: str) -> ProjectStoreBackend:
    """检查点轴装配点：空 DSN = 每项目 store.db（现行为）。"""
    dsn = (dsn or "").strip()
    scheme = dsn.split(":", 1)[0].lower() if dsn else "sqlite"
    if scheme in ("sqlite", ""):
        return SqliteProjectBackend()
    if scheme in ("postgresql", "postgres"):
        return PostgresProjectBackend(dsn)
    raise StorageEngineError(
        f"检查点存储引擎暂不支持：{scheme}（当前可用：sqlite、postgresql）"
    )