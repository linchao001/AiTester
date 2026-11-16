from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from aitester.adapters.llm import MockProvider
from aitester.memory import InMemoryMemoryStore
from aitester.services.chat import ChatService
from aitester.services.journal_registry import ProjectJournals
from aitester.services.project_config import ProjectService
from aitester.services.session_locator import SessionLocator
from aitester.storage import FileJsonConfigRepository
from aitester.storage.run_journal import RunJournal


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "reqs"
    root.mkdir()
    svc = ProjectService(FileJsonConfigRepository(tmp_path / "projects.json"))
    created = svc.create(name="订单系统", desc="", dir_=str(root), agents=["case_design"])
    return svc, created["id"], root


def test_journal_lands_under_project_runtime_dir(project) -> None:
    svc, pid, root = project
    journals = ProjectJournals(svc)
    journal = journals.journal_for(pid)
    assert isinstance(journal, RunJournal)
    assert (root / ".AiTester" / "store.db").is_file()


def test_journal_instance_is_reused_per_project(project) -> None:
    svc, pid, _ = project
    journals = ProjectJournals(svc)
    assert journals.journal_for(pid) is journals.journal_for(pid)


def test_two_stages_both_appear_in_journal_even_though_reply_is_last() -> None:
    """子图正文会被 finish.reply 覆盖，这是需要日志的直接证据。

    fold 的「后写覆盖」语义决定 finish.reply 只留最后一个子图的正文；
    日志必须两条 turn 都在，否则前端回放会丢前一个子图说过的话。
    """
    from aitester.kernel import FoldState

    written: list[tuple[str, dict]] = []
    state = FoldState(on_event=lambda t, p: written.append((t, p)))
    for signal in [
        ("turn", {"round": 1, "text": "[converse] 第一条", "stopped": False,
                  "tool_calls": [], "stage": "converse"}),
        ("turn", {"round": 1, "text": "[clarify] 第二条", "stopped": False,
                  "tool_calls": [], "stage": "clarify"}),
    ]:
        list(state.feed(signal))

    assert state.finish()["reply"] == "[clarify] 第二条"      # 前者被覆盖
    turns = [p for t, p in written if t == "turn"]
    assert [p["text"] for p in turns] == ["[converse] 第一条", "[clarify] 第二条"]
    assert [p["stage"] for p in turns] == ["converse", "clarify"]


def test_stream_turn_writes_events_into_the_project_journal(project) -> None:
    """接线验收：一次真实回合跑完，日志里能读到这轮的 step 与 turn。"""
    svc, pid, _ = project
    journals = ProjectJournals(svc)

    class _FakeGraph:
        def stream(self, state, *, config=None, stream_mode=None):
            yield ("custom", {"type": "turn", "round": 1, "text": "", "stopped": False,
                              "tool_calls": [{"id": "c1", "name": "read",
                                              "args": {"file_path": "a.md"}}]})
            yield ("updates", {"tools": {"messages": [
                __import__("langchain_core.messages", fromlist=["ToolMessage"])
                .ToolMessage(content="正文", tool_call_id="c1", name="read")]}})
            yield ("custom", {"type": "turn", "round": 2, "text": "读完了",
                              "stopped": False, "tool_calls": []})

    from aitester.agents.case_design import react_orchestration
    from aitester.services.agent_runtime import AgentInstance

    runtime = SimpleNamespace(
        build=lambda aid, sid, provider_override=None, cwd=".", **_:
        AgentInstance(agent_id=aid, system_prompt="p", provider=MockProvider(), tools=[],
                      orchestration=react_orchestration(lambda provider, tools: _FakeGraph())))

    service = ChatService(provider=MockProvider(), agent_runtime=runtime,
                          projects=svc, sessions=SessionLocator(svc), journals=journals)
    prepared = service.prepare("", "读文件", "case_design", pid)
    events = list(service.stream_turn(prepared, run_id="run-abc"))
    assert events[-1]["type"] == "done"

    rows = journals.journal_for(pid).events("run-abc")
    kinds = [r["type"] for r in rows]
    assert "call" in kinds and "step" in kinds and "turn" in kinds
    assert any(r["payload"].get("text") == "读完了" for r in rows if r["type"] == "turn")


def test_journal_records_pending_status_when_turn_suspends(project) -> None:
    """挂起也要收卷：状态记 pending，重启后据此判断这条 run 还活着。

    用真实的 langgraph interrupt 而不是假事件：`_fold_turn` 认的是 finish.pending，
    而 pending 只在折流收到 `__interrupt__` 分片时才为真。
    """
    from langchain_core.messages import HumanMessage
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import interrupt
    from typing_extensions import TypedDict

    from aitester.agents.case_design import react_orchestration
    from aitester.services.agent_runtime import AgentInstance

    svc, pid, _ = project
    journals = ProjectJournals(svc)

    class _S(TypedDict, total=False):
        messages: list
        reply: str

    def _gate(state: _S):
        # 真实中断：折流会从 updates 分片里拿到 __interrupt__
        interrupt({"call_id": "c1", "tool": "write", "action": "写文件",
                   "target": "a.md", "command": "", "cwd": "."})
        return {"reply": "已写"}

    def _build_graph(provider, tools):
        g = StateGraph(_S)
        g.add_node("gate", _gate)
        g.add_edge(START, "gate")
        g.add_edge("gate", END)
        return g.compile()

    runtime = SimpleNamespace(
        build=lambda aid, sid, provider_override=None, cwd=".", **_:
        AgentInstance(agent_id=aid, system_prompt="p", provider=MockProvider(), tools=[],
                      orchestration=react_orchestration(_build_graph)))

    service = ChatService(provider=MockProvider(), agent_runtime=runtime,
                          projects=svc, sessions=SessionLocator(svc), journals=journals)
    prepared = service.prepare("", "写文件", "case_design", pid)
    list(service.stream_turn(prepared, run_id="run-pend"))

    runs = journals.journal_for(pid).unfinished_runs()
    assert [r["run_id"] for r in runs] == ["run-pend"]
