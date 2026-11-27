"""/api/memory：视图、各字段更新、错误映射与重建。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aitester.config import Settings
from aitester.main import create_app


def _client(tmp_path: Path, *, dashscope_api_key: str = "sk-embed") -> TestClient:
    application = create_app(
        model_config_path=tmp_path / "model_config.json",
        capability_config_path=tmp_path / "capability_config.json",
        projects_path=tmp_path / "projects.json",
        memory_config_path=tmp_path / "memory_config.json",
        settings=Settings(_env_file=None, dashscope_api_key=dashscope_api_key),
    )
    return TestClient(application)


def test_get_memory_view_shape(tmp_path):
    with _client(tmp_path) as client:
        resp = client.get("/api/memory")

    assert resp.status_code == 200
    body = resp.json()
    assert body["enabled"] is False
    assert body["mode"] == "ultra"
    assert set(body["mode_notes"]) == {"lite", "pro", "ultra"}
    assert body["embedding"]["model"] == "text-embedding-v4"
    assert body["recall"] == {"limit": 6, "min_score": 0.4}
    # 默认关闭 → 运行态就是 disabled，且绝不暴露明文 Key
    assert body["runtime"]["state"] == "disabled"
    assert body["runtime"]["root"].endswith("mem")
    assert "sk-embed" not in resp.text


def test_enable_and_disable(tmp_path):
    with _client(tmp_path) as client:
        assert client.put("/api/memory/enabled", json={"enabled": True}).status_code == 200
        assert client.get("/api/memory").json()["enabled"] is True

        resp = client.put("/api/memory/enabled", json={"enabled": False})
        assert resp.status_code == 200
        assert resp.json()["enabled"] is False
        assert resp.json()["runtime"]["state"] == "disabled"


def test_enable_without_embedding_key_is_400(tmp_path):
    with _client(tmp_path, dashscope_api_key="") as client:
        resp = client.put("/api/memory/enabled", json={"enabled": True})

    assert resp.status_code == 400
    assert "Embedding" in resp.json()["detail"]


def test_mode_update_and_validation(tmp_path):
    with _client(tmp_path) as client:
        ok = client.put("/api/memory/mode", json={"mode": "pro"})
        assert ok.status_code == 200
        assert ok.json()["mode"] == "pro"

        bad = client.put("/api/memory/mode", json={"mode": "turbo"})
        assert bad.status_code == 400
        assert "lite" in bad.json()["detail"]


def test_recall_and_write_updates(tmp_path):
    with _client(tmp_path) as client:
        resp = client.put("/api/memory/recall", json={"limit": 11, "min_score": 0.6})
        assert resp.status_code == 200
        assert resp.json()["recall"] == {"limit": 11, "min_score": 0.6}

        resp = client.put("/api/memory/write", json={"enabled": False})
        assert resp.status_code == 200
        assert resp.json()["write"] == {"enabled": False}


def test_embedding_update_keeps_key_when_blank(tmp_path):
    with _client(tmp_path) as client:
        client.put("/api/memory/embedding", json={"api_key": "sk-secret-key"})
        # 空串 = 不改（前端不持有明文）
        resp = client.put("/api/memory/embedding", json={"api_key": "", "model": "text-embedding-v3"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["embedding"]["model"] == "text-embedding-v3"
    assert body["embedding"]["has_key"] is True


def test_embedding_dimension_bounds(tmp_path):
    with _client(tmp_path) as client:
        resp = client.put("/api/memory/embedding", json={"dimensions": 10})

    assert resp.status_code == 400
    assert "维度" in resp.json()["detail"]


def test_reload_endpoint(tmp_path):
    with _client(tmp_path) as client:
        resp = client.post("/api/memory/reload")

    assert resp.status_code == 200
    assert "runtime" in resp.json()


def test_unknown_model_uid_is_400(tmp_path):
    with _client(tmp_path) as client:
        resp = client.put("/api/memory/llm", json={"uid": "deepseek/nope"})

    assert resp.status_code == 400


def test_config_persists_between_apps(tmp_path):
    with _client(tmp_path) as client:
        client.put("/api/memory/recall", json={"limit": 15})

    with _client(tmp_path) as client:
        assert client.get("/api/memory").json()["recall"]["limit"] == 15


@pytest.mark.parametrize("field", ["enabled", "mode", "llm", "embedding", "recall", "write", "runtime"])
def test_view_has_all_sections(tmp_path, field):
    with _client(tmp_path) as client:
        assert field in client.get("/api/memory").json()
