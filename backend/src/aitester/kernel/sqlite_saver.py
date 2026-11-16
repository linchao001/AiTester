"""SQLite 检查点 saver：把一次 run 的图状态落到项目级 `store.db`，跨进程可续。

**为什么不引 `langgraph-checkpoint-sqlite`**：实测它会强升 `langgraph-checkpoint`
4.2.0 → 4.3.2，并带入需要编译的原生包 `sqlite-vec`。本工程是本地单机、按项目分库、
版本精确锁定的形态，为存储一个检查点多背一个原生依赖不划算。这里的实现只用标准库
`sqlite3` + 官方的 `JsonPlusSerializer`，覆盖 `BaseCheckpointSaver` 的同步与异步接口。

两条实测出来的硬约束：
1. `pending_writes` 的三元组是 `(task_id, channel, value)`——**channel 必须是一列**。
   用序号顶替 channel，续跑会报 `wrote to unknown channel 0`。
2. 基类不把同步方法桥接给异步版本（直接 `NotImplementedError`），所以异步方法要显式转调。

连接每次新建、用后即关：`sqlite3.Connection` 不能跨线程共享，而跑图在 SSE 泵线程里。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterator, Sequence

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    ChannelVersions,
)
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from aitester.storage.sqlite import open_store

SCHEMA = """
CREATE TABLE IF NOT EXISTS checkpoint (
    thread_id            TEXT NOT NULL,
    checkpoint_ns        TEXT NOT NULL DEFAULT '',
    checkpoint_id        TEXT NOT NULL,
    parent_checkpoint_id TEXT,
    ctype                TEXT NOT NULL,
    cdata                BLOB NOT NULL,
    mtype                TEXT NOT NULL,
    mdata                BLOB NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);

CREATE TABLE IF NOT EXISTS checkpoint_write (
    thread_id     TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    task_id       TEXT NOT NULL,
    idx           INTEGER NOT NULL,
    channel       TEXT NOT NULL,
    ctype         TEXT NOT NULL,
    cdata         BLOB NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);

CREATE INDEX IF NOT EXISTS idx_checkpoint_thread
    ON checkpoint (thread_id, checkpoint_ns, checkpoint_id DESC);
"""


class SqliteSaver(BaseCheckpointSaver):
    """按项目库持久化的检查点。终态由 `drop_thread` 删除，与内存实现的语义一致。"""

    def __init__(self, db_path: Path) -> None:
        super().__init__()
        self._db_path = Path(db_path)
        self._serde = JsonPlusSerializer()
        conn = open_store(self._db_path)
        try:
            with conn:
                conn.executescript(SCHEMA)
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        return open_store(self._db_path)

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        cfg = config["configurable"]
        thread_id = str(cfg["thread_id"])
        ns = str(cfg.get("checkpoint_ns") or "")
        wanted = cfg.get("checkpoint_id")
        conn = self._connect()
        try:
            if wanted:
                row = conn.execute(
                    "SELECT checkpoint_id, parent_checkpoint_id, ctype, cdata, mtype, mdata"
                    " FROM checkpoint WHERE thread_id=? AND checkpoint_ns=? AND checkpoint_id=?",
                    (thread_id, ns, str(wanted)),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT checkpoint_id, parent_checkpoint_id, ctype, cdata, mtype, mdata"
                    " FROM checkpoint WHERE thread_id=? AND checkpoint_ns=?"
                    " ORDER BY checkpoint_id DESC LIMIT 1",
                    (thread_id, ns),
                ).fetchone()
            if row is None:
                return None
            checkpoint_id, parent_id, ctype, cdata, mtype, mdata = row
            writes = conn.execute(
                "SELECT task_id, channel, ctype, cdata FROM checkpoint_write"
                " WHERE thread_id=? AND checkpoint_ns=? AND checkpoint_id=? ORDER BY task_id, idx",
                (thread_id, ns, checkpoint_id),
            ).fetchall()
        finally:
            conn.close()
        return CheckpointTuple(
            config={"configurable": {"thread_id": thread_id, "checkpoint_ns": ns,
                                     "checkpoint_id": checkpoint_id}},
            checkpoint=self._serde.loads_typed((ctype, cdata)),
            metadata=self._serde.loads_typed((mtype, mdata)),
            parent_config=(
                {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns,
                                  "checkpoint_id": parent_id}}
                if parent_id else None
            ),
            pending_writes=[
                (task_id, channel, self._serde.loads_typed((wctype, wcdata)))
                for task_id, channel, wctype, wcdata in writes
            ],
        )

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        cfg = (config or {}).get("configurable", {})
        thread_id = cfg.get("thread_id")
        if not thread_id:
            return
        ns = str(cfg.get("checkpoint_ns") or "")
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT checkpoint_id FROM checkpoint"
                " WHERE thread_id=? AND checkpoint_ns=? ORDER BY checkpoint_id DESC",
                (str(thread_id), ns),
            ).fetchall()
        finally:
            conn.close()
        if limit is not None:
            rows = rows[:limit]
        for (checkpoint_id,) in rows:
            found = self.get_tuple({"configurable": {
                "thread_id": str(thread_id), "checkpoint_ns": ns,
                "checkpoint_id": checkpoint_id}})
            if found is not None:
                yield found

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        cfg = config["configurable"]
        thread_id = str(cfg["thread_id"])
        ns = str(cfg.get("checkpoint_ns") or "")
        ctype, cdata = self._serde.dumps_typed(checkpoint)
        mtype, mdata = self._serde.dumps_typed(metadata)
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "INSERT OR REPLACE INTO checkpoint"
                    " (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,"
                    "  ctype, cdata, mtype, mdata) VALUES (?,?,?,?,?,?,?,?)",
                    (thread_id, ns, checkpoint["id"], cfg.get("checkpoint_id"),
                     ctype, cdata, mtype, mdata),
                )
        finally:
            conn.close()
        return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns,
                                 "checkpoint_id": checkpoint["id"]}}

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        cfg = config["configurable"]
        thread_id = str(cfg["thread_id"])
        ns = str(cfg.get("checkpoint_ns") or "")
        checkpoint_id = str(cfg["checkpoint_id"])
        conn = self._connect()
        try:
            with conn:
                for idx, (channel, value) in enumerate(writes):
                    ctype, cdata = self._serde.dumps_typed(value)
                    conn.execute(
                        "INSERT OR REPLACE INTO checkpoint_write"
                        " (thread_id, checkpoint_ns, checkpoint_id, task_id, idx,"
                        "  channel, ctype, cdata) VALUES (?,?,?,?,?,?,?,?)",
                        (thread_id, ns, checkpoint_id, task_id, idx, str(channel),
                         ctype, cdata),
                    )
        finally:
            conn.close()

    def delete_thread(self, thread_id: str) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute("DELETE FROM checkpoint_write WHERE thread_id=?", (thread_id,))
                conn.execute("DELETE FROM checkpoint WHERE thread_id=?", (thread_id,))
        finally:
            conn.close()

    # 基类不把同步实现桥接给异步接口（实测 NotImplementedError），显式转调。
    # 本项目全程同步跑图，异步签名只为满足接口契约。

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return self.get_tuple(config)

    async def alist(self, config, *, filter=None, before=None, limit=None):
        for item in self.list(config, filter=filter, before=before, limit=limit):
            yield item

    async def aput(self, config, checkpoint, metadata, new_versions):
        return self.put(config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        return self.put_writes(config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        return self.delete_thread(thread_id)
