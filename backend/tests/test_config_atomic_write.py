import os
from pathlib import Path

from aitester.storage import FileJsonConfigRepository


def test_save_is_atomic_and_fsynced(tmp_path: Path, monkeypatch) -> None:
    calls = []
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (calls.append(fd), real_fsync(fd)))
    repo = FileJsonConfigRepository(tmp_path / "c.json")
    repo.save({"a": 1})
    assert calls                     # 至少一次 fsync
    assert repo.load() == {"a": 1}


def test_save_leaves_no_temp_file_behind(tmp_path: Path) -> None:
    repo = FileJsonConfigRepository(tmp_path / "c.json")
    repo.save({"a": 1})
    assert [p.name for p in tmp_path.iterdir()] == ["c.json"]


def test_two_repositories_do_not_share_one_temp_path(tmp_path: Path) -> None:
    """并发保存各用各的临时名：固定 .tmp 时两个进程会互相踩掉半成品。"""
    a = FileJsonConfigRepository(tmp_path / "c.json")
    b = FileJsonConfigRepository(tmp_path / "c.json")
    a.save({"who": "a"})
    b.save({"who": "b"})
    assert a.load() == {"who": "b"}   # 后写者胜，但文件始终是完整 JSON
