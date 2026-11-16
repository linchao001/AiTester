"""按项目打开运行日志：每项目一个 `store.db`，跟着项目目录走。

项目自包含是硬约束（拷走即搬家、删除即清空），所以日志不做服务端集中存放。
同一项目内复用同一个 `RunJournal` 实例：建表是幂等的，但复用能省掉每次开库的
`PRAGMA` 往返——而一次回合里每写一条事件都要落库。
"""

from __future__ import annotations

import threading
from pathlib import Path

from aitester.kernel.sqlite_saver import SqliteSaver
from aitester.project_runtime import project_runtime_root
from aitester.services.project_config import ProjectService
from aitester.storage.run_journal import RunJournal

STORE_FILENAME = "store.db"


def store_path_for(project_dir: str | Path) -> Path:
    """`{project.dir}/.AiTester/store.db`：日志与检查点共用一个库。"""
    return project_runtime_root(project_dir) / STORE_FILENAME


class ProjectJournals:
    """按项目持有运行日志与检查点 saver：两者共用同一个 `store.db`。"""

    def __init__(self, projects: ProjectService) -> None:
        self._projects = projects
        self._cache: dict[str, RunJournal] = {}
        self._savers: dict[str, SqliteSaver] = {}
        self._lock = threading.Lock()

    def _path(self, project_id: str) -> Path:
        return store_path_for(self._projects.get(project_id)["dir"])

    def journal_for(self, project_id: str) -> RunJournal:
        with self._lock:
            journal = self._cache.get(project_id)
            if journal is not None:
                return journal
            journal = RunJournal(self._path(project_id))
            self._cache[project_id] = journal
            return journal

    def saver_for(self, project_id: str) -> SqliteSaver:
        """该项目的检查点 saver：同一项目内复用，跨项目各自一个库。"""
        with self._lock:
            saver = self._savers.get(project_id)
            if saver is not None:
                return saver
            saver = SqliteSaver(self._path(project_id))
            self._savers[project_id] = saver
            return saver

    def pending_checkpoint(self, project_id: str, run_id: str) -> tuple[bool, list[dict]]:
        """该 run 在检查点里是否还有中断载荷，以及那些载荷本身。

        启动重建靠它区分两种 unfinished：真挂着等批（有中断）与跑到一半被杀（没有）——
        后者没法续，只能标 abandoned。载荷返回出去是为了把待批队列也恢复出来：
        没有队列，`resume_stream` 会判成「无决策可喂」而永远 400。
        """
        tuple_ = self.saver_for(project_id).get_tuple(
            {"configurable": {"thread_id": run_id}})
        if tuple_ is None:
            return False, []
        values: list[dict] = []
        for _, channel, value in (tuple_.pending_writes or []):
            if channel != "__interrupt__":
                continue
            for item in value if isinstance(value, list) else [value]:
                payload = getattr(item, "value", None)
                if isinstance(payload, dict):
                    values.append(payload)
        return bool(values), values
