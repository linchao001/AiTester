"""问答卡的作答链路：症状 → 登记 → 路由 → 待批视图。

与 test_clarify_graph 互补：那边验「卡怎么挂出来」，这里验「答回来之后怎么收」。
零网络、不跑图，只锁四段协议：
`gate.answers_from` 收哪种形状、`PendingRegistry.answer_text` 怎么落、
`POST /api/chat/answer` 的状态码、`GET /api/chat/pending` 怎么回显。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aitester.kernel.gate import ANSWER, GateAuthError, answers_from
from aitester.services.pending import (
    CALL_DECIDED_DETAIL,
    PENDING_GONE_DETAIL,
    RESUME_NOT_READY_DETAIL,
    CallDecidedError,
    PendingEntry,
    PendingGoneError,
    PendingRegistry,
    ResumeNotReadyError,
)
from test_chat_stream_api import _app, _pid

ASK_CALL_ID = "ask-clarify"
# 与 clarify.ask 挂出去的那张卡同形：kind + 三键，questions 逐题带默认结论
ASK_CARD = {
    "kind": "ask",
    "call_id": ASK_CALL_ID,
    "title": "需求澄清：还有 1 个问题需要你拍板",
    "questions": [{
        "id": "g2",
        "question": "谁能手动关闭订单？",
        "default": "仅运营角色可手动关闭",
    }],
}
# /api/chat/pending 回显的九键：问答卡不带六键授权字段，模型侧补空
CARD_VIEW = {
    **ASK_CARD, "tool": "", "action": "", "target": "", "command": "", "cwd": "",
}


def _entry(run_id: str, *, project_id: str = "p1") -> PendingEntry:
    """挂起条目：字段取材与 chat.py 的 open 分支一致，只为协议断言而造。"""
    return PendingEntry(
        run_id=run_id,
        thread_id=run_id,
        prepared=SimpleNamespace(),
        perm_mode="boundary",
        project_id=project_id,
        project_dir="D:/proj",
        session_key="case_design:sess_1",
        session_id="sess_1",
        agent_id="case_design",
        prefix_text="[moc",
        created_at=1.0,
        steps=[{"tool": "read", "ok": True, "round": 1, "detail": "{}"}],
        queue=[dict(ASK_CARD)],
    )


# ------------------------------------------------------------------ 续跑取值

def test_answers_from_coerces_values_to_text() -> None:
    """闸门只认「决策是 answer + 至少一条作答」；值一律转成字符串写进正文。"""
    assert answers_from({"decision": "answer", "answers": {"g1": "30 分钟"}}) == \
        {"g1": "30 分钟"}
    assert answers_from({"decision": "answer", "answers": {"g1": 30}}) == {"g1": "30"}


@pytest.mark.parametrize("value", [
    None,
    [],
    "answer",
    {"decision": "approve", "answers": {"g1": "x"}},
    {"decision": "answer"},
    {"decision": "answer", "answers": {}},
    {"decision": "answer", "answers": ["x"]},
])
def test_answers_from_rejects_every_other_shape(value) -> None:
    """错形状与空作答同罪：detail 逐字固定，不把空串放进改写正文。"""
    with pytest.raises(GateAuthError) as exc:
        answers_from(value)
    assert exc.value.detail == "作答格式不正确"


# ------------------------------------------------------------------ 注册表

def test_answer_text_moves_the_card_from_waiting_to_decided() -> None:
    registry = PendingRegistry()
    entry = _entry("run-1")
    registry.open(entry)

    registry.answer_text("run-1", ASK_CALL_ID, {"g2": "仅运营角色可手动关闭"})

    assert entry.waiting() == []
    assert entry.decided == [{**ASK_CARD, "decision": ANSWER}]


def test_answer_text_guards_unknown_run_and_repeat() -> None:
    registry = PendingRegistry()
    registry.open(_entry("run-1"))

    with pytest.raises(CallDecidedError) as unknown:
        registry.answer_text("run-1", "ask-other", {"g2": "x"})
    assert unknown.value.detail == CALL_DECIDED_DETAIL

    registry.answer_text("run-1", ASK_CALL_ID, {"g2": "x"})
    with pytest.raises(CallDecidedError) as again:
        registry.answer_text("run-1", ASK_CALL_ID, {"g2": "y"})
    assert again.value.detail == CALL_DECIDED_DETAIL

    with pytest.raises(PendingGoneError) as gone:
        registry.answer_text("run-404", ASK_CALL_ID, {"g2": "x"})
    assert gone.value.detail == PENDING_GONE_DETAIL


def test_resume_value_is_peeked_many_times_but_taken_once() -> None:
    """守卫不烧决策：真消费要等到续跑开跑，提前落 consumed 会喂错中断位。"""
    registry = PendingRegistry()
    registry.open(_entry("run-1"))
    registry.answer_text("run-1", ASK_CALL_ID, {"g2": "仅运营角色可手动关闭"})

    expected = {
        "call_id": ASK_CALL_ID,
        "decision": ANSWER,
        "remember": False,
        "answers": {"g2": "仅运营角色可手动关闭"},
    }
    assert registry.peek_resume("run-1") == expected
    assert registry.peek_resume("run-1") == expected
    assert registry.take_resume("run-1") == expected
    with pytest.raises(ResumeNotReadyError) as exc:
        registry.peek_resume("run-1")
    assert exc.value.detail == RESUME_NOT_READY_DETAIL


# ------------------------------------------------------------------ HTTP

def test_answer_route_registers_and_reports_conflicts(tmp_path: Path) -> None:
    application = _app(tmp_path)
    pid = _pid(application, tmp_path)
    application.state.chat_service.pending.open(_entry("run-1", project_id=pid))
    client = TestClient(application)
    body = {"run_id": "run-1", "call_id": ASK_CALL_ID,
            "answers": {"g2": "仅运营角色可手动关闭"}}

    ok = client.post("/api/chat/answer", json=body)
    assert ok.status_code == 204
    assert ok.content == b""                       # 只登记，正文由续跑下发

    again = client.post("/api/chat/answer", json=body)
    assert again.status_code == 409
    assert again.json()["detail"] == CALL_DECIDED_DETAIL

    gone = client.post("/api/chat/answer", json={**body, "run_id": "run-404"})
    assert gone.status_code == 404
    assert gone.json()["detail"] == PENDING_GONE_DETAIL

    empty = client.post("/api/chat/answer", json={**body, "answers": {}})
    assert empty.status_code == 422


def test_pending_view_echoes_the_ask_card_then_the_decision(tmp_path: Path) -> None:
    application = _app(tmp_path)
    pid = _pid(application, tmp_path)
    application.state.chat_service.pending.open(_entry("run-1", project_id=pid))
    client = TestClient(application)
    params = {"agent_id": "case_design", "project_id": pid}

    before = client.get("/api/chat/pending", params=params).json()
    assert len(before["runs"]) == 1
    run = before["runs"][0]
    assert run["run_id"] == "run-1"
    assert run["session_id"] == "sess_1"
    assert run["perm_mode"] == "boundary"
    assert run["prefix"] == "[moc"
    assert run["steps"] == [{"tool": "read", "ok": True, "round": 1, "detail": "{}"}]
    assert run["waiting"] == [CARD_VIEW]
    assert run["decided"] == []

    client.post("/api/chat/answer", json={"run_id": "run-1", "call_id": ASK_CALL_ID,
                                         "answers": {"g2": "仅运营角色可手动关闭"}})
    after = client.get("/api/chat/pending", params=params).json()["runs"][0]
    assert after["waiting"] == []
    assert after["decided"] == [{**CARD_VIEW, "decision": ANSWER}]


def test_pending_view_is_scoped_by_agent_and_project(tmp_path: Path) -> None:
    application = _app(tmp_path)
    pid = _pid(application, tmp_path)
    application.state.chat_service.pending.open(_entry("run-1", project_id=pid))
    client = TestClient(application)

    other = client.get("/api/chat/pending",
                       params={"agent_id": "case_design", "project_id": "p-other"}).json()
    assert other == {"runs": []}
    assert client.get("/api/chat/pending",
                      params={"agent_id": "case_design"}).status_code == 422
