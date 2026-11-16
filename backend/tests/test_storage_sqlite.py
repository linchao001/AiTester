# backend/tests/test_storage_sqlite.py
from pathlib import Path

from aitester.storage.sqlite import DEFAULT_USER_ID, init_schema, open_store


def test_open_store_creates_parent_and_enables_wal(tmp_path: Path) -> None:
    db = tmp_path / "nested" / "store.db"
    conn = open_store(db)
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode.lower() == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        conn.close()


def test_init_schema_is_idempotent_and_business_tables_carry_user_id(tmp_path: Path) -> None:
    conn = open_store(tmp_path / "store.db")
    try:
        init_schema(conn)
        init_schema(conn)          # 第二次不得抛
        cols = {row[1] for row in conn.execute("PRAGMA table_info(run_event)")}
        assert "user_id" in cols
        default = conn.execute(
            "SELECT dflt_value FROM pragma_table_info('run_event') WHERE name='user_id'"
        ).fetchone()[0]
        assert DEFAULT_USER_ID in default
    finally:
        conn.close()


def test_run_event_seq_is_unique_per_run(tmp_path: Path) -> None:
    import sqlite3

    import pytest

    conn = open_store(tmp_path / "store.db")
    try:
        init_schema(conn)
        conn.execute(
            "INSERT INTO run (run_id, session_id, agent_id, project_id, stage, started_at)"
            " VALUES ('r1','sess_00000001','case_design','proj_1','converse',1)"
        )
        conn.execute(
            "INSERT INTO run_event (run_id, seq, stage, type, payload)"
            " VALUES ('r1', 1, 'converse', 'step', '{}')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO run_event (run_id, seq, stage, type, payload)"
                " VALUES ('r1', 1, 'converse', 'step', '{}')"
            )
    finally:
        conn.close()
