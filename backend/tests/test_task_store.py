from pathlib import Path

from aitester.storage.task_store import TaskStore


def _store(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path / "store.db")


def test_start_creates_running_unfinished_row(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.start("t1", "sess_1", "case_design", "p1", "boundary", "写文件")

    rows = store.unfinished("p1")
    assert [r.task_id for r in rows] == ["t1"]
    task = rows[0]
    assert task.status == "running"
    assert task.request == "写文件"
    assert task.session_id == "sess_1"
    assert store.unfinished("p2") == []


def test_schema_creation_is_idempotent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.start("t1", "sess_1", "case_design", "p1", "boundary", "写文件")
    again = _store(tmp_path)
    assert again.get("t1") is not None


def test_mark_waiting_roundtrips_prefix_steps_and_queue(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.start("t1", "sess_1", "case_design", "p1", "boundary", "写文件")

    steps = [{"tool": "write", "detail": "界外", "stage": "clarify"}]
    queue = [{"call_id": "c1", "tool": "write", "action": "写入界外文件",
              "target": "../a.md", "command": "", "cwd": ""}]
    store.mark_waiting("t1", prefix_text="我先想想", steps=steps, queue=queue)

    task = store.get("t1")
    assert task is not None
    assert task.status == "waiting"
    assert task.prefix_text == "我先想想"
    assert task.steps == steps
    assert task.queue == queue


def test_finish_moves_out_of_unfinished_and_keeps_history(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.start("t1", "sess_1", "case_design", "p1", "boundary", "写文件")

    assert store.finish("t1", "success") == 1
    assert store.unfinished("p1") == []
    task = store.get("t1")
    assert task is not None and task.status == "success"

    # 终态行不能被第二次收尾覆盖
    assert store.finish("t1", "failed", "late") == 0
    assert store.get("t1").status == "success"


def test_abandon_and_update_session(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.start("t1", "sess_1", "case_design", "p1", "boundary", "写文件")

    store.update_session("t1", "sess_2")
    assert store.get("t1").session_id == "sess_2"

    assert store.abandon("t1", "进程重启") == 1
    task = store.get("t1")
    assert task.status == "abandoned"
    assert task.error == "进程重启"
    assert store.unfinished("p1") == []


def test_prune_finished_only_removes_old_terminal_rows(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.start("done", "sess_1", "case_design", "p1", "boundary", "a")
    store.finish("done", "success")
    store.start("live", "sess_2", "case_design", "p1", "boundary", "b")
    store.start("recent", "sess_3", "case_design", "p1", "boundary", "c")
    store.finish("recent", "failed", "boom")

    done = store.get("done")
    cutoff = done.updated_at + 30 * 86_400_000 + 1
    assert store.prune_finished("p1", now_ms=cutoff) == 1
    assert store.get("done") is None
    assert store.get("recent") is not None

    assert store.prune_finished("p1", now_ms=10**15) == 1
    assert store.get("recent") is None
    assert store.get("live").status == "running"


def test_list_by_session(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.start("t1", "sess_1", "case_design", "p1", "boundary", "a")
    store.start("t2", "sess_1", "case_design", "p1", "boundary", "b")
    store.start("t3", "sess_2", "case_design", "p1", "boundary", "c")

    assert [t.task_id for t in store.list_by_session("sess_1")] == ["t1", "t2"]
