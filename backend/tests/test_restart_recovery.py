"""重启恢复：任务表是调度源，检查点只提供图状态。

覆盖三条启动分支：有中断 → 待批卡回来；无中断 → abandoned；无任务行 → 孤儿线程清理。
"""

from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from test_chat_auth_api import _app, _default_app
from test_chat_pending import _Scripted
from test_chat_stream_api import _pid, _stream


class _S(TypedDict, total=False):
    messages: list


def test_recovery_payload_is_normalized_to_queue_shape() -> None:
    """检查点的中断载荷带 type 等额外键；恢复队列必须和 `_hold` 落内存时同形状。"""
    from aitester.services.chat import _queue_item

    auth = {"type": "wait", "call_id": "c1", "tool": "write", "action": "写文件",
            "target": "../a.md", "command": "", "cwd": ""}
    assert _queue_item(auth) == {k: auth[k] for k in
                                 ("call_id", "tool", "action", "target",
                                  "command", "cwd")}

    questions = [{"id": "g1", "question": "q", "default": "d"}]
    ask = {"type": "wait", "kind": "ask", "call_id": "ask-1",
           "title": "还有 1 个问题", "questions": questions}
    assert _queue_item(ask) == {"kind": "ask", "call_id": "ask-1",
                                "title": "还有 1 个问题", "questions": questions}


def _write_thread(saver, thread_id: str) -> None:
    """只写检查点、不写任务行：模拟旧版本残留或收尾失败。"""
    def node(state: _S) -> dict:
        return {"messages": []}

    graph = StateGraph(_S)
    graph.add_node("n", node)
    graph.add_edge(START, "n")
    graph.add_edge("n", END)
    graph.compile(checkpointer=saver).invoke(
        {"messages": [HumanMessage(content="x")]},
        {"configurable": {"thread_id": thread_id}},
    )


def test_running_without_interrupt_is_abandoned_on_startup(tmp_path: Path) -> None:
    first = _default_app(tmp_path)
    pid = _pid(first, tmp_path)
    first.state.checkpoints.tasks_for(pid).start(
        "dead", "sess_1", "case_design", pid, "boundary", "写文件")
    first.state.checkpoints.close_all()

    second = _default_app(tmp_path)
    with TestClient(second):
        pass

    task = second.state.checkpoints.tasks_for(pid).get("dead")
    assert task is not None and task.status == "abandoned"
    assert "中断点" in task.error
    assert second.state.checkpoints.saver_for(pid).get_tuple(
        {"configurable": {"thread_id": "dead"}}) is None


def test_orphan_checkpoint_is_pruned_on_startup(tmp_path: Path) -> None:
    first = _default_app(tmp_path)
    pid = _pid(first, tmp_path)
    _write_thread(first.state.checkpoints.saver_for(pid), "orphan")
    first.state.checkpoints.close_all()

    second = _default_app(tmp_path)
    with TestClient(second):
        pass

    assert second.state.checkpoints.saver_for(pid).get_tuple(
        {"configurable": {"thread_id": "orphan"}}) is None


def test_terminal_run_keeps_history_and_deletes_checkpoint(tmp_path: Path) -> None:
    application = _app(tmp_path, persist=True,
                       provider=_Scripted([AIMessage(content="答")]))
    pid = _pid(application, tmp_path)
    client = TestClient(application)

    frames = _stream(client, {"message": "生成用例", "agent_id": "case_design",
                              "project_id": pid})
    run_id = frames[0][1]["run_id"]
    assert frames[-1][0] == "done"

    task = application.state.checkpoints.tasks_for(pid).get(run_id)
    assert task is not None and task.status == "success"
    assert application.state.checkpoints.saver_for(pid).get_tuple(
        {"configurable": {"thread_id": run_id}}) is None
