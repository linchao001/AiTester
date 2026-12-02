"""检查点后端：Sqlite/Postgres 后端满足 ProjectStoreBackend 端口、
build_checkpoint_backend 的 DSN 分发、ProjectCheckpoints 注入后端后行为不变。"""
import re
from pathlib import Path

import pytest

from aitester.services.checkpoint_registry import ProjectCheckpoints
from aitester.services.project_config import ProjectService
from aitester.storage import (
    FileJsonConfigRepository,
    StorageEngineError,
    build_checkpoint_backend,
)
from aitester.storage.checkpoints import (
    PostgresProjectBackend,
    SqliteProjectBackend,
    _project_schema,
    store_path_for,
)
from aitester.storage.ports import ProjectStoreBackend, TaskStoreProtocol


def test_sqlite_backend_satisfies_port():
    backend = SqliteProjectBackend()
    _: ProjectStoreBackend = backend      # 结构化协议：赋值即静态检查


def test_build_checkpoint_backend_dispatch():
    assert isinstance(build_checkpoint_backend(""), SqliteProjectBackend)
    assert isinstance(build_checkpoint_backend("sqlite://"), SqliteProjectBackend)
    pg = build_checkpoint_backend("postgresql://u:p@h/db")
    assert isinstance(pg, PostgresProjectBackend)       # 构造不连库，纯分发
    assert isinstance(build_checkpoint_backend("postgres://u:p@h/db"),
                      PostgresProjectBackend)
    with pytest.raises(StorageEngineError, match="oracle"):
        build_checkpoint_backend("oracle://u:p@h/db")


def test_postgres_schema_name_is_identifier_safe():
    """项目标识符 → PG schema：只含 [A-Za-z0-9_]，长度 ≤ 63，确定性。"""
    raw = "proj-学习/测试 1" * 20
    schema = _project_schema(raw)
    assert len(schema) <= 63
    assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema)
    assert schema == _project_schema(raw)
    assert _project_schema("proj_a") != _project_schema("proj_b")


def test_open_saver_and_tasks_share_project_db(tmp_path: Path):
    """检查点与任务表同库（现行为）：{project_dir}/.AiTester/store.db。"""
    backend = SqliteProjectBackend()
    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    saver = backend.open_saver("p1", str(project_dir))
    saver.setup()
    _tasks: TaskStoreProtocol = backend.open_tasks("p1", str(project_dir))
    assert store_path_for(project_dir).exists()
    backend.close_saver(saver)


def test_list_thread_ids_returns_distinct_threads(tmp_path: Path):
    """方言 SQL 下沉：列出 saver 内部表的全部线程。"""
    from langchain_core.messages import HumanMessage
    from langgraph.graph import END, START, StateGraph
    from typing_extensions import TypedDict

    backend = SqliteProjectBackend()
    saver = backend.open_saver("p1", str(tmp_path))
    saver.setup()

    class _S(TypedDict, total=False):
        messages: list

    graph = StateGraph(_S)
    graph.add_node("n", lambda _: {"messages": []})
    graph.add_edge(START, "n")
    graph.add_edge("n", END)
    compiled = graph.compile(checkpointer=saver)
    for tid in ("t-a", "t-b"):
        compiled.invoke({"messages": [HumanMessage(content="x")]},
                        {"configurable": {"thread_id": tid}})

    assert sorted(backend.list_thread_ids("p1", str(tmp_path))) == ["t-a", "t-b"]
    backend.close_saver(saver)


def _make_project(tmp_path: Path) -> tuple[ProjectService, str]:
    (tmp_path / "reqs").mkdir()
    projects = ProjectService(FileJsonConfigRepository(tmp_path / "projects.json"))
    pid = projects.create(name="订单系统", desc="", dir_=str(tmp_path / "reqs"),
                          agents=["case_design"])["id"]
    return projects, pid


def test_project_checkpoints_accepts_injected_backend(tmp_path: Path):
    """注入端口实现后 ProjectCheckpoints 行为不变。"""
    projects, pid = _make_project(tmp_path)

    checkpoints = ProjectCheckpoints(projects, backend=SqliteProjectBackend())
    checkpoints.tasks_for(pid).start(
        task_id="t1", session_id="s1", agent_id="case_design",
        project_id=pid, perm_mode="default", request="跑一遍")
    assert [t.task_id
            for t in checkpoints.tasks_for(pid).unfinished(pid)] == ["t1"]
    checkpoints.saver_for(pid).setup()
    checkpoints.close_all()


def test_default_construction_keeps_current_behavior(tmp_path: Path):
    """默认构造（不传 backend）= 每项目 store.db：现有测试零改动的前提。"""
    projects, pid = _make_project(tmp_path)

    checkpoints = ProjectCheckpoints(projects)          # 不传 backend
    saver = checkpoints.saver_for(pid)
    assert saver.__class__.__name__ == "SqliteSaver"
    assert store_path_for(tmp_path / "reqs").exists()
    checkpoints.close_all()