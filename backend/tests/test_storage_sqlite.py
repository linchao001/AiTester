from pathlib import Path

from aitester.storage.sqlite import open_store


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
