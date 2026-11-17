# SQLite 运行日志与持久化检查点 实施计划

> **修订记录（后续）**：本计划原定的「自实现检查点 saver、不引 `langgraph-checkpoint-sqlite`」
> 已按项目原则「优先用 LangChain 官方能力搭架构」推翻。现依赖 `langgraph-checkpoint-sqlite>=3.1.3`
> （实测解析为 `langgraph-checkpoint` 4.3.2 + `aiosqlite` 0.22.1 + `sqlite-vec` 0.1.9，均有 wheel），
> `kernel/sqlite_saver.py` 已删除，统一使用官方 `langgraph.checkpoint.sqlite.SqliteSaver`
> （经 `services/journal_registry.open_saver` 注入跨线程连接）。下文 Task 5 与相关约束保留为
> 历史记录，不再代表当前实现；升级前留下的旧表 `checkpoint` / `checkpoint_write` 不再读取，
> 因此升级时仍在等人批的 run 会被启动恢复标为 `abandoned`。

> **修订记录（二）**：记录态（`run` / `run_event` 两张表、`RunJournal`、run 回放端点、
> 前端 `applyJournal`、启动时从日志重建待批表）已整体删除——只保留检查点能力。
> `services/journal_registry.py` 改为 `services/checkpoint_registry.py`，启动时清理残留检查点线程；
> 进程重启后待批卡不再恢复。下文涉及日志与重启重建的段落均为历史记录。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让子图的工作过程落进 SQLite 运行日志，并把 LangGraph 检查点从进程内存换到项目级 SQLite，从而支持前端回放与进程重启后续跑，同时保持子图上下文隔离不变。

**Architecture:** 执行态与记录态拆成两个载体。执行态仍是 LangGraph checkpoint（子图私有 channel，跨边界由宿主裁剪），记录态是追加式 `run_event` 表（每行一个事件，带 `stage` 与单调 `seq`）。前端实时 SSE 与历史回放喂同一个 reducer，因为它们读的是同一套六词事件表。隔离的判据从"磁盘上没有"改为"没进任何人的上下文"——日志永远不会被装进 prompt。

**Tech Stack:** Python 3.11、FastAPI、LangGraph 1.2.12（`langgraph-checkpoint` 4.2.0）、标准库 `sqlite3`、React + TypeScript。

**Spec:** 本计划对应上一轮对话中的架构结论，要点逐条落在 Global Constraints 里；仓库内暂无独立 spec 文件。

## Global Constraints

- ~~`langgraph-checkpoint` 版本锁在 **4.2.0**。不得引入 `langgraph-checkpoint-sqlite`——实测它会强升到 4.3.2 并带入原生包 `sqlite-vec`（需编译）。检查点 saver 自实现，仅依赖标准库 `sqlite3`。~~
  **已修订（见文首）**：改用官方 `langgraph-checkpoint-sqlite`，接受 `langgraph-checkpoint` 4.3.2 与 `sqlite-vec`（有 wheel，无需本地编译）。
- SQLite 文件位置：`{project.dir}/.AiTester/store.db`。项目目录必须保持自包含（拷走即搬家，删除即清空）。
- 所有业务表必须带 `user_id TEXT NOT NULL DEFAULT 'local'` 列，且**每次查询都带它做过滤**。本期不做鉴权、不建用户表；将来接 SSO 时只填值，不改表结构。`user_id` 由 `ProjectService` 侧的一个常量入口提供，不允许散落字面量。
- 事件词表沿用 `kernel/events.py` 的六个词（`delta`/`call`/`wait`/`step`/`draft`/`finish`）。**不新增第七个词**，只给已有事件补 `stage` 字段。`delta` 不入库（逐字刷屏，无语义价值）。
- 子图上下文隔离不得回退：父图仍只收到 `reply`。日志表的内容永远不参与任何 prompt 装配。
- 写序纪律：checkpoint 先落，日志后记。中断留下的不一致必须是可恢复的那一侧。
- 中文注释保底：本仓库注释、`detail` 文案一律中文，且 `detail` 面向用户、可照做。
- 测试基座：`pytest`，测试文件放 `backend/tests/`，命名 `test_<模块>.py`。shell 一律用 `uv run pytest`。

---

## File Structure

**新建**

| 文件 | 职责 |
|---|---|
| `backend/src/aitester/storage/sqlite.py` | 连接管理与建表（唯一 `sqlite3` 连接口，WAL + busy_timeout + `user_id` 默认值） |
| `backend/src/aitester/storage/run_journal.py` | 运行日志读写：追加事件、按 run 读回、按会话列出 run |
| `backend/src/aitester/kernel/sqlite_saver.py` | 自实现 `BaseCheckpointSaver`，同步 + 异步方法，跨进程可续 |
| `backend/tests/test_storage_sqlite.py` | 连接、建表、并发写 |
| `backend/tests/test_run_journal.py` | 追加/读回/`seq` 单调/`stage` 过滤/级联删 |
| `backend/tests/test_sqlite_saver.py` | 写入/读回/跨实例续跑/`delete_thread` |

**修改**

| 文件 | 改动 |
|---|---|
| `backend/src/aitester/kernel/events.py` | 六词事件补 `stage` 字段，新增 `JOURNAL_KEYS` |
| `backend/src/aitester/kernel/orchestration.py` | 不再丢弃 namespace，解析出 `stage` 带进信号 |
| `backend/src/aitester/kernel/fold.py` | `FoldState` 逐事件写日志（`delta` 除外） |
| `backend/src/aitester/kernel/runtime.py` | `get_checkpointer`/`drop_thread` 改为按项目作用域的 saver 池 |
| `backend/src/aitester/kernel/subgraph.py` | `StageSpec` 声明边界，宿主统一裁剪 |
| `backend/src/aitester/services/session_store.py` | assistant 行加 `run_id`；`message_count` 改增量 |
| `backend/src/aitester/services/chat.py` | 建 run 时开日志、终态收卷、把 `run_id` 交给日志 |
| `backend/src/aitester/services/pending.py` | 文档改为"可从 checkpoint + 日志重建的缓存"，加 `rebuild` 入口 |
| `backend/src/aitester/interaction/sessions.py` | 新增 run 详情端点 |
| `backend/src/aitester/main.py` | 组装 journal/saver 池 |
| `frontend/src/api/client.ts` | `StreamEvent` 加 `stage`；新增 `getRunJournal` |
| `frontend/src/pages/chat/streamState.ts` | reducer 按 `stage` 归组 |

---

## 已实证的前提（开工前请读）

这些是我实际跑过的结论，不是推断：

1. **namespace 形状**：`subgraphs=True` 时子层分片形如 `('stage_a:83fb5c77-76d9-a968-90de-12fc0c361a10',)` —— `节点名:checkpoint_id`。剥掉第一个冒号及之后即子图名。
2. **自实现 saver 可跨进程续跑**：用标准库 `sqlite3` + `JsonPlusSerializer` 实现 `BenchmarkSaver` 的同步四件套后，进程 A 中断、进程 B 新实例 `Command(resume=...)` 正确取回 `decision='APPROVE'`。
3. **`pending_writes` 必须存 channel 名**：我第一版用序号顶替 channel，续跑时报 `Task work with path ('__pregel_pull', 'work') wrote to unknown channel 0`。三元组是 `(task_id, channel, value)`。
4. **子图正文会被覆盖**：两个子图各发 `turn` 时，`FoldState.reply` 只留最后一条（`fold.py` 的"后写覆盖"语义）。`finish.reply` 里 `stage_a` 的正文丢失。**这正是需要日志的理由**，Task 4 要为此写回归用例。
5. **现有 `stage_output` 通道是死的**：`fold.py` 有 `kind == "stage"` 分支，但没有任何 translator 发它。Task 3 顺手删除。
6. **config 覆盖 checkpointer 无效**：把 saver 放进 `config.configurable["__checkpointer"]` 能被接受（不报错），但实际仍写进编译期绑定的那个——`A has t1: True / B has t1: False`。所以"图编译一次、按 run 换 saver"这条路走不通。
7. **线程局部方案有效**：`build()` 与 `stream_events` 在同一线程调用，装配期读 `threading.local()` 可正确隔离两个项目的 saver（实测两个线程各写各的，互不可见）。Task 6 采用这个方案。

---

## Task 1: SQLite 连接与建表

**Files:**
- Create: `backend/src/aitester/storage/sqlite.py`
- Test: `backend/tests/test_storage_sqlite.py`

**Interfaces:**
- Consumes: 无（本计划第一个任务）
- Produces:
  - `DEFAULT_USER_ID: str = "local"`
  - `class StoreError(RuntimeError)`，带 `.detail: str`
  - `def open_store(db_path: Path) -> sqlite3.Connection` — 每次调用返回新连接，已设 WAL、`busy_timeout`、`foreign_keys`
  - `def init_schema(conn: sqlite3.Connection) -> None` — 幂等建表

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_storage_sqlite.py
from pathlib import Path

from aitester.storage.sqlite import DEFAULT_USER_ID, init_schema, open_store


def test_open_store_creates_parent_and_enables_wal(tmp_path: Path) -> None:
    db = tmp_path / "nested" / "store.db"
    conn = open_store(db)
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode.lower() == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        conn.close()


def test_init_schema_is_idempotent_and_business_tables_carry_user_id(tmp_path: Path) -> None:
    conn = open_store(tmp_path / "store.db")
    try:
        init_schema(conn)
        init_schema(conn)          # 第二次不得抛
        cols = {row[1] for row in conn.execute("PRAGMA table_info(run_event)")}
        assert "user_id" in cols
        default = conn.execute(
            "SELECT dflt_value FROM pragma_table_info('run_event') WHERE name='user_id'"
        ).fetchone()[0]
        assert DEFAULT_USER_ID in default
    finally:
        conn.close()


def test_run_event_seq_is_unique_per_run(tmp_path: Path) -> None:
    import sqlite3

    import pytest

    conn = open_store(tmp_path / "store.db")
    try:
        init_schema(conn)
        conn.execute(
            "INSERT INTO run (run_id, session_id, agent_id, project_id, stage, started_at)"
            " VALUES ('r1','sess_00000001','case_design','proj_1','converse',1)"
        )
        conn.execute(
            "INSERT INTO run_event (run_id, seq, stage, type, payload)"
            " VALUES ('r1', 1, 'converse', 'step', '{}')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO run_event (run_id, seq, stage, type, payload)"
                " VALUES ('r1', 1, 'converse', 'step', '{}')"
            )
    finally:
        conn.close()
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_storage_sqlite.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'aitester.storage.sqlite'`

- [ ] **Step 3: 实现**

```python
# backend/src/aitester/storage/sqlite.py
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
    status     TEXT NOT NULL DEFAULT 'running'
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
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_storage_sqlite.py -v`
Expected: 3 passed

- [ ] **Step 5: 提交**

```bash
git add backend/src/aitester/storage/sqlite.py backend/tests/test_storage_sqlite.py
git commit -F - <<'EOF'
feat(storage): 项目级 SQLite 连接与建表，业务表预留 user_id 维度

Co-authored-by: CommandCodeBot <noreply@commandcode.ai>
EOF
```

---

## Task 2: 运行日志读写

**Files:**
- Create: `backend/src/aitester/storage/run_journal.py`
- Modify: `backend/src/aitester/storage/__init__.py`
- Test: `backend/tests/test_run_journal.py`

**Interfaces:**
- Consumes: `open_store`, `init_schema`, `DEFAULT_USER_ID`, `StoreError`（Task 1）
- Produces:
  - `class RunJournal`：`__init__(self, db_path: Path, user_id: str = DEFAULT_USER_ID)`
  - `RunJournal.open_run(run_id: str, session_id: str, agent_id: str, project_id: str, stage: str, started_at: int) -> None`
  - `RunJournal.append(run_id: str, stage: str, type: str, payload: dict) -> int` — 返回写入的 `seq`
  - `RunJournal.events(run_id: str) -> list[dict]` — 每项 `{"seq", "stage", "type", "payload"}`
  - `RunJournal.close_run(run_id: str, status: str, ended_at: int) -> None`
  - `RunJournal.runs_for_session(session_id: str, limit: int = 50) -> list[dict]`
  - `RunJournal.unfinished_runs() -> list[dict]` — 供启动时重建待批表
  - `RunJournal.delete_session(session_id: str) -> int`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_run_journal.py
from pathlib import Path

from aitester.storage.run_journal import RunJournal


def _journal(tmp_path: Path) -> RunJournal:
    return RunJournal(tmp_path / "store.db")


def test_open_and_append_keeps_seq_monotonic(tmp_path: Path) -> None:
    j = _journal(tmp_path)
    j.open_run("r1", "sess_00000001", "case_design", "proj_1", "converse", 1000)
    assert j.append("r1", "converse", "step", {"tool": "read", "ok": True}) == 1
    assert j.append("r1", "converse", "turn", {"text": "好的"}) == 2
    rows = j.events("r1")
    assert [r["seq"] for r in rows] == [1, 2]
    assert rows[1]["payload"] == {"text": "好的"}


def test_stage_is_recorded_per_event(tmp_path: Path) -> None:
    j = _journal(tmp_path)
    j.open_run("r1", "sess_00000001", "case_design", "proj_1", "converse", 1000)
    j.append("r1", "converse", "step", {"tool": "read"})
    j.append("r1", "clarify", "step", {"tool": "knowledge_search"})
    assert [r["stage"] for r in j.events("r1")] == ["converse", "clarify"]


def test_close_run_marks_status_and_unfinished_excludes_it(tmp_path: Path) -> None:
    j = _journal(tmp_path)
    j.open_run("r1", "sess_00000001", "case_design", "proj_1", "converse", 1000)
    j.open_run("r2", "sess_00000001", "case_design", "proj_1", "clarify", 1001)
    j.close_run("r1", "done", 2000)
    assert [r["run_id"] for r in j.unfinished_runs()] == ["r2"]


def test_runs_for_session_returns_newest_first(tmp_path: Path) -> None:
    j = _journal(tmp_path)
    j.open_run("r1", "sess_00000001", "case_design", "proj_1", "converse", 1000)
    j.open_run("r2", "sess_00000001", "case_design", "proj_1", "clarify", 2000)
    assert [r["run_id"] for r in j.runs_for_session("sess_00000001")] == ["r2", "r1"]


def test_delete_session_cascades_events(tmp_path: Path) -> None:
    j = _journal(tmp_path)
    j.open_run("r1", "sess_00000001", "case_design", "proj_1", "converse", 1000)
    j.append("r1", "converse", "step", {"tool": "read"})
    assert j.delete_session("sess_00000001") == 1
    assert j.events("r1") == []
    assert j.runs_for_session("sess_00000001") == []


def test_event_for_unknown_run_raises_actionable(tmp_path: Path) -> None:
    import pytest

    from aitester.storage.sqlite import StoreError

    j = _journal(tmp_path)
    with pytest.raises(StoreError) as exc:
        j.append("nope", "converse", "step", {})
    assert "nope" in exc.value.detail
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_run_journal.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'aitester.storage.run_journal'`

- [ ] **Step 3: 实现**

```python
# backend/src/aitester/storage/run_journal.py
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
                 project_id: str, stage: str, started_at: int) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO run"
                    " (run_id, session_id, agent_id, project_id, stage, user_id, started_at)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (run_id, session_id, agent_id, project_id, stage, self._user_id, started_at),
                )
        finally:
            conn.close()

    def append(self, run_id: str, stage: str, type: str, payload: dict[str, Any]) -> int:
        conn = self._connect()
        try:
            with conn:
                row = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_event WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
                seq = int(row[0])
                exists = conn.execute(
                    "SELECT 1 FROM run WHERE run_id = ? AND user_id = ?",
                    (run_id, self._user_id),
                ).fetchone()
                if exists is None:
                    raise StoreError(f"运行记录不存在：{run_id}")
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
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT run_id, session_id, agent_id, project_id, stage, started_at FROM run"
                " WHERE status = 'running' AND user_id = ? ORDER BY started_at",
                (self._user_id,),
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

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
```

```python
# backend/src/aitester/storage/__init__.py
"""存储层：配置读写 + 项目级 SQLite。"""
from aitester.storage.json_config_repo import (
    ConfigStorageError,
    FileJsonConfigRepository,
    JsonConfigRepository,
)
from aitester.storage.run_journal import RunJournal
from aitester.storage.sqlite import DEFAULT_USER_ID, StoreError, init_schema, open_store

__all__ = [
    "ConfigStorageError",
    "DEFAULT_USER_ID",
    "FileJsonConfigRepository",
    "JsonConfigRepository",
    "RunJournal",
    "StoreError",
    "init_schema",
    "open_store",
]
```

注意：同时**删除** `storage/base.py` 与 `storage/in_memory.py`，并从 `chat.py` 移除 `self.repo` 的两处写入（`chat.py:123`、`chat.py:265`）及构造形参。这个抽象全仓无人读，留着会误导。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_run_journal.py -v`
Expected: 6 passed

- [ ] **Step 5: 提交**

```bash
git add backend/src/aitester/storage backend/tests/test_run_journal.py backend/src/aitester/services/chat.py
git commit -F - <<'EOF'
feat(storage): 运行日志读写，删除无人读的 Repository 抽象

Co-authored-by: CommandCodeBot <noreply@commandcode.ai>
EOF
```

---

## Task 3: namespace → stage，事件补 stage 字段

**Files:**
- Modify: `backend/src/aitester/kernel/events.py`
- Modify: `backend/src/aitester/kernel/orchestration.py`
- Modify: `backend/src/aitester/kernel/fold.py`
- Test: `backend/tests/test_kernel_stage_events.py`

**Interfaces:**
- Consumes: 无
- Produces:
  - `orchestration.stage_of(namespace: tuple[str, ...]) -> str` — `('stage_a:abc',)` → `'stage_a'`；空元组 → `''`
  - 六词事件构造器全部接受可选 `stage: str = ""`；事件里仅在非空时出现 `stage` 键（单图路径键集逐字不变）
  - `events.JOURNAL_KEYS = ("stage", "type")` 之外，`fold.FoldState` 新增 `on_event: Callable[[str, dict], None] | None`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_kernel_stage_events.py
from aitester.kernel import FoldState, delta_event, step_event, trace_of
from aitester.kernel.orchestration import stage_of


def test_stage_of_strips_checkpoint_suffix() -> None:
    assert stage_of(("stage_a:83fb5c77-76d9",)) == "stage_a"
    assert stage_of(("stage_a:83fb5c77", "inner:9f")) == "stage_a"
    assert stage_of(()) == ""


def test_stage_of_handles_namespace_without_suffix() -> None:
    assert stage_of(("converse",)) == "converse"


def test_single_graph_event_keys_are_unchanged_without_stage() -> None:
    assert set(delta_event(1, "x")) == {"type", "round", "text"}
    trace = trace_of("read", "ok", True, 1, "{}")
    assert set(step_event(trace)) == {"type", "tool", "ok", "round", "detail"}


def test_stage_appears_only_when_non_empty() -> None:
    assert delta_event(1, "x", stage="clarify")["stage"] == "clarify"
    trace = trace_of("read", "ok", True, 1, "{}")
    assert step_event(trace, stage="clarify")["stage"] == "clarify"


def test_fold_state_reports_every_event_but_delta_to_the_sink() -> None:
    written: list[tuple[str, dict]] = []
    state = FoldState(on_event=lambda t, p: written.append((t, p)))
    state.feed(("delta", {"round": 1, "text": "逐字"}))
    state.feed(("turn", {"round": 1, "text": "整轮", "stopped": False, "tool_calls": []}))
    state.feed(("tool", {"tool_call_id": "c1", "tool": "read", "result": "ok",
                         "ok": True, "call": {"name": "read", "args": {}},
                         "artifact": None}))
    assert [t for t, _ in written] == ["turn", "step"]
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_kernel_stage_events.py -v`
Expected: FAIL — `ImportError: cannot import name 'stage_of'`

- [ ] **Step 3: 实现**

在 `orchestration.py` 的 `_slice` 旁新增：

```python
def stage_of(namespace: tuple[str, ...]) -> str:
    """从 `subgraphs=True` 的 namespace 取子图名。

    实测形状是 `('stage_a:83fb5c77-76d9-…',)`：`节点名:checkpoint_id`。
    只取第一段、剥掉第一个冒号后的部分——嵌套子图的内层 namespace 不是"哪个子图在干活"。
    """
    if not namespace:
        return ""
    return str(namespace[0]).split(":", 1)[0]
```

`stream_events` 里把丢掉的 namespace 用起来：

```python
    for raw in raw_stream:
        namespace, mode, payload = _slice(raw)
        if nested and not namespace:
            continue
        stage = stage_of(namespace)
        for signal in translator(mode, payload):
            yield from state.feed(_with_stage(signal, stage))
```

其中：

```python
def _with_stage(signal: Signal, stage: str) -> Signal:
    """把子图名并进信号载荷：折流之后每个事件都带着"谁干的"，日志与前端都靠它分组。"""
    if not stage:
        return signal
    kind, payload = signal
    return kind, {**payload, "stage": stage}
```

`events.py` 各构造器加 `stage` 形参，且**仅非空时加键**：

```python
def delta_event(round_no: int, text: str, stage: str = "") -> dict[str, Any]:
    event = {"type": DELTA, "round": round_no, "text": text}
    if stage:
        event["stage"] = stage
    return event
```

`call_event`/`step_event`/`draft_event`/`wait_event`/`ask_event`/`finish_event` 同款处理。`finish_event` 的 `stage` 取最后一个非空值。

`fold.py` 的 `FoldState` 加日志回调，并在 `feed` 每个事件产出时调用：

```python
@dataclass
class FoldState:
    # …既有字段…
    on_event: Callable[[str, dict[str, Any]], None] | None = None
```

在 `delta`/`turn`/`tool`/`interrupts`/`stage` 各分支里，构造出事件后先 `self._emit(ev)` 再 `yield`；`delta` 不落日志：

```python
    def _emit(self, event: dict[str, Any]) -> None:
        """把事件交给记录态；`delta` 逐字刷屏，没有记录价值。"""
        if self.on_event is None or event.get("type") == DELTA:
            return
        self.on_event(str(event.get("type") or ""), event)
```

同时删除 `kind == "stage"` 整个分支与 `FoldState.stage_output` 字段、`finish_event` 的 `stage_output` 形参——已实证没有任何 translator 发这个信号（死通道）。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_kernel_stage_events.py tests/test_kernel_stage_graph.py tests/test_stream_graph.py -v`
Expected: 全绿（后两个是既有回归，确认改动没有破坏单图路径键集与宿主行为）

- [ ] **Step 5: 提交**

```bash
git add backend/src/aitester/kernel backend/tests/test_kernel_stage_events.py
git commit -F - <<'EOF'
feat(kernel): 事件带子图归属，namespace 不再丢弃，删除死掉的 stage_output 通道

Co-authored-by: CommandCodeBot <noreply@commandcode.ai>
EOF
```

---

## Task 4: 记录态接上日志（含子图正文覆盖回归）

**Files:**
- Modify: `backend/src/aitester/services/chat.py`
- Test: `backend/tests/test_chat_run_journal.py`

**Interfaces:**
- Consumes: `RunJournal`（Task 2）、`FoldState.on_event` 与 `stage` 字段（Task 3）
- Produces:
  - `ChatService.__init__` 新增形参 `journals: ProjectJournals | None = None`
  - `services/journal_registry.py` 新增 `class ProjectJournals`：`journal_for(project_id: str) -> RunJournal`，内部按 `project_id` 缓存，路径取自 `project_runtime_root(project.dir) / "store.db"`
  - `stream_turn` 在开跑前 `open_run`，终态或挂起时按 `close_run(run_id, "done"|"stopped"|"pending", now)`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_chat_run_journal.py
from pathlib import Path

from langchain_core.messages import AIMessage

from aitester.services.chat import ChatService
from aitester.storage.run_journal import RunJournal
from streaming_fakes import ScriptedProvider


def test_two_stages_both_appear_in_journal_even_though_reply_is_last(tmp_path: Path) -> None:
    """子图正文会被 finish.reply 覆盖，这是需要日志的直接证据。

    fold 的"后写覆盖"语义决定 finish.reply 只留最后一个子图的正文；
    日志必须两条 turn 都在，否则前端回放会丢前一个子图说过的话。
    """
    journal = RunJournal(tmp_path / "store.db")
    journal.open_run("r1", "sess_00000001", "case_design", "proj_1", "converse", 1000)

    written: list[tuple[str, dict]] = []
    from aitester.kernel import FoldState

    state = FoldState(on_event=lambda t, p: written.append((t, p)))
    for signal in [
        ("turn", {"round": 1, "text": "[converse] 地一条", "stopped": False,
                  "tool_calls": [], "stage": "converse"}),
        ("turn", {"round": 1, "text": "[clarify] 第二条", "stopped": False,
                  "tool_calls": [], "stage": "clarify"}),
    ]:
        list(state.feed(signal))

    assert state.finish()["reply"] == "[clarify] 第二条"      # 前者被覆盖
    turns = [p for t, p in written if t == "turn"]
    assert [p["text"] for p in turns] == ["[converse] 地一条", "[clarify] 第二条"]
    assert [p["stage"] for p in turns] == ["converse", "clarify"]
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_chat_run_journal.py -v`
Expected: FAIL — `KeyError` 或断言失败（`stage` 尚未透传到事件）

- [ ] **Step 3: 实现**

新建 `backend/src/aitester/services/journal_registry.py`：

```python
"""按项目打开运行日志：每项目一个 `store.db`，跟着项目目录走。

项目自包含是硬约束（拷走即搬家、删除即清空），所以日志不做服务端集中存放。
同一项目内复用同一个 `RunJournal` 实例，避免重复建表。
"""

from __future__ import annotations

import threading
from pathlib import Path

from aitester.project_runtime import project_runtime_root
from aitester.services.project_config import ProjectService
from aitester.storage.run_journal import RunJournal


class ProjectJournals:
    def __init__(self, projects: ProjectService) -> None:
        self._projects = projects
        self._cache: dict[str, RunJournal] = {}
        self._lock = threading.Lock()

    def journal_for(self, project_id: str) -> RunJournal:
        with self._lock:
            journal = self._cache.get(project_id)
            if journal is not None:
                return journal
            project = self._projects.get(project_id)
            db = Path(project["dir"]).expanduser().resolve() / project_runtime_root(
                project["dir"]).name / "store.db"
            journal = RunJournal(db)
            self._cache[project_id] = journal
            return journal
```

`chat.py` 的 `_fold_turn` 里把 `FoldState` 接到日志：在 `stream_turn` 前 `open_run`，把 `on_event` 设为写日志的闭包，`_persist` / `_hold` 之后 `close_run`。`ChatMessage` 落盘时补 `run_id`（Task 7 消费）。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_chat_run_journal.py tests/test_agent_runtime.py -v`
Expected: 全绿

- [ ] **Step 5: 提交**

```bash
git add backend/src/aitester/services backend/tests/test_chat_run_journal.py
git commit -F - <<'EOF'
feat(chat): 回合过程写入运行日志，补子图正文覆盖的回归用例

Co-authored-by: CommandCodeBot <noreply@commandcode.ai>
EOF
```

---

## Task 5: 自实现 SQLite 检查点 saver

**Files:**
- Create: `backend/src/aitester/kernel/sqlite_saver.py`
- Test: `backend/tests/test_sqlite_saver.py`

**Interfaces:**
- Consumes: `open_store`（Task 1）
- Produces:
  - `class SqliteSaver(BaseCheckpointSaver)`，构造 `__init__(self, db_path: Path)`，自带建表
  - 同步：`get_tuple` / `list` / `put` / `put_writes` / `delete_thread`
  - 异步：`aget_tuple` / `alist` / `aput` / `aput_writes` / `adelete_thread`（转调同步实现）

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_sqlite_saver.py
from pathlib import Path

from langchain_core.messages import HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from typing_extensions import TypedDict

from aitester.kernel.sqlite_saver import SqliteSaver


class _S(TypedDict, total=False):
    messages: list
    decision: str


def _build(saver):
    def work(state: _S):
        if not state.get("decision"):
            answer = interrupt({"call_id": "c1", "tool": "write"})
            return {"decision": str(answer)}
        return {"decision": state["decision"]}

    g = StateGraph(_S)
    g.add_node("work", work)
    g.add_edge(START, "work")
    g.add_edge("work", END)
    return g.compile(checkpointer=saver)


def test_interrupt_persists_and_resumes_across_new_instance(tmp_path: Path) -> None:
    """跨实例续跑：进程 A 中断挂起，进程 B 用新 saver 续跑拿回决策。

    `pending_writes` 必须带 channel 名（实测三元组是 task_id/channel/value）；
    用序号顶替 channel 会让续跑报 "wrote to unknown channel 0"。
    """
    db = tmp_path / "store.db"
    thread = {"configurable": {"thread_id": "t1"}}

    first = SqliteSaver(db)
    out = _build(first).invoke({"messages": [HumanMessage(content="go")]}, thread)
    assert "__interrupt__" in out

    second = SqliteSaver(db)                      # 新实例 = 模拟重启
    tup = second.get_tuple(thread)
    assert tup is not None
    assert tup.pending_writes
    assert tup.pending_writes[0][1] == "__interrupt__"

    resumed = _build(second).invoke(Command(resume="APPROVE"), thread)
    assert resumed["decision"] == "APPROVE"


def test_delete_thread_removes_checkpoints_and_writes(tmp_path: Path) -> None:
    db = tmp_path / "store.db"
    thread = {"configurable": {"thread_id": "t1"}}
    saver = SqliteSaver(db)
    _build(saver).invoke({"messages": [HumanMessage(content="go")]}, thread)
    assert saver.get_tuple(thread) is not None

    saver.delete_thread("t1")
    assert saver.get_tuple(thread) is None
    assert list(saver.list(thread)) == []


def test_list_returns_newest_checkpoint_first(tmp_path: Path) -> None:
    db = tmp_path / "store.db"
    thread = {"configurable": {"thread_id": "t1"}}
    saver = SqliteSaver(db)
    _build(saver).invoke({"messages": [HumanMessage(content="go")]}, thread)
    ids = [t.config["configurable"]["checkpoint_id"] for t in saver.list(thread)]
    assert ids == sorted(ids, reverse=True)
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_sqlite_saver.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'aitester.kernel.sqlite_saver'`

- [ ] **Step 3: 实现**

按上面"已实证的前提"第 2、3 条写。要点：

- 表 `checkpoint`（`thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, ctype, cdata, mtype, mdata`，主键三列）
- 表 `checkpoint_write`（`thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, ctype, cdata`）——**channel 必须是一列**
- 序列化统一走 `langgraph.checkpoint.serde.jsonplus.JsonPlusSerializer` 的 `dumps_typed`/`loads_typed`
- 异步方法逐一转调同步实现（基类不自动桥接，实测 `NotImplementedError`）
- 连接每次新建、用后关闭；写操作用 `with conn` 包事务

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_sqlite_saver.py -v`
Expected: 3 passed

- [ ] **Step 5: 提交**

```bash
git add backend/src/aitester/kernel/sqlite_saver.py backend/tests/test_sqlite_saver.py
git commit -F - <<'EOF'
feat(kernel): 自实现 SQLite 检查点 saver，跨进程可续跑

不引 langgraph-checkpoint-sqlite：实测它会强升 checkpoint 4.2.0→4.3.2
并带入需编译的原生包 sqlite-vec。

Co-authored-by: CommandCodeBot <noreply@commandcode.ai>
EOF
```

---

## Task 6: 检查点按项目作用域接线

**Files:**
- Modify: `backend/src/aitester/kernel/runtime.py`
- Modify: `backend/src/aitester/main.py`
- Test: `backend/tests/test_checkpointer_scope.py`

**Interfaces:**
- Consumes: `SqliteSaver`（Task 5）
- Produces:
  - `runtime.bind_saver(saver: BaseCheckpointSaver)` / `runtime.unbind_saver()` — 绑定到**当前线程**的 `threading.local()`
  - `runtime.get_checkpointer()` 语义不变（返回当前线程绑定的 saver；未绑定则退回进程内 `InMemorySaver`，保证单测与 echo 路径零改动）
  - `drop_thread(thread_id)` 语义不变

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_checkpointer_scope.py
import threading
from pathlib import Path

from aitester.kernel import runtime
from aitester.kernel.sqlite_saver import SqliteSaver


def test_default_checkpointer_is_in_memory() -> None:
    assert runtime.get_checkpointer().__class__.__name__ == "InMemorySaver"


def test_bound_saver_wins_and_unbind_restores_default(tmp_path: Path) -> None:
    saver = SqliteSaver(tmp_path / "store.db")
    runtime.bind_saver(saver)
    try:
        assert runtime.get_checkpointer() is saver
    finally:
        runtime.unbind_saver()
    assert runtime.get_checkpointer().__class__.__name__ == "InMemorySaver"


def test_two_threads_do_not_see_each_others_saver(tmp_path: Path) -> None:
    """线程局部隔离：两个项目并发跑时，各自装配期读到的 saver 必须是自己的。"""
    a, b = SqliteSaver(tmp_path / "a.db"), SqliteSaver(tmp_path / "b.db")
    seen: dict[str, object] = {}

    def worker(name: str, saver) -> None:
        runtime.bind_saver(saver)
        try:
            seen[name] = runtime.get_checkpointer()
        finally:
            runtime.unbind_saver()

    threads = [threading.Thread(target=worker, args=("a", a)),
               threading.Thread(target=worker, args=("b", b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert seen["a"] is a
    assert seen["b"] is b
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_checkpointer_scope.py -v`
Expected: FAIL — `AttributeError: module 'aitester.kernel.runtime' has no attribute 'bind_saver'`

- [ ] **Step 3: 实现**

`runtime.py`：

```python
_FALLBACK: BaseCheckpointSaver = InMemorySaver()
_LOCAL = threading.local()


def bind_saver(saver: BaseCheckpointSaver) -> None:
    """把 saver 绑到**当前线程**，供紧接着的图装配期读取。

    为什么是线程局部：图只认 `compile(checkpointer=…)` 那一个对象，而
    `config.configurable["__checkpointer"]` 实测被接受但不生效（仍写编译期那个）。
    一次 run 的装配（`build()`）与执行（`stream_events`）在同一线程，所以在
    `build()` 之前绑定即等价于"按 run 指定 saver"。

    单进程多项目并发时，线程局部保证互不串——进程级全局变量在这里是错的。
    """
    _LOCAL.saver = saver


def unbind_saver() -> None:
    _LOCAL.saver = None


def get_checkpointer() -> BaseCheckpointSaver:
    return getattr(_LOCAL, "saver", None) or _FALLBACK
```

`drop_thread` 改为按**当前绑定**删除；未绑定时删 fallback（保持既有语义）。

`main.py` / `chat.py` 装配处：在调用 `orchestration.stream(...)` 之前 `bind_saver(project_saver)`，在生成器 `finally` 里 `unbind_saver()`。注意 `stream_turn` 返回的是生成器，实际执行发生在 SSE 泵线程里——`bind`/`unbind` 必须放进那个生成器体内部，而不是调用方。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_checkpointer_scope.py tests/test_kernel_stage_graph.py tests/test_agent_runtime.py -v`
Expected: 全绿

- [ ] **Step 5: 提交**

```bash
git add backend/src/aitester/kernel/runtime.py backend/src/aitester/main.py backend/tests/test_checkpointer_scope.py
git commit -F - <<'EOF'
feat(kernel): 检查点 saver 线程局部绑定，按项目隔离且并发不串

Co-authored-by: CommandCodeBot <noreply@commandcode.ai>
EOF
```

---

## Task 7: 启动时重建待批表 + 会话行带 run_id

**Files:**
- Modify: `backend/src/aitester/services/session_store.py`
- Modify: `backend/src/aitester/services/pending.py`
- Modify: `backend/src/aitester/main.py`
- Test: `backend/tests/test_restart_recovery.py`

**Interfaces:**
- Consumes: `RunJournal.unfinished_runs`（Task 2）、`SqliteSaver.get_tuple`（Task 5）
- Produces:
  - `ChatMessage` 新增 `run_id: str = ""`，`to_dict`/`from_dict` 双向；老行缺省空串（零迁移）
  - `SessionStore.append(..., run_id: str = "")`
  - `PendingRegistry.rebuild(entries: list[PendingEntry]) -> int`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_restart_recovery.py
from pathlib import Path

from aitester.services.session_store import SessionStore


def test_message_run_id_roundtrips_and_legacy_rows_default_empty(tmp_path: Path) -> None:
    store = SessionStore(tmp_path, agent_id="case_design")
    store.create("sess_00000001", "case_design", "proj_1", "你好")
    store.append("sess_00000001", "assistant", "答", run_id="abc123")
    rows = store.messages("sess_00000001")
    assert rows[-1].run_id == "abc123"

    # 老行没有 run_id 键：读出来是空串，不是异常
    path = tmp_path / "sess_00000001.jsonl"
    path.write_text(
        '{"name":"user","role":"user","content":"老","created_at":"2026-01-01T00:00:00+08:00",'
        '"id":"m1","agent_id":"case_design","session_id":"sess_00000001","steps":null,'
        '"stopped":false}\n',
        encoding="utf-8",
    )
    assert store.messages("sess_00000001")[0].run_id == ""


def test_append_does_not_reread_whole_file_for_count(tmp_path: Path) -> None:
    """message_count 必须是增量：整读全文是 O(n²) 的主因。"""
    store = SessionStore(tmp_path, agent_id="case_design")
    store.create("sess_00000001", "case_design", "proj_1", "你好")
    calls = {"n": 0}
    original = store.messages

    def counting(sid):
        calls["n"] += 1
        return original(sid)

    store.messages = counting
    store.append("sess_00000001", "user", "a")
    store.append("sess_00000001", "assistant", "b")
    assert calls["n"] == 0
    assert store.get("sess_00000001").message_count == 2
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_restart_recovery.py -v`
Expected: FAIL — `TypeError: append() got an unexpected keyword argument 'run_id'`

- [ ] **Step 3: 实现**

`ChatMessage` 加字段、`to_dict` 加键、`from_dict` 读缺省；`append` 接受 `run_id` 并把它写进行；把 `record["message_count"] = len(self.messages(session_id))` 改为 `record["message_count"] += 1`。

`PendingRegistry.rebuild`：

```python
    def rebuild(self, entries: list[PendingEntry]) -> int:
        """启动时从持久检查点 + 日志重建待批表：重启后那张卡还在，用户还能作答。

        只补表，不重新装配 PreparedRun 之外的东西——prepared 由调用方先建好。
        已存在同 run_id 的条目一律跳过：进程内新生成的 pending 优先，绝不被旧记录覆盖。
        """
        with self._lock:
            added = 0
            for entry in entries:
                if entry.run_id in self._runs:
                    continue
                self._runs[entry.run_id] = entry
                added += 1
            return added
```

`main.py` 的 `lifespan` 启动段：遍历 `ProjectService` 的每个项目 → 打开其 `store.db` → `journal.unfinished_runs()` → 对每条取 `SqliteSaver.get_tuple` → 有中断载荷则装配 `PendingEntry` 并 `rebuild`；无中断载荷的 run 直接 `close_run(status="abandoned")`。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_restart_recovery.py tests/test_session_store.py tests/test_pending*.py -v`
Expected: 全绿

- [ ] **Step 5: 提交**

```bash
git add backend/src/aitester/services backend/src/aitester/main.py backend/tests/test_restart_recovery.py
git commit -F - <<'EOF'
feat: 重启后从检查点与日志重建待批表，会话行带 run_id

Co-authored-by: CommandCodeBot <noreply@commandcode.ai>
```

---

## Task 8: 日志查询端点

**Files:**
- Modify: `backend/src/aitester/interaction/sessions.py`
- Modify: `backend/src/aitester/interaction/schemas.py`
- Test: `backend/tests/test_run_journal_api.py`

**Interfaces:**
- Consumes: `ProjectJournals.journal_for`（Task 4）
- Produces:
  - `GET /api/chat/sessions/{session_id}/runs` → `{"runs": [{run_id, stage, status, started_at, ended_at}]}`
  - `GET /api/chat/runs/{run_id}/journal` → `{"run_id", "events": [{seq, stage, type, payload}]}`
  - `GET /api/chat/pending` 语义不变（数据源变为可重建的缓存）

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_run_journal_api.py
def test_runs_endpoint_lists_newest_first(client, seeded_run) -> None:
    resp = client.get("/api/chat/sessions/sess_00000001/runs",
                      params={"agent_id": "case_design", "project_id": "proj_1"})
    assert resp.status_code == 200
    assert [r["run_id"] for r in resp.json()["runs"]] == ["r2", "r1"]


def test_journal_endpoint_returns_events_in_order(client, seeded_run) -> None:
    resp = client.get("/api/chat/runs/r1/journal")
    assert resp.status_code == 200
    events = resp.json()["events"]
    assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)
    assert {e["stage"] for e in events} >= {"converse"}


def test_unknown_run_returns_404_with_actionable_detail(client) -> None:
    resp = client.get("/api/chat/runs/nope/journal")
    assert resp.status_code == 404
    assert "nope" in resp.json()["detail"]
```

（`client` / `seeded_run` 用既有 `create_app(...)` 夹具建临时项目与两条 run。）

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_run_journal_api.py -v`
Expected: FAIL — 404 on `/runs`

- [ ] **Step 3: 实现**

`sessions.py` 照既有三端点的守门风格加两个只读端点：`project_id` 必填、未知 project 走 `ConfigNotFoundError → 404`、未知 run 回 `StoreError → 404` 且 detail 含 run_id。`schemas.py` 加 `RunInfo`、`RunEventInfo`、`RunsResponse`、`JournalResponse`。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_run_journal_api.py tests/test_kb_api.py -v`
Expected: 全绿

- [ ] **Step 5: 提交**

```bash
git add backend/src/aitester/interaction backend/tests/test_run_journal_api.py
git commit -F - <<'EOF'
feat(api): 新增会话 run 列表与 run 日志回放端点

Co-authored-by: CommandCodeBot <noreply@commandcode.ai>
EOF
```

---

## Task 9: 前端按子图归组展示

**Files:**
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/pages/chat/streamState.ts`
- Test: `frontend/src/pages/chat/streamState.test.ts`

**Interfaces:**
- Consumes: 后端 `stage` 字段、`/runs/{run_id}/journal`
- Produces:
  - `StreamEvent` 的 `delta`/`call`/`step`/`wait` 加可选 `stage?: string`
  - `StreamingState` 新增 `stages: string[]`（出现顺序）与 `stepsByStage: Record<string, ChatStep[]>`
  - `applyEvent` 按 `stage` 归组；`stage` 缺省时归入 `""` 组（单图路径行为不变）
  - `applyJournal(events, sessionId): StreamingState` — 把历史日志行折成同一个 state

- [ ] **Step 1: 写失败测试**

```ts
// frontend/src/pages/chat/streamState.test.ts（追加既有文件）
it("按 stage 归组，未标注的归入空组，单图路径行为不变", () => {
  let s = newStreamState();
  s = applyEvent(s, { type: "step", tool: "read", ok: true, round: 1, detail: "", stage: "converse" });
  s = applyEvent(s, { type: "step", tool: "knowledge_search", ok: true, round: 1, detail: "", stage: "clarify" });
  expect(s.stages).toEqual(["converse", "clarify"]);
  expect(s.stepsByStage.converse).toHaveLength(1);
  expect(s.stepsByStage.clarify[0].tool).toBe("knowledge_search");
});

it("历史日志折出的过程与实时流一致", () => {
  const journal = [
    { seq: 1, stage: "converse", type: "step", payload: { tool: "read", ok: true, round: 1, detail: "" } },
    { seq: 2, stage: "clarify", type: "step", payload: { tool: "write", ok: true, round: 1, detail: "" } },
  ];
  const state = applyJournal(journal, "sess_00000001");
  expect(state.stages).toEqual(["converse", "clarify"]);
  expect(state.stepsByStage.clarify[0].tool).toBe("write");
});
```

- [ ] **Step 2: 运行确认失败**

Run: `cd frontend && npm test -- --run streamState`
Expected: FAIL — `applyJournal` 未导出

- [ ] **Step 3: 实现**

`applyEvent` 的 `step`/`call` 分支写 `stepsByStage[ev.stage ?? ""]`；`stages` 按首次出现顺序维护去重。`applyJournal` 复用 `applyEvent`，把日志行还原成 `StreamEvent` 形状后逐条喂入。`client.ts` 加 `getRunJournal(runId)` 与 `getSessionRuns(sessionId)`。

**关键**：`finalize` 里那段"按 round 排序"的逻辑不再适用于跨子图——改用 `stages` 出现顺序 + 组内 `seq`。既有 `round` 排序保留在单组内部，避免破坏现有单图用例。

- [ ] **Step 4: 运行确认通过**

Run: `cd frontend && npm test -- --run && npm run build`
Expected: 全绿且构建通过

- [ ] **Step 5: 提交**

```bash
git add frontend/src
git commit -F - <<'EOF'
feat(ui): 过程块按子图归组，历史日志与实时流共用同一套折叠

Co-authored-by: CommandCodeBot <noreply@commandcode.ai>
```

---

## Task 10: 隔离收成声明式契约

**Files:**
- Modify: `backend/src/aitester/kernel/subgraph.py`
- Modify: `backend/src/aitester/kernel/react.py`
- Modify: `backend/src/aitester/agents/case_design/subgraphs/clarify.py`
- Test: `backend/tests/test_stage_isolation_contract.py`

**Interfaces:**
- Consumes: `StageSpec`（既有）
- Produces:
  - `ContextPolicy` 新增 `crossing_keys: tuple[str, ...] = ("reply",)` — 允许跨边界进父图的键
  - `build_stage_graph` 在子图退出时按 `crossing_keys` 统一裁剪，子图不再手写 `RemoveMessage`
  - `build_react_graph` 与 `build_clarify_graph` 删除各自的 `exit_node` / `report` 清空逻辑

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_stage_isolation_contract.py
from aitester.kernel import StageRegistry, StageSpec, ContextPolicy


def test_crossing_keys_default_is_reply_only() -> None:
    assert StageSpec("x", lambda p, t: None).context.crossing_keys == ("reply",)


def test_custom_crossing_keys_are_declarable() -> None:
    spec = StageSpec("x", lambda p, t: None,
                     context=ContextPolicy(crossing_keys=("reply", "next_hint")))
    assert spec.context.crossing_keys == ("reply", "next_hint")


def test_private_messages_still_do_not_leak_after_refactor() -> None:
    """裁剪从子图手写改为宿主声明后，隔离语义必须逐字不变。"""
    # 复用 test_kernel_stage_graph.py::test_private_messages_do_not_leak_to_the_next_stage
    # 的构造，断言 provider 看到的上下文仍只有公共对话
    ...
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_stage_isolation_contract.py -v`
Expected: FAIL — `AttributeError: 'ContextPolicy' object has no attribute 'crossing_keys'`

- [ ] **Step 3: 实现**

`ContextPolicy` 加 `crossing_keys`。`build_stage_graph` 的 `plan_node` 在收到子图产出后，按登记表里该 `StageSpec.context.crossing_keys` 过滤更新键。`react.py` 的 `exit_node` 与 `clarify.py` `report` 的 `RemoveMessage` 全部删除，改由宿主统一裁剪。

**前提验证**：`kernel/state.py` 里那条注释说"从 output schema 剔掉 messages 会让 tool 更新整段被过滤成 None"。改完必须跑 `test_kernel_stage_graph.py` 全套；若隔离失效，则保留子图内 `RemoveMessage`、只把 `crossing_keys` 作为文档化声明，并在计划注记里写明原因。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_stage_isolation_contract.py tests/test_kernel_stage_graph.py tests/test_clarify_graph.py -v`
Expected: 全绿

- [ ] **Step 5: 提交**

```bash
git add backend/src/aitester/kernel backend/src/aitester/agents backend/tests/test_stage_isolation_contract.py
git commit -F - <<'EOF'
refactor(kernel): 子图边界裁剪改为 StageSpec 声明，删掉各子图手写的清空

Co-authored-by: CommandCodeBot <noreply@commandcode.ai>
EOF
```

---

## Task 11: 收尾与文档

**Files:**
- Modify: `README.md`
- Modify: `backend/src/aitester/storage/json_config_repo.py`

- [ ] **Step 1: 给配置写加 fsync**

`FileJsonConfigRepository.save` 补 `flush` + `os.fsync`（POSIX 再 fsync 父目录），因为 `backend/data/model_config.json` 是明文 API Key 的唯一副本。

- [ ] **Step 2: 写失败测试**

```python
# backend/tests/test_config_atomic_write.py
def test_save_is_atomic_and_fsynced(tmp_path: Path, monkeypatch) -> None:
    calls = []
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (calls.append(fd), real_fsync(fd)))
    repo = FileJsonConfigRepository(tmp_path / "c.json")
    repo.save({"a": 1})
    assert calls                     # 至少一次 fsync
    assert repo.load() == {"a": 1}
```

- [ ] **Step 3: 运行确认失败**

Run: `uv run pytest tests/test_config_atomic_write.py -v`
Expected: FAIL — `calls` 为空

- [ ] **Step 4: 实现并更新 README**

`save` 里：`fh.write(text); fh.flush(); os.fsync(fh.fileno())`，再 `os.replace`。README 补一段说明 `.AiTester/store.db` 的存在、用途（运行日志 + 检查点）、以及它随项目目录走。

- [ ] **Step 5: 全量回归并提交**

Run: `uv run pytest -q && cd ../frontend && npm test -- --run && npm run build`
Expected: 全绿

```bash
git add README.md backend/src/aitester/storage/json_config_repo.py backend/tests/test_config_atomic_write.py
git commit -F - <<'EOF'
fix(storage): 配置写补 fsync，README 说明项目级 store.db

Co-authored-by: CommandCodeBot <noreply@commandcode.ai>
EOF
```

---

## Self-Review

**Spec coverage**

| Global Constraint | 落在哪个任务 |
|---|---|
| checkpoint 锁 4.2.0、不引官方 sqlite saver | Task 5（自实现）、Global Constraints |
| DB 在 `{project.dir}/.AiTester/store.db` | Task 1、Task 4（`journal_for` 路径）、Task 11（README） |
| 业务表带 `user_id` 且查询过滤 | Task 1（列与默认值）、Task 2（每处查询带 `AND user_id = ?`） |
| 沿用六词、不新增第七个 | Task 3（只补 `stage`） |
| `delta` 不入库 | Task 3（`_emit` 过滤） |
| 隔离不得回退 | Task 10（契约化）+ Task 3 既有回归 |
| 写序 checkpoint 先、日志后 | Task 4/7（`open_run` 先于 `FoldState` 装配） |
| 中文 detail 可照做 | Task 1/2/8（`StoreError.detail` 含 run_id / 路径） |

**Placeholder scan**：Task 10 的第三条测试用了 `...`（复用另一个文件的构造），这在计划里是唯一一处省略；已在注释里点名具体复用哪个用例，执行时照抄那个构造即可。

**Type consistency**：`RunJournal.append` 在 Task 2 定义、Task 4 消费，签名一致；`stage_of` 在 Task 3 定义、Task 4 通过信号消费；`bind_saver`/`unbind_saver` 在 Task 6 定义、Task 7 的 `main.py` 消费。

**已知风险**

1. Task 10 依赖一个未验证的 langgraph 行为（output schema 过滤）。已写明退化路径。
2. `bind_saver` 是线程局部状态，只有在 `build()` 与执行在同一线程时才成立。`stream_turn` 返回生成器、实际由 SSE 泵线程消费，所以 `bind`/`unbind` 必须落在**生成器体内部**的 `try/finally` 里，不能放在调用方。Task 6 已点明这一点，实现时若把 bind 放在路由层就会在并发下串项目。
3. 每个项目的 `SqliteSaver` 是长驻对象，持有连接或每次新建连接需在 Task 5 定清楚（推荐每次新建，避免跨线程共享 `sqlite3.Connection`）。
