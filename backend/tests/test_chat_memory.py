"""ChatService 的记忆钩子：召回拼进 system prompt、终态写入、以及关闭时的零变化。"""

from __future__ import annotations

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from aitester.adapters.llm import MockProvider
from aitester.config import Settings
from aitester.memory.service import RECALL_HEADER
from aitester.services import ChatService
from aitester.services.agent_runtime import AgentRuntime
from aitester.services.capability_config import CapabilityConfigService
from aitester.services.model_config import ModelConfigService
from aitester.services.project_config import ProjectService
from aitester.services.session_locator import SessionLocator
from aitester.storage import FileJsonConfigRepository


class FakeMemory:
    def __init__(self, block: str = ""):
        self.block = block
        self.recalls: list[dict] = []
        self.writes: list[dict] = []

    def recall(self, query, *, agent_id, project_id=""):
        self.recalls.append(
            {"query": query, "agent_id": agent_id, "project_id": project_id}
        )
        return self.block

    def remember(self, *, user_text, reply, agent_id, project_id="", session_id=""):
        self.writes.append(
            {"user_text": user_text, "reply": reply, "agent_id": agent_id,
             "project_id": project_id, "session_id": session_id}
        )


def _runtime(tmp_path) -> AgentRuntime:
    model_config = ModelConfigService(
        FileJsonConfigRepository(tmp_path / "model_config.json"),
        Settings(_env_file=None),
    )
    capability = CapabilityConfigService(
        FileJsonConfigRepository(tmp_path / "capability_config.json"), model_config
    )
    return AgentRuntime(capability, model_config)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "reqs"
    root.mkdir()
    svc = ProjectService(FileJsonConfigRepository(tmp_path / "projects.json"))
    created = svc.create(name="订单系统", desc="", dir_=str(root), agents=["case_design"])
    return svc, created["id"], root


def _service(tmp_path, project, *, memory):
    svc_proj, _, _ = project
    return ChatService(
        provider=MockProvider(),
        agent_runtime=_runtime(tmp_path),
        projects=svc_proj,
        sessions=SessionLocator(svc_proj),
        memory=memory,
    )


def _system_text(messages) -> str:
    head = messages[0]
    assert isinstance(head, SystemMessage)
    assert isinstance(messages[-1], HumanMessage)
    return head.content


def test_recall_block_is_appended_to_system_prompt(tmp_path, project):
    svc_proj, pid, _ = project
    memory = FakeMemory(block=f"{RECALL_HEADER}\n- [L2_FACT 0.91] 该项目用 pytest")
    svc = _service(tmp_path, project, memory=memory)

    prepared = svc.prepare("s1", "这项目用啥测试框架", "case_design", pid)

    text = _system_text(prepared.messages)
    assert text.endswith("该项目用 pytest")
    assert RECALL_HEADER in text
    # 智能体自己的 system prompt 仍在块之前，没有被替换
    assert text.index("用例") < text.index(RECALL_HEADER)
    assert memory.recalls == [
        {"query": "这项目用啥测试框架", "agent_id": "case_design", "project_id": pid}
    ]


def test_empty_recall_leaves_messages_untouched(tmp_path, project):
    svc_proj, pid, _ = project

    without = _service(tmp_path, project, memory=None).prepare(
        "s1", "问题", "case_design", pid)
    empty = _service(tmp_path, project, memory=FakeMemory(block="")).prepare(
        "s1", "问题", "case_design", pid)

    assert _system_text(empty.messages) == _system_text(without.messages)


def test_remember_runs_on_successful_persist(tmp_path, project):
    svc_proj, pid, root = project
    memory = FakeMemory()
    svc = _service(tmp_path, project, memory=memory)

    # 空串 = 服务端新建会话：prepare 会给出真实的 sess_ id
    prepared = svc.prepare("", "生成登录用例", "case_design", pid)
    sid = prepared.session_id
    assert sid.startswith("sess_")
    list(svc.stream_turn(prepared))

    assert len(memory.writes) == 1
    write = memory.writes[0]
    assert write["user_text"] == "生成登录用例"
    assert write["agent_id"] == "case_design"
    assert write["project_id"] == pid
    assert write["session_id"] == sid
    assert write["reply"]


def test_temporary_key_never_writes_memory(tmp_path, project):
    """临时键（非 sess_）既不落会话历史，也不进记忆库。"""
    svc_proj, pid, _ = project
    memory = FakeMemory()
    svc = _service(tmp_path, project, memory=memory)

    prepared = svc.prepare("temp-key", "一句话", "case_design", pid)
    list(svc.stream_turn(prepared))

    assert memory.writes == []


def test_memory_none_matches_previous_behaviour(tmp_path, project):
    """未装配记忆层时，行为与接入前完全一致（不召回、不写入）。"""
    svc_proj, pid, _ = project
    svc = _service(tmp_path, project, memory=None)

    prepared = svc.prepare("s1", "问题", "case_design", pid)
    assert RECALL_HEADER not in _system_text(prepared.messages)
    list(svc.stream_turn(prepared))


def test_recall_runs_before_orchestration(tmp_path, project):
    """prepare 阶段先召回并拼进 system prompt，编排在图里才跑。"""
    svc_proj, pid, _ = project
    memory = FakeMemory(block=RECALL_HEADER)
    svc = _service(tmp_path, project, memory=memory)

    prepared = svc.prepare("s1", "问题", "case_design", pid)
    assert len(memory.recalls) == 1
    assert RECALL_HEADER in _system_text(prepared.messages)
