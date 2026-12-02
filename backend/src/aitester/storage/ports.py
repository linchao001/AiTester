"""引擎中立端口：服务层只依赖这里，任何数据库引擎都作为端口实现插入。

三条端口对应三类数据形态：
- ``ConfigRepository``：整文档读写（load/save dict）。全部 9 个配置/台账/记录
  服务都是「内存持全量、变更即整存」，整文档协议对 JSON 文件零成本，对关系库
  是单行 upsert——平台数据量为个位到千行级，不需要更细粒度。
- ``LogStore``：按 key 追加/整读/删除一段日志文本（key = run_id / task_id）。
- ``ProjectStoreBackend``：智能体运行数据后端（LangGraph 检查点 + 任务表）。
  同时收 ``project_dir``（SQLite 靠目录隔离）与 ``project_id``（PG 靠 schema
  隔离），端口不预知引擎的隔离策略。

新引擎接入步骤见 docs/superpowers/plans/2026-12-01-storage-engine-abstraction.md
的「存储扩展指南」。
"""

from __future__ import annotations

from typing import Any, Protocol

from langgraph.checkpoint.base import BaseCheckpointSaver


class ConfigRepository(Protocol):
    """整文档配置仓库：load 返回 None 表示「从未写过」（文件不存在/行不存在）。"""

    def load(self) -> dict[str, Any] | None: ...

    def save(self, config: dict[str, Any]) -> None: ...


class LogStore(Protocol):
    """按 key 追加/整读/删除一段日志文本。read 对不存在的 key 返回空串。"""

    def append(self, key: str, text: str) -> None: ...

    def read(self, key: str) -> str: ...

    def delete(self, key: str) -> None: ...


class TaskStoreProtocol(Protocol):
    """业务任务表：重启后待批卡的调度源。方法面与 storage/task_store.TaskStore 一致。"""

    def start(
        self, task_id: str, session_id: str, agent_id: str,
        project_id: str, perm_mode: str, request: str,
    ) -> None: ...

    def mark_running(self, task_id: str) -> None: ...

    def mark_waiting(
        self, task_id: str, *, prefix_text: str,
        steps: list[dict[str, Any]], queue: list[dict[str, Any]],
    ) -> None: ...

    def finish(self, task_id: str, status: str, error: str = "") -> int: ...

    def abandon(self, task_id: str, error: str) -> int: ...

    def update_session(self, task_id: str, session_id: str) -> None: ...

    def get(self, task_id: str) -> Any: ...

    def unfinished(self, project_id: str) -> list[Any]: ...

    def list_by_session(self, session_id: str) -> list[Any]: ...

    def prune_finished(
        self, project_id: str, retention_days: int = 30,
        now_ms: int | None = None,
    ) -> int: ...


class ProjectStoreBackend(Protocol):
    """智能体存储后端：检查点 saver 与任务表的引擎工厂。

    ``list_thread_ids`` 单独成方法：LangGraph 没有「列出全部线程」的公共 API，
    孤儿线程清理必须查 saver 内部表——表名与连接方式是引擎方言（SQLite 查
    ``checkpoints``/``writes``，PG 查 ``checkpoints``/``checkpoint_writes``），
    必须由后端实现提供。
    """

    def open_saver(
        self, project_id: str, project_dir: str
    ) -> BaseCheckpointSaver: ...

    def open_tasks(
        self, project_id: str, project_dir: str
    ) -> TaskStoreProtocol: ...

    def list_thread_ids(self, project_id: str, project_dir: str) -> list[str]: ...

    def close_saver(self, saver: BaseCheckpointSaver) -> None: ...

    def close(self) -> None: ...