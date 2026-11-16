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


def test_threads_are_isolated(tmp_path: Path) -> None:
    db = tmp_path / "store.db"
    saver = SqliteSaver(db)
    _build(saver).invoke({"messages": [HumanMessage(content="a")]},
                         {"configurable": {"thread_id": "t1"}})
    assert saver.get_tuple({"configurable": {"thread_id": "t2"}}) is None
