from pathlib import Path

import pytest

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
    from aitester.storage.sqlite import StoreError

    j = _journal(tmp_path)
    with pytest.raises(StoreError) as exc:
        j.append("nope", "converse", "step", {})
    assert "nope" in exc.value.detail
