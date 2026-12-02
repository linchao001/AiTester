"""端口层：协议是结构化的（Protocol），测试用「现有实现满足协议」来钉住契约。"""
from pathlib import Path

from aitester.storage import FileJsonConfigRepository, FileLogStore, JsonConfigRepository
from aitester.storage.ports import ConfigRepository, LogStore, TaskStoreProtocol


class _LogStoreStub:
    def append(self, key: str, text: str) -> None: ...
    def read(self, key: str) -> str: ...
    def delete(self, key: str) -> None: ...


class _TaskStoreStub:
    def start(self, *a, **k) -> None: ...
    def mark_running(self, task_id: str) -> None: ...
    def mark_waiting(self, task_id: str, *, prefix_text: str, steps: list, queue: list) -> None: ...
    def finish(self, task_id: str, status: str, error: str = "") -> int: return 0
    def abandon(self, task_id: str, error: str) -> int: return 0
    def update_session(self, task_id: str, session_id: str) -> None: ...
    def get(self, task_id: str): return None
    def unfinished(self, project_id: str) -> list: return []
    def list_by_session(self, session_id: str) -> list: return []
    def prune_finished(self, project_id: str, retention_days: int = 30, now_ms: int | None = None) -> int: return 0


def test_file_json_repo_satisfies_config_repository(tmp_path: Path):
    repo = FileJsonConfigRepository(tmp_path / "c.json")
    assert repo.load() is None
    repo.save({"version": 1})
    assert repo.load() == {"version": 1}
    _: ConfigRepository = repo  # 结构化协议：赋值即静态检查


def test_legacy_alias_is_engine_neutral_protocol():
    # 服务层 12 处 import 的旧名必须继续可用，且指向引擎中立协议
    assert JsonConfigRepository is ConfigRepository


def test_log_store_protocol_shape():
    store: LogStore = _LogStoreStub()  # 结构匹配即可替换


def test_task_store_protocol_shape():
    tasks: TaskStoreProtocol = _TaskStoreStub()
    assert tasks.unfinished("p") == []

def test_file_log_store_round_trip(tmp_path: Path):
    store = FileLogStore(tmp_path / "logs")
    assert store.read("tr_x") == ""            # 不存在的 key → 空串
    store.append("tr_x", "first\n")
    store.append("tr_x", "second\n")
    assert store.read("tr_x") == "first\nsecond\n"
    assert (tmp_path / "logs" / "tr_x.log").read_text(encoding="utf-8") == "first\nsecond\n"
    store.delete("tr_x")
    store.delete("tr_x")                        # 重复删不抛
    assert store.read("tr_x") == ""


def test_file_log_store_none_root_is_noop():
    store = FileLogStore(None)
    store.append("k", "text")                   # 不落盘不抛
    assert store.read("k") == ""
    store.delete("k")
