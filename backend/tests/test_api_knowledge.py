"""知识库层：嵌入配置、令牌交换与安全契约。"""

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from aitester.config import Settings
from aitester.knowledge import client as knowledge_client
from aitester.main import create_app

_TEST_SECRET = "em_test_only_secret"


def _client(tmp_path: Path, **setting_overrides) -> TestClient:
    values = {"weknora_publish_token": _TEST_SECRET, **setting_overrides}
    application = create_app(
        model_config_path=tmp_path / "model_config.json",
        capability_config_path=tmp_path / "capability_config.json",
        projects_path=tmp_path / "projects.json",
        memory_config_path=tmp_path / "memory_config.json",
        knowledge_config_path=tmp_path / "knowledge_config.json",
        settings=Settings(_env_file=None, **values),
    )
    return TestClient(application)


def _mock_upstream(monkeypatch: pytest.MonkeyPatch, *, response=None, error=None) -> list[dict]:
    calls: list[dict] = []

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            calls.append({"client_kwargs": kwargs})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, headers):
            calls[-1].update(url=url, headers=headers)
            if error is not None:
                raise error
            return response

    monkeypatch.setattr(knowledge_client.httpx, "AsyncClient", FakeAsyncClient)
    return calls


def _response(status_code: int = 200, **kwargs) -> httpx.Response:
    return httpx.Response(status_code, **kwargs)


def test_embed_config_returns_public_settings_without_secret(tmp_path) -> None:
    resp = _client(
        tmp_path,
        weknora_base_url="https://kb.example.com/",
        weknora_channel_id="channel-1",
    ).get("/api/kb/embed-config")

    assert resp.status_code == 200
    assert resp.json() == {"baseUrl": "https://kb.example.com", "channelId": "channel-1"}
    assert resp.headers["Cache-Control"] == "no-store"
    assert _TEST_SECRET not in resp.text


def test_embed_config_requires_service_url_and_channel(tmp_path) -> None:
    resp = _client(tmp_path, weknora_base_url="").get("/api/kb/embed-config")

    assert resp.status_code == 503
    assert resp.headers["Cache-Control"] == "no-store"


def test_embed_token_success_and_fixed_upstream_contract(tmp_path, monkeypatch) -> None:
    calls = _mock_upstream(
        monkeypatch,
        response=_response(json={"data": {"session_token": "ems_short", "expires_in": 1800}}),
    )

    resp = _client(tmp_path).get("/api/kb/embed-token")

    assert resp.status_code == 200
    assert resp.json() == {"token": "ems_short", "expiresIn": 1800}
    assert resp.headers["Cache-Control"] == "no-store"
    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == (
        "http://localhost/api/v1/embed/bcf00efd-4b68-41ab-9de8-2222becc246b/exchange"
    )
    assert call["headers"] == {
        "Authorization": f"Embed {_TEST_SECRET}",
        "Origin": "http://localhost:5173",
        "Accept": "application/json",
    }
    assert call["client_kwargs"]["follow_redirects"] is False
    assert call["client_kwargs"]["timeout"] == 5.0
    assert _TEST_SECRET not in resp.text


def test_embed_token_uses_configured_base_url(tmp_path, monkeypatch) -> None:
    calls = _mock_upstream(
        monkeypatch,
        response=_response(json={"data": {"session_token": "ems_short", "expires_in": 1800}}),
    )

    resp = _client(
        tmp_path,
        weknora_base_url="https://kb.example.com/",
        weknora_channel_id="channel-1",
    ).get("/api/kb/embed-token")

    assert resp.status_code == 200
    assert calls[0]["url"] == "https://kb.example.com/api/v1/embed/channel-1/exchange"


@pytest.mark.parametrize(
    ("headers", "overrides", "expected_status"),
    [
        ({"Sec-Fetch-Site": "cross-site"}, {}, 403),
        ({}, {"weknora_publish_token": ""}, 503),
        ({}, {"weknora_channel_id": ""}, 503),
    ],
)
def test_embed_token_rejects_before_outbound_request(
    tmp_path, monkeypatch, headers, overrides, expected_status
) -> None:
    calls = _mock_upstream(monkeypatch)

    resp = _client(tmp_path, **overrides).get("/api/kb/embed-token", headers=headers)

    assert resp.status_code == expected_status
    assert resp.headers["Cache-Control"] == "no-store"
    assert calls == []


@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (httpx.TimeoutException("timeout"), 504),
        (httpx.ConnectError("connection failed"), 502),
    ],
)
def test_embed_token_maps_transport_errors(tmp_path, monkeypatch, error, expected_status) -> None:
    _mock_upstream(monkeypatch, error=error)

    resp = _client(tmp_path).get("/api/kb/embed-token")

    assert resp.status_code == expected_status
    assert _TEST_SECRET not in resp.text


@pytest.mark.parametrize(
    ("upstream", "expected_status"),
    [
        (_response(429, json={"error": "limited"}), 429),
        (_response(403, text="upstream secret detail"), 502),
        (_response(302, headers={"Location": "https://elsewhere.example"}), 502),
        (_response(200, text="not-json"), 502),
        (_response(200, json={"data": {"session_token": "em_long", "expires_in": 1800}}), 502),
        (_response(200, json={"data": {"session_token": "ems_short", "expires_in": 0}}), 502),
    ],
)
def test_embed_token_sanitizes_upstream_failures(
    tmp_path, monkeypatch, caplog, upstream, expected_status
) -> None:
    calls = _mock_upstream(monkeypatch, response=upstream)

    resp = _client(tmp_path).get("/api/kb/embed-token")

    assert resp.status_code == expected_status
    assert "upstream secret detail" not in resp.text
    assert _TEST_SECRET not in resp.text
    assert _TEST_SECRET not in caplog.text
    assert len(calls) == 1


# ── 设置页配置接口 ────────────────────────────────────────────────


def test_config_view_masks_token_and_never_returns_secret(tmp_path) -> None:
    resp = _client(
        tmp_path,
        weknora_base_url="https://kb.example.com/",
        weknora_channel_id="channel-1",
        weknora_host_origin="http://localhost:5173/",
    ).get("/api/kb/config")

    assert resp.status_code == 200
    body = resp.json()
    assert body["base_url"] == "https://kb.example.com"
    assert body["channel_id"] == "channel-1"
    assert body["host_origin"] == "http://localhost:5173"
    assert body["has_token"] is True
    assert body["token_masked"] == "em_t…cret"
    assert resp.headers["Cache-Control"] == "no-store"
    assert _TEST_SECRET not in resp.text


def test_config_seeds_from_settings_without_creating_file(tmp_path) -> None:
    _client(tmp_path).get("/api/kb/config")

    # 缺文件时种子只在内存里：测试/首次启动不得在真实家目录留下空密钥配置
    assert not (tmp_path / "knowledge_config.json").exists()


def test_config_update_applies_immediately_and_keeps_token(tmp_path, monkeypatch) -> None:
    calls = _mock_upstream(
        monkeypatch,
        response=_response(json={"data": {"session_token": "ems_short", "expires_in": 1800}}),
    )
    client = _client(tmp_path)

    saved = client.put(
        "/api/kb/config",
        json={
            "base_url": "https://kb.new.example/",
            "channel_id": "channel-2",
            "host_origin": "http://127.0.0.1:5173/",
            "publish_token": "",
        },
    )
    assert saved.status_code == 200
    assert saved.json()["base_url"] == "https://kb.new.example"
    assert saved.json()["has_token"] is True  # 空串 = 保留旧密钥

    config = client.get("/api/kb/embed-config")
    assert config.json() == {"baseUrl": "https://kb.new.example", "channelId": "channel-2"}

    token = client.get("/api/kb/embed-token")
    assert token.status_code == 200
    assert calls[0]["url"] == "https://kb.new.example/api/v1/embed/channel-2/exchange"
    assert calls[0]["headers"]["Authorization"] == f"Embed {_TEST_SECRET}"
    assert calls[0]["headers"]["Origin"] == "http://127.0.0.1:5173"


def test_config_update_replaces_token_without_restart(tmp_path, monkeypatch) -> None:
    calls = _mock_upstream(
        monkeypatch,
        response=_response(json={"data": {"session_token": "ems_short", "expires_in": 1800}}),
    )
    client = _client(tmp_path)

    resp = client.put("/api/kb/config", json={"publish_token": "em_new_secret"})
    assert resp.status_code == 200
    assert resp.json()["has_token"] is True
    assert "em_new_secret" not in resp.text

    assert client.get("/api/kb/embed-token").status_code == 200
    assert calls[0]["headers"]["Authorization"] == "Embed em_new_secret"


def test_config_persists_beyond_settings_seed(tmp_path) -> None:
    _client(tmp_path).put(
        "/api/kb/config",
        json={"base_url": "https://kb.saved.example", "channel_id": "saved-channel"},
    )
    assert (tmp_path / "knowledge_config.json").exists()

    # 用另一份 Settings 重新装配：磁盘配置优先，种子不再覆盖
    resp = _client(tmp_path, weknora_base_url="http://seed.example").get("/api/kb/config")

    assert resp.json()["base_url"] == "https://kb.saved.example"
    assert resp.json()["channel_id"] == "saved-channel"


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"base_url": "kb.example.com"}, "服务地址"),
        ({"base_url": "ftp://kb.example.com"}, "服务地址"),
        ({"host_origin": "http://localhost:5173/app"}, "Origin"),
        ({"channel_id": "bad/channel"}, "渠道 ID"),
    ],
)
def test_config_rejects_invalid_values(tmp_path, body, field) -> None:
    resp = _client(tmp_path).put("/api/kb/config", json=body)

    assert resp.status_code == 400
    assert field in resp.json()["detail"]
    assert not (tmp_path / "knowledge_config.json").exists()

