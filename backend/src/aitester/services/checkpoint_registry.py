"""按项目持有项目库：LangGraph 检查点 + 业务任务表，每项目一个 `store.db`。

检查点存图状态：一次回答进行到一半（等人批、等作答）时，图状态存在这里，
同进程内 pending→resume 与重启后的待批卡恢复都靠它。任务表存「这次 run 是谁、
什么状态、用户原话、待答队列」，是启动恢复的调度源。

项目库跟着项目目录走：拷走即搬家，删除即清空。
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from aitester.project_runtime import project_runtime_root
from aitester.services.project_config import ProjectService
from aitester.storage.sqlite import open_store
from aitester.storage.task_store import TaskStore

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


class ProjectCheckpoints:
    """按项目持有 saver 与任务表：同一项目内复用，跨项目各自一个库。"""

    def __init__(self, projects: ProjectService) -> None:
        self._projects = projects
        self._savers: dict[str, SqliteSaver] = {}
        self._tasks: dict[str, TaskStore] = {}
        self._lock = threading.Lock()

    def _path(self, project_id: str) -> Path:
        return store_path_for(self._projects.get(project_id)["dir"])

    def saver_for(self, project_id: str) -> SqliteSaver:
        """该项目的检查点 saver：同一项目内复用，跨项目各自一个库。

        saver 必须跨请求活着（pending→resume 是两个请求，重启恢复也要读同一个库），
        所以不能 per-build 新建；官方实现自带锁，多个 SSE 泵线程共用一个连接是它的支持用法。
        """
        with self._lock:
            saver = self._savers.get(project_id)
            if saver is not None:
                return saver
            saver = open_saver(self._path(project_id))
            self._savers[project_id] = saver
            return saver

    def tasks_for(self, project_id: str) -> TaskStore:
        """该项目的任务表：每次操作自开连接，实例只缓存路径。"""
        with self._lock:
            task = self._tasks.get(project_id)
            if task is not None:
                return task
            task = TaskStore(self._path(project_id))
            self._tasks[project_id] = task
            return task

    def pending_checkpoint(self, project_id: str, thread_id: str) -> tuple[bool, list[dict]]:
        """该线程是否还有中断载荷，以及那些载荷本身。

        启动恢复靠它区分两种 unfinished：真挂着等批（有中断）与跑到一半被杀（没有）——
        后者没法续，只能标 abandoned。载荷返回出去是为了把待批队列也恢复出来：
        没有队列，`resume_stream` 会判成「无决策可喂」而永远 400。
        """
        saver = self.saver_for(project_id)
        saver.setup()
        tuple_ = saver.get_tuple({"configurable": {"thread_id": thread_id}})
        if tuple_ is None:
            return False, []
        values: list[dict] = []
        for _, channel, value in (getattr(tuple_, "pending_writes", None) or []):
            if channel != "__interrupt__":
                continue
            for item in value if isinstance(value, list) else [value]:
                payload = getattr(item, "value", None)
                if isinstance(payload, dict):
                    values.append(payload)
        return bool(values), values

    def prune_orphan_threads(self, project_id: str, keep: set[str]) -> int:
        """删掉没有未完成任务认领的检查点线程。

        终态收尾会删线程，但进程在收尾前被杀、或旧版本留下的线程会残留；
        启动时以任务表的未完成任务为白名单，其余一律清掉。
        """
        saver = self.saver_for(project_id)
        saver.setup()
        with saver.lock:
            rows = saver.conn.execute(
                "SELECT DISTINCT thread_id FROM checkpoints"
                " UNION SELECT DISTINCT thread_id FROM writes").fetchall()
        stale = [str(row[0]) for row in rows if str(row[0]) not in keep]
        for thread_id in stale:
            saver.delete_thread(thread_id)
        return len(stale)

    def close_all(self) -> None:
        """进程退出前关连接。连接关闭失败只留日志：退出路径上已无补救手段。"""
        with self._lock:
            savers = list(self._savers.values())
            self._savers.clear()
            self._tasks.clear()
        for saver in savers:
            conn = getattr(saver, "conn", None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    logger.warning("关闭检查点连接失败", exc_info=True)
