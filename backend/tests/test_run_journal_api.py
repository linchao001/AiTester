"""运行日志查询端点：会话的 run 列表 + 单次 run 的事件回放。

前端重开会话时凭这两条回放子图过程：实时 SSE 与历史回放吃的是同一套六词事件，
所以这里只做「按 seq 读出来」，不重新解释语义。
"""
from pathlib import Path

from fastapi.testclient import TestClient

from aitester.config import Settings
from aitester.main import create_app


class _NoopKbManager:
    kb_root_dir = "kb-root"

    def start(self):
        pass

    def close_all(self, timeout: float = 30.0):
        pass


def _client(tmp_path: Path, pid_holder: dict) -> TestClient:
    application = create_app(
        model_config_path=tmp_path / "m.json",
        capability_config_path=tmp_path / "c.cap.json",
        projects_path=tmp_path / "p.json",
        settings=Settings(_env_file=None, kb_bases_dir=str(tmp_path / "bases")),
        memory_manager=_NoopKbManager(),
    )
    root = tmp_path / "reqs"
    root.mkdir(exist_ok=True)
    pid = application.state.project_config.create(
        name="订单系统", desc="", dir_=str(root), agents=["case_design"])["id"]
    pid_holder["pid"] = pid

    journal = application.state.journals.journal_for(pid)
    journal.open_run("r1", "sess_00000001", "case_design", pid, "converse", 1000,
                     request="第一句")
    journal.append("r1", "converse", "step", {"tool": "read", "ok": True,
                                              "round": 1, "detail": "{}"})
    journal.append("r1", "clarify", "turn", {"text": "第二段"})
    journal.close_run("r1", "done", 1100)
    journal.open_run("r2", "sess_00000001", "case_design", pid, "clarify", 2000,
                     request="第二句")
    return TestClient(application)


def test_session_runs_are_listed_newest_first(tmp_path: Path) -> None:
    holder: dict = {}
    client = _client(tmp_path, holder)
    resp = client.get("/api/chat/sessions/sess_00000001/runs",
                      params={"agent_id": "case_design", "project_id": holder["pid"]})
    assert resp.status_code == 200
    assert [r["run_id"] for r in resp.json()["runs"]] == ["r2", "r1"]


def test_run_journal_returns_events_in_seq_order_with_stage(tmp_path: Path) -> None:
    holder: dict = {}
    client = _client(tmp_path, holder)
    resp = client.get("/api/chat/runs/r1/journal")
    assert resp.status_code == 200
    events = resp.json()["events"]
    assert [e["seq"] for e in events] == [1, 2]
    assert [e["stage"] for e in events] == ["converse", "clarify"]
    assert events[1]["payload"] == {"text": "第二段"}


def test_unknown_run_returns_404_with_actionable_detail(tmp_path: Path) -> None:
    holder: dict = {}
    client = _client(tmp_path, holder)
    resp = client.get("/api/chat/runs/nope/journal")
    assert resp.status_code == 404
    assert "nope" in resp.json()["detail"]
