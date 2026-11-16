from pathlib import Path

from aitester.services.session_store import SessionStore


def test_message_run_id_roundtrips_and_legacy_rows_default_empty(tmp_path: Path) -> None:
    store = SessionStore(tmp_path, agent_id="case_design")
    store.create("sess_00000001", "case_design", "proj_1", "你好")
    store.append("sess_00000001", "assistant", "答", run_id="abc123")
    rows = store.messages("sess_00000001")
    assert rows[-1].run_id == "abc123"

    # 老行没有 run_id 键：读出来是空串，不是异常
    path = tmp_path / "sess_00000001.jsonl"
    path.write_text(
        '{"name":"user","role":"user","content":"老","created_at":"2026-01-01T00:00:00+08:00",'
        '"id":"m1","agent_id":"case_design","session_id":"sess_00000001","steps":null,'
        '"stopped":false}\n',
        encoding="utf-8",
    )
    assert store.messages("sess_00000001")[0].run_id == ""


def test_append_does_not_reread_whole_file_for_count(tmp_path: Path) -> None:
    """message_count 必须是增量：整读全文是 O(n²) 的主因。"""
    store = SessionStore(tmp_path, agent_id="case_design")
    store.create("sess_00000001", "case_design", "proj_1", "你好")
    calls = {"n": 0}
    original = store.messages

    def counting(sid):
        calls["n"] += 1
        return original(sid)

    store.messages = counting
    store.append("sess_00000001", "user", "a")
    store.append("sess_00000001", "assistant", "b")
    assert calls["n"] == 0
    assert store.get("sess_00000001").message_count == 2


def test_pending_registry_rebuild_skips_existing_runs() -> None:
    from aitester.services.pending import PendingEntry, PendingRegistry

    reg = PendingRegistry()
    live = PendingEntry(run_id="r1", thread_id="r1", prepared=None, perm_mode="boundary",
                        project_id="p1", project_dir="", session_key="k",
                        session_id="s", agent_id="a", prefix_text="", steps=[], queue=[])
    stale = PendingEntry(run_id="r2", thread_id="r2", prepared=None, perm_mode="boundary",
                         project_id="p1", project_dir="", session_key="k",
                         session_id="s", agent_id="a", prefix_text="", steps=[], queue=[])
    reg.open(live)
    assert reg.rebuild([live, stale]) == 1          # 已存在的跳过，不覆盖进程内新条目
    assert reg.peek("r1") is live
    assert reg.peek("r2") is stale
