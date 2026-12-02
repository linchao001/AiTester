"""按项目持有项目库：LangGraph 检查点 + 业务任务表，每项目一个 `store.db`。

检查点存图状态：一次回答进行到一半（等人批、等作答）时，图状态存在这里，
同进程内 pending→resume 与重启后的待批卡恢复都靠它。任务表存「这次 run 是谁、
什么状态、用户原话、待答队列」，是启动恢复的调度源。

引擎细节（saver 构造、方言 SQL、连接关闭）全部下沉到
`aitester.storage.checkpoints` 的 `ProjectStoreBackend` 实现；本模块只依赖端口，
`CHECKPOINT_DSN` 换后端（如未来 PG）时这里零改动。
"""

from __future__ import annotations

import logging
import threading

from langgraph.checkpoint.base import BaseCheckpointSaver

from aitester.services.project_config import ProjectService
from aitester.storage import (
    ProjectStoreBackend,
    TaskStoreProtocol,
    build_checkpoint_backend,
)
from aitester.storage.checkpoints import (  # noqa: F401  兼容 re-export
    STORE_FILENAME,
    open_saver,
    store_path_for,
)

logger = logging.getLogger(__name__)

__all__ = [
    "ProjectCheckpoints",
    "STORE_FILENAME",
    "open_saver",
    "store_path_for",
]


class ProjectCheckpoints:
    """按项目持有 saver 与任务表：同一项目内复用，跨项目各自一个库。"""

    def __init__(
        self, projects: ProjectService, backend: ProjectStoreBackend | None = None
    ) -> None:
        self._projects = projects
        # 默认后端 = 现行为（每项目 store.db）；生产装配由 main.py 注入
        # build_checkpoint_backend(s.checkpoint_dsn)，测试可不传零改动。
        self._backend = backend or build_checkpoint_backend("")
        self._savers: dict[str, BaseCheckpointSaver] = {}
        self._tasks: dict[str, TaskStoreProtocol] = {}
        self._lock = threading.Lock()

    def saver_for(self, project_id: str) -> BaseCheckpointSaver:
        """该项目的检查点 saver：同一项目内复用，跨项目各自一个库。

        saver 必须跨请求活着（pending→resume 是两个请求，重启恢复也要读同一个库），
        所以不能 per-build 新建；线程安全由后端实现负责（SQLite saver 自带锁）。
        """
        with self._lock:
            saver = self._savers.get(project_id)
            if saver is not None:
                return saver
            saver = self._backend.open_saver(
                project_id, self._projects.get(project_id)["dir"])
            self._savers[project_id] = saver
            return saver

    def tasks_for(self, project_id: str) -> TaskStoreProtocol:
        """该项目的任务表：连接策略由后端实现自管（SQLite 版每次操作自开连接）。"""
        with self._lock:
            task = self._tasks.get(project_id)
            if task is not None:
                return task
            task = self._backend.open_tasks(
                project_id, self._projects.get(project_id)["dir"])
            self._tasks[project_id] = task
            return task

    def pending_checkpoint(self, project_id: str, thread_id: str) -> tuple[bool, list[dict]]:
        """该线程是否还有中断载荷，以及那些载荷本身。

        启动恢复靠它区分两种 unfinished：真挂着等批（有中断）与跑到一半被杀（没有）——
        后者没法续，只能标 abandoned。载荷返回出去是为了把待批队列也恢复出来：
        没有队列，`resume_stream` 会判成「无决策可喂」而永远 400。
        只用 LangGraph 公共 API（setup/get_tuple），留在服务层。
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
        「列出全部线程」是引擎方言（表名/连接方式），走后端端口。
        """
        saver = self.saver_for(project_id)
        saver.setup()
        project_dir = self._projects.get(project_id)["dir"]
        stale = [
            t for t in self._backend.list_thread_ids(project_id, project_dir)
            if t not in keep
        ]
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
            self._backend.close_saver(saver)
        self._backend.close()