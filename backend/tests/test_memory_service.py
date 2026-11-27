"""MemoryService：落点、降级、拼装与后台写入（注入假 client，不真建 Hy Memory）。"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from aitester import config as app_config
from aitester.config import Settings
from aitester.memory import paths as memory_paths
from aitester.memory.service import RECALL_HEADER, MemoryService, format_recall_block
from aitester.services.memory_config import MemoryConfigService
from aitester.services.model_config import ModelConfigService
from aitester.storage import FileJsonConfigRepository


class FakeClient:
    def __init__(
        self,
        *,
        response=None,
        error=None,
        add_delay=0.0,
        finalize_response=None,
        finalize_error=None,
        evolve_response=None,
        evolve_error=None,
    ):
        self.search_calls: list[dict] = []
        self.add_calls: list[dict] = []
        self.finalize_calls: list[dict] = []
        self.evolve_calls: list[dict] = []
        self.closed = False
        self._response = response
        self._error = error
        self._add_delay = add_delay
        self._finalize_response = finalize_response
        self._finalize_error = finalize_error
        self._evolve_response = evolve_response
        self._evolve_error = evolve_error

    def search(self, **kwargs):
        self.search_calls.append(kwargs)
        if self._error:
            raise self._error
        return self._response or {}

    def add(self, data, **kwargs):
        self.add_calls.append({"data": data, **kwargs})
        if self._add_delay:
            time.sleep(self._add_delay)
        return {"success": True}

    def finalize_session(self, **kwargs):
        self.finalize_calls.append(kwargs)
        if self._finalize_error:
            raise self._finalize_error
        return self._finalize_response or {"success": True, "status": "ok"}

    def evolve(self, **kwargs):
        self.evolve_calls.append(kwargs)
        if self._evolve_error:
            raise self._evolve_error
        return self._evolve_response or {"success": True, "tasks_processed": 1}

    def close(self):
        self.closed = True


def _config(tmp_path: Path, *, enabled=True) -> tuple[MemoryConfigService, Settings]:
    s = Settings(
        dashscope_api_key="sk-embed",
        embedding_base_url="https://dashscope.example/v1",
        embedding_model="text-embedding-v4",
        embedding_dimensions=1024,
        deepseek_api_key="sk-llm",
    )
    model_config = ModelConfigService(
        FileJsonConfigRepository(tmp_path / "model_config.json"), s
    )
    config = MemoryConfigService(
        FileJsonConfigRepository(tmp_path / "memory_config.json"), model_config, s
    )
    config.set_enabled(enabled)
    return config, s


def _service(tmp_path, client, *, enabled=True):
    config, s = _config(tmp_path, enabled=enabled)
    service = MemoryService(
        config, s, ModelConfigService(
            FileJsonConfigRepository(tmp_path / "model_config.json"), s),
        client_factory=lambda: client,
    )
    service.warm()
    _wait_ready(service)
    return service, config


def _wait_ready(service, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if service.status()["state"] == "ready":
            return
        time.sleep(0.01)
    raise AssertionError(f"memory service not ready: {service.status()}")


# ── 落点 ────────────────────────────────────────────────────────────


def test_memory_root_is_app_data_mem(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config, "APP_DATA_DIR", tmp_path / ".AiTester")

    assert memory_paths.memory_root() == tmp_path / ".AiTester" / "mem"
    assert memory_paths.memory_data_dir() == tmp_path / ".AiTester" / "mem" / "data"
    for name, path in memory_paths.memory_db_paths().items():
        assert Path(path).is_relative_to(tmp_path / ".AiTester" / "mem"), name


def test_memory_store_never_touches_project_space(tmp_path, monkeypatch):
    """回归锁：记忆库只落 ~/.AiTester/mem，项目 .AiTester 下不得出现任何记忆文件。"""
    monkeypatch.setattr(app_config, "APP_DATA_DIR", tmp_path / "home" / ".AiTester")
    project = tmp_path / "project"
    project.mkdir()

    client = FakeClient(response={"memories": {"normal": [
        {"content": "项目用 pytest", "score": 0.9, "layer": "L2_FACT"},
    ]}})
    service, _ = _service(tmp_path, client)
    service.recall("用什么测试", agent_id="case_design", project_id="p1")
    service.remember(user_text="问", reply="答", agent_id="case_design",
                     project_id="p1", session_id="sess_1")
    service.shutdown()

    assert not (project / ".AiTester").exists()
    assert not list(project.rglob("*"))
    # 记忆库根在项目之外的应用级目录里
    assert not memory_paths.memory_root().is_relative_to(project)


# ── 召回 ────────────────────────────────────────────────────────────


def test_recall_returns_empty_when_not_warmed(tmp_path):
    config, s = _config(tmp_path)
    service = MemoryService(
        config, s, ModelConfigService(
            FileJsonConfigRepository(tmp_path / "model_config.json"), s),
        client_factory=lambda: pytest.fail("不应构造 client"),
    )

    assert service.recall("任意", agent_id="case_design") == ""
    assert service.status()["state"] == "idle"


def test_recall_returns_empty_when_disabled(tmp_path):
    config, s = _config(tmp_path, enabled=False)
    service = MemoryService(
        config, s, ModelConfigService(
            FileJsonConfigRepository(tmp_path / "model_config.json"), s),
        client_factory=lambda: pytest.fail("不应构造 client"),
    )
    service.warm()

    assert service.recall("任意", agent_id="case_design") == ""
    assert service.status()["state"] == "disabled"


def test_recall_passes_scoping_and_formats_block(tmp_path):
    client = FakeClient(response={"memories": {"normal": [
        {"content": "低分记忆", "score": 0.41, "layer": "L2_FACT"},
        {"content": "高分记忆", "score": 0.88, "layer": "L2_FACT"},
        {"content": "高分记忆", "score": 0.80, "layer": "L2_FACT"},   # 重复正文
    ]}})
    service, _ = _service(tmp_path, client)

    block = service.recall("问", agent_id="case_design", project_id="p1", limit=2)

    assert block.startswith(RECALL_HEADER)
    # 去重发生在截断之前：重复的那个高分项被吃掉名额前就丢掉了，
    # 所以第 2 条是下一个不同的正文（低分记忆），而不是重复项
    assert block.count("高分记忆") == 1
    assert "低分记忆" in block
    assert block.index("高分记忆") < block.index("低分记忆")
    call = client.search_calls[0]
    assert call["user_ids"] == ["local"]
    assert call["agent_ids"] == ["case_design"]
    assert call["workspace_id"] == "p1"
    assert call["search_mode"] == "default"


def test_recall_swallows_client_errors(tmp_path):
    service, _ = _service(tmp_path, FakeClient(error=RuntimeError("boom")))

    assert service.recall("问", agent_id="case_design") == ""
    assert service.status()["state"] == "ready"


def test_format_recall_block_empty_inputs():
    assert format_recall_block([]) == ""
    assert format_recall_block([{"content": "  "}]) == ""


# ── 写入 ────────────────────────────────────────────────────────────


def test_remember_enqueues_off_the_caller_thread(tmp_path):
    client = FakeClient(add_delay=0.3)
    service, _ = _service(tmp_path, client)

    started = time.perf_counter()
    service.remember(user_text="问", reply="答", agent_id="case_design",
                     project_id="p1", session_id="sess_1")
    elapsed = time.perf_counter() - started

    assert elapsed < 0.2      # 立即返回：抽取在后台线程
    deadline = time.time() + 5
    while time.time() < deadline and not client.add_calls:
        time.sleep(0.01)
    assert client.add_calls, "后台写入未执行"
    service.shutdown()


def test_remember_payload_carries_scope(tmp_path):
    client = FakeClient()
    service, _ = _service(tmp_path, client)

    service.remember(user_text="问", reply="答", agent_id="case_design",
                     project_id="p1", session_id="sess_1")
    deadline = time.time() + 5
    while time.time() < deadline and not client.add_calls:
        time.sleep(0.01)
    service.shutdown()

    call = client.add_calls[0]
    assert call["data"] == [
        {"role": "user", "content": "问"},
        {"role": "assistant", "content": "答"},
    ]
    assert call["user_id"] == "local"
    assert call["agent_id"] == "case_design"
    assert call["workspace_id"] == "p1"
    assert call["meta"] == {"project_id": "p1", "session_id": "sess_1"}


def test_remember_skips_when_write_disabled(tmp_path):
    client = FakeClient()
    service, config = _service(tmp_path, client)
    config.set_write_enabled(False)

    service.remember(user_text="问", reply="答", agent_id="case_design")
    time.sleep(0.1)

    assert client.add_calls == []
    service.shutdown()


def test_remember_swallows_add_errors(tmp_path):
    class BoomClient(FakeClient):
        def add(self, data, **kwargs):
            raise RuntimeError("boom")

    service, _ = _service(tmp_path, BoomClient())

    service.remember(user_text="问", reply="答", agent_id="case_design")
    service.shutdown()          # 不抛即通过


# ── 显式总结（L3） ──────────────────────────────────────────────────


def test_finalize_session_passes_identity_and_returns_done(tmp_path):
    client = FakeClient()
    service, _ = _service(tmp_path, client)

    result = service.finalize_session(agent_id="case_design", session_id="sess_1")
    service.shutdown()

    assert result == {
        "state": "done",
        "error": "",
        "result": {"success": True, "status": "ok"},
    }
    assert client.finalize_calls == [
        {"user_id": "local", "agent_id": "case_design", "session_id": "sess_1"}
    ]


def test_finalize_session_skipped_is_not_failure(tmp_path):
    client = FakeClient(
        finalize_response={"success": True, "status": "skipped", "reason": "no_raw_messages"}
    )
    service, _ = _service(tmp_path, client)

    result = service.finalize_session(agent_id="a", session_id="s")
    service.shutdown()

    assert result["state"] == "skipped"
    assert result["error"] == ""


def test_finalize_session_unsuccessful_response_is_failed(tmp_path):
    client = FakeClient(
        finalize_response={"success": False, "error_message": "finalize disabled"}
    )
    service, _ = _service(tmp_path, client)

    result = service.finalize_session(agent_id="a", session_id="s")
    service.shutdown()

    assert result["state"] == "failed"
    assert "finalize disabled" in result["error"]


def test_finalize_session_exception_is_failed(tmp_path):
    client = FakeClient(finalize_error=RuntimeError("boom"))
    service, _ = _service(tmp_path, client)

    result = service.finalize_session(agent_id="a", session_id="s")
    service.shutdown()

    assert result["state"] == "failed"
    assert "boom" in result["error"]


def test_finalize_session_not_ready_does_not_raise(tmp_path):
    config, s = _config(tmp_path)
    service = MemoryService(
        config, s, ModelConfigService(
            FileJsonConfigRepository(tmp_path / "model_config.json"), s),
        client_factory=lambda: pytest.fail("不应构造 client"),
    )

    result = service.finalize_session(agent_id="a", session_id="s")
    service.shutdown()

    assert result["state"] == "not_ready"
    assert result["result"] is None


def test_finalize_session_requires_session_id(tmp_path):
    client = FakeClient()
    service, _ = _service(tmp_path, client)

    result = service.finalize_session(agent_id="a", session_id="  ")

    assert result["state"] == "failed"
    assert "session_id" in result["error"]
    assert client.finalize_calls == []
    service.shutdown()


def test_finalize_session_runs_after_queued_writes(tmp_path):
    order: list[str] = []
    lock = threading.Lock()

    class Ordered(FakeClient):
        def add(self, data, **kwargs):
            time.sleep(0.1)
            with lock:
                order.append("add")
            return {"success": True}

        def finalize_session(self, **kwargs):
            with lock:
                order.append("finalize")
            return {"success": True}

    service, _ = _service(tmp_path, Ordered())
    service.remember(user_text="问", reply="答", agent_id="a", session_id="s")
    result = service.finalize_session(agent_id="a", session_id="s")
    service.shutdown()

    assert result["state"] == "done"
    assert order == ["add", "finalize"]


# ── 显式归纳（L6 Schema） ───────────────────────────────────────────


def test_summarize_schemas_passes_identity_and_returns_done(tmp_path):
    client = FakeClient()
    service, _ = _service(tmp_path, client)

    result = service.summarize_schemas(agent_id="case_design", max_batches=2)
    service.shutdown()

    assert result == {
        "state": "done",
        "error": "",
        "result": {"success": True, "tasks_processed": 1},
    }
    assert client.evolve_calls == [
        {"user_id": "local", "agent_id": "case_design", "max_batches": 2}
    ]


def test_summarize_schemas_requires_ultra_mode(tmp_path):
    client = FakeClient()
    service, config = _service(tmp_path, client)
    config.set_mode("pro")

    result = service.summarize_schemas(agent_id="case_design")
    service.shutdown()

    assert result["state"] == "not_ready"
    assert "ultra" in result["error"]
    assert client.evolve_calls == []


def test_summarize_schemas_unsuccessful_response_is_failed(tmp_path):
    client = FakeClient(
        evolve_response={"success": False, "error_message": "batch failed"}
    )
    service, _ = _service(tmp_path, client)

    result = service.summarize_schemas(agent_id="a")
    service.shutdown()

    assert result["state"] == "failed"
    assert "batch failed" in result["error"]


def test_summarize_schemas_exception_is_failed(tmp_path):
    client = FakeClient(evolve_error=RuntimeError("boom"))
    service, _ = _service(tmp_path, client)

    result = service.summarize_schemas(agent_id="a")
    service.shutdown()

    assert result["state"] == "failed"
    assert "boom" in result["error"]


def test_summarize_schemas_not_ready_does_not_raise(tmp_path):
    config, s = _config(tmp_path)
    service = MemoryService(
        config, s, ModelConfigService(
            FileJsonConfigRepository(tmp_path / "model_config.json"), s),
        client_factory=lambda: pytest.fail("不应构造 client"),
    )

    result = service.summarize_schemas(agent_id="a")
    service.shutdown()

    assert result["state"] == "not_ready"
    assert result["result"] is None


def test_summarize_schemas_runs_after_queued_writes(tmp_path):
    order: list[str] = []
    lock = threading.Lock()

    class Ordered(FakeClient):
        def add(self, data, **kwargs):
            time.sleep(0.1)
            with lock:
                order.append("add")
            return {"success": True}

        def evolve(self, **kwargs):
            with lock:
                order.append("evolve")
            return {"success": True}

    service, _ = _service(tmp_path, Ordered())
    service.remember(user_text="问", reply="答", agent_id="a", session_id="s")
    result = service.summarize_schemas(agent_id="a")
    service.shutdown()

    assert result["state"] == "done"
    assert order == ["add", "evolve"]


# ── 生命周期 ────────────────────────────────────────────────────────


def test_warm_failure_marks_state_failed(tmp_path):
    config, s = _config(tmp_path)

    def boom():
        raise RuntimeError("kuzu missing")

    service = MemoryService(
        config, s, ModelConfigService(
            FileJsonConfigRepository(tmp_path / "model_config.json"), s),
        client_factory=boom,
    )
    service.warm()
    deadline = time.time() + 5
    while time.time() < deadline and service.status()["state"] == "starting":
        time.sleep(0.01)

    status = service.status()
    assert status["state"] == "failed"
    assert "kuzu missing" in status["error"]


def test_close_and_reload(tmp_path):
    first = FakeClient()
    service, _ = _service(tmp_path, first)

    service.reload()
    _wait_ready(service)

    assert first.closed is True

    service.close()
    assert service.status()["state"] == "ready"   # close 不改状态，只是释放 client
    service.shutdown()


def test_status_reports_root_and_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config, "APP_DATA_DIR", tmp_path / ".AiTester")
    service, config = _service(tmp_path, FakeClient())
    config.set_recall(limit=9)

    status = service.status()
    assert status["root"] == str(tmp_path / ".AiTester" / "mem")
    assert status["mode"] == "ultra"
    assert config.recall_limit == 9


def test_writer_thread_is_serialized(tmp_path):
    """单线程写入器：并发提交按序执行，不会交叉。"""
    order: list[int] = []
    lock = threading.Lock()

    class Ordered(FakeClient):
        def add(self, data, **kwargs):
            with lock:
                order.append(int(data[0]["content"]))
            return {"success": True}

    service, _ = _service(tmp_path, Ordered())
    for i in range(5):
        service.remember(user_text=str(i), reply="答", agent_id="a")
    service.shutdown()

    assert order == [0, 1, 2, 3, 4]


# ── 构造 client 的落点与维度（不真建 client：拦在 import 处断言入参） ──────────


def test_close_during_warm_discards_the_inflight_client(tmp_path):
    """预热在途时 close()：迟到的 client 必须自己关掉，绝不能挂到一个已关闭的服务上。"""
    built = FakeClient()
    started = threading.Event()

    def slow_factory():
        started.set()
        time.sleep(0.15)
        return built

    config, s = _config(tmp_path)
    service = MemoryService(
        config, s, ModelConfigService(
            FileJsonConfigRepository(tmp_path / "model_config.json"), s),
        client_factory=slow_factory,
    )
    service.warm()
    assert started.wait(5)

    service.close()                     # 构造还没回来就关掉
    time.sleep(0.4)                     # 给迟到的线程足够时间跑完

    assert built.closed is True         # 迟到的 client 被销毁，而不是泄漏
    assert service.status()["state"] == "starting"   # 不会被迟到的线程改成 ready


def test_build_client_pins_paths_and_dims(tmp_path, monkeypatch):
    """构造 client 时：env 先落定、显式路径全在 mem 根下、维度与 embedder 一致。

    维度必须同时钉进 vector_store：collection 名由它派生（agent_memories_<dims>），
    只钉 embedder 会得到一个名字与实际向量不一致的集合。
    """
    monkeypatch.setattr(app_config, "APP_DATA_DIR", tmp_path / ".AiTester")
    config, s = _config(tmp_path)
    config.set_embedding(dimensions=768)
    captured: dict = {}

    class FakeHyConfig:
        @staticmethod
        def from_dict(payload):
            captured["payload"] = payload
            return payload

    class FakeHyClient:
        def __init__(self, *, config, mode):
            captured["mode"] = mode

    import hy_memory
    import hy_memory.config as hy_config_module

    monkeypatch.setattr(hy_memory, "HyMemoryClient", FakeHyClient)
    monkeypatch.setattr(hy_config_module, "MemoryConfig", FakeHyConfig)

    service = MemoryService(
        config, s, ModelConfigService(
            FileJsonConfigRepository(tmp_path / "model_config.json"), s)
    )
    service._build_client()      # 直接走真实现，只是把库换成假的

    payload = captured["payload"]
    mem_root = tmp_path / ".AiTester" / "mem"
    assert Path(payload["vector_store"]["persist_directory"]).is_relative_to(mem_root)
    assert Path(payload["graph_store"]["db_path"]).is_relative_to(mem_root)
    assert Path(payload["cache"]["db_path"]).is_relative_to(mem_root)
    assert Path(payload["history"]["db_path"]).is_relative_to(mem_root)
    assert Path(payload["coding"]["db_path"]).is_relative_to(mem_root)
    # 两个消费维度的后端都要拿到配置值，不能一个 1536 一个 768
    assert payload["embedder"]["embedding_dims"] == 768
    assert payload["vector_store"]["embedding_dims"] == 768
    assert payload["graph_store"]["embedding_dims"] == 768
    # 只解锁显式 finalize；写入链路仍不会自动产出 L3
    assert payload["recall"]["session_episode_enabled"] is True
    assert captured["mode"] == "ultra"
    # env 也在构造前落定（子配置构造期读它）
    import os

    assert os.environ["MEMORY_DATA_DIR"] == str(mem_root)
    assert os.environ["MEMORY_EMBEDDING_DIMS"] == "768"
