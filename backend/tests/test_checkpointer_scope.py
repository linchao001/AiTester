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


def test_drop_thread_uses_the_bound_saver(tmp_path: Path) -> None:
    """收摊要打在绑定库上：删错库会让检查点永久泄漏，重启后又被当可续 run 捡回来。"""
    saver = SqliteSaver(tmp_path / "store.db")
    runtime.bind_saver(saver)
    try:
        from langchain_core.messages import HumanMessage
        from langgraph.graph import END, START, StateGraph
        from typing_extensions import TypedDict

        class _S(TypedDict, total=False):
            messages: list

        def _n(state: _S):
            return {"messages": []}

        graph = StateGraph(_S)
        graph.add_node("n", _n)
        graph.add_edge(START, "n")
        graph.add_edge("n", END)
        compiled = graph.compile(checkpointer=runtime.get_checkpointer())
        thread = {"configurable": {"thread_id": "t-drop"}}
        compiled.invoke({"messages": [HumanMessage(content="x")]}, thread)
        assert saver.get_tuple(thread) is not None

        runtime.drop_thread("t-drop")
        assert saver.get_tuple(thread) is None
    finally:
        runtime.unbind_saver()
