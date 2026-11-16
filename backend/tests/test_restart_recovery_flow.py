"""重启恢复：进程被杀后，仍挂在人批的 run 必须能被重新捡回待批表。

这是「断点续跑」的用户可见部分——重启后刷新页面，那张卡还在，还能作答。
"""
from pathlib import Path
from types import SimpleNamespace

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from typing_extensions import TypedDict

from aitester.adapters.llm import MockProvider
from aitester.agents.case_design import react_orchestration
from aitester.services.agent_runtime import AgentInstance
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


class _S(TypedDict, total=False):
    messages: list
    reply: str


def _interrupting_build(provider, tools):
    """真实链路的形状：构图时取 `get_checkpointer()`。

    测试若直接 `g.compile()` 不传 checkpointer，图会用 LangGraph 默认的（不落盘），
    于是"重启后检查点还在"永远是假绿——那正是这里必须显式传的原因。
    """
    from aitester.kernel import get_checkpointer

    def gate(state: _S):
        interrupt({"call_id": "c1", "tool": "write", "action": "写文件",
                   "target": "a.md", "command": "", "cwd": "."})
        return {"reply": "已写"}

    g = StateGraph(_S)
    g.add_node("gate", gate)
    g.add_edge(START, "gate")
    g.add_edge("gate", END)
    return g.compile(checkpointer=get_checkpointer())


def _service(svc, journals) -> ChatService:
    runtime = SimpleNamespace(
        build=lambda aid, sid, provider_override=None, cwd=".", **_:
        AgentInstance(agent_id=aid, system_prompt="p", provider=MockProvider(), tools=[],
                      orchestration=react_orchestration(_interrupting_build)))
    return ChatService(provider=MockProvider(), agent_runtime=runtime,
                       projects=svc, sessions=SessionLocator(svc), journals=journals)


def test_pending_run_is_rebuilt_from_checkpoint(project) -> None:
    """模拟重启：run 挂在人批 → 新进程读日志 + 检查点 → 待批表里又有这张卡且能作答。"""
    svc, pid, _ = project
    journals = ProjectJournals(svc)

    # —— 第一个"进程"：跑到挂起
    first = _service(svc, journals)
    prepared = first.prepare("", "写文件", "case_design", pid)
    list(first.stream_turn(prepared, run_id="run-pend"))

    assert [r["run_id"] for r in journals.journal_for(pid).unfinished_runs()] == ["run-pend"]

    # —— 第二个"进程"：全新的 chat service / 待批表，只有磁盘上的日志与检查点
    second = _service(svc, journals)
    interrupted, waiting = journals.pending_checkpoint(pid, "run-pend")
    assert interrupted is True
    assert waiting and waiting[0]["call_id"] == "c1"

    rebuilt = second.prepare("", "写文件", "case_design", pid)
    assert second.rebuild_pending("run-pend", rebuilt, "写文件", waiting=waiting) is True

    entry = second.pending.peek("run-pend")
    assert entry is not None
    assert [c["call_id"] for c in entry.queue] == ["c1"]
    # 队列非空才可能续跑；空队列会被判成「无决策可喂」而永久 400
    second.approve("run-pend", "c1", "approve", False)
    assert second.pending.peek_resume("run-pend")["decision"] == "approve"


def test_run_without_interrupt_is_marked_abandoned(project) -> None:
    """跑到一半被杀的 run 没有中断载荷：续不了，必须标掉，否则每轮启动都白试。"""
    svc, pid, _ = project
    journal = RunJournal(Path(project[2]) / ".AiTester" / "store.db")
    journal.open_run("run-dead", "sess_00000001", "case_design", pid, "", 1000,
                     request="半截话")

    journals = ProjectJournals(svc)
    interrupted, waiting = journals.pending_checkpoint(pid, "run-dead")
    assert interrupted is False and waiting == []

    journal.close_run("run-dead", "abandoned", 2000)
    assert journals.journal_for(pid).unfinished_runs() == []


def test_rebuild_skips_when_entry_already_live(project) -> None:
    """进程内已有条目优先：重建绝不覆盖正在跑的那条。"""
    svc, pid, _ = project
    journals = ProjectJournals(svc)
    service = _service(svc, journals)
    prepared = service.prepare("", "写文件", "case_design", pid)
    list(service.stream_turn(prepared, run_id="run-live"))

    live = service.pending.peek("run-live")
    assert live is not None
    assert service.rebuild_pending("run-live", prepared, "x") is False
    assert service.pending.peek("run-live") is live
