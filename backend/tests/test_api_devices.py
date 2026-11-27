import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aitester.config import Settings
from aitester.main import create_app
from aitester.services.device_probe import ProbeResult, SshDeviceProbe, host_of


class _FakeProbe:
    """按 ``host:port`` 钉死结果：只有登记在 connected 里的目标才认证成功。"""

    def __init__(self, connected: set[str] | None = None) -> None:
        self.connected = connected or set()

    async def probe(self, host: str, port: int, user: str, password: str) -> ProbeResult:
        if not user or not password:
            return ProbeResult(False, reason="未配置 SSH 账号，请在设备编辑里补全")
        if f"{host}:{port}" in self.connected:
            return ProbeResult(True, latency_ms=12)
        return ProbeResult(False, reason="SSH 认证失败（用户名或密码错误）")


def _app(tmp_path: Path):
    application = create_app(
        model_config_path=tmp_path / "m.json",
        capability_config_path=tmp_path / "c.json",
        projects_path=tmp_path / "projects.json",
        devices_path=tmp_path / "devices.json",
        settings=Settings(_env_file=None),
    )
    application.state.device_probe = _FakeProbe({"10.0.0.8:22"})
    return application


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    return TestClient(_app(tmp_path))


def _body(**over):
    payload = {
        "name": "Android-Pixel7",
        "kind": "M50",
        "addr": "10.0.0.8",
    }
    payload.update(over)
    return payload


def test_list_is_empty_by_default(client):
    resp = client.get("/api/devices")
    assert resp.status_code == 200
    assert resp.json() == {"devices": []}


def test_create_persists_and_reports_live_status(client, tmp_path):
    resp = client.post("/api/devices", json=_body())
    assert resp.status_code == 201, resp.text
    d = resp.json()
    assert d["id"].startswith("dev_")
    assert d["connected"] is True and d["latency_ms"] == 12
    assert set(d) == {"id", "name", "kind", "addr", "connected", "latency_ms", "probe_reason", "updated"}
    stored = json.loads((tmp_path / "devices.json").read_text(encoding="utf-8"))
    assert set(stored["devices"][0]) == {"id", "name", "kind", "addr", "updated"}

    listed = client.get("/api/devices").json()["devices"]
    assert len(listed) == 1 and listed[0]["connected"] is True


def test_disconnected_device_keeps_record_and_reports_reason(client):
    client.post("/api/devices", json=_body(addr="10.0.0.9"))
    row = client.get("/api/devices").json()["devices"][0]
    assert row["connected"] is False and row["latency_ms"] is None
    assert row["probe_reason"] == "SSH 认证失败（用户名或密码错误）"
    assert row["addr"] == "10.0.0.9"


def test_addr_normalizes_scheme_and_trailing_slash(client):
    d = client.post("/api/devices", json=_body(addr="http://10.0.0.8/")).json()
    assert d["addr"] == "10.0.0.8" and d["connected"] is True


def test_validation_maps_to_400_with_chinese_detail(client):
    for bad, word in [
        (_body(name="  "), "设备名称"),
        (_body(kind=""), "设备类型"),
        (_body(kind="M60"), "设备类型"),
        (_body(addr=""), "设备地址"),
        (_body(addr="bad host"), "格式不正确"),
    ]:
        resp = client.post("/api/devices", json=bad)
        assert resp.status_code == 400, resp.text
        assert word in resp.json()["detail"]


def test_duplicate_name_rejected(client):
    assert client.post("/api/devices", json=_body()).status_code == 201
    dup = client.post("/api/devices", json=_body(addr="10.0.0.9"))
    assert dup.status_code == 400 and "同名设备" in dup.json()["detail"]


def test_update_and_unknown_id(client):
    did = client.post("/api/devices", json=_body()).json()["id"]
    ok = client.put(f"/api/devices/{did}", json=_body(name="Pixel-改", addr="10.0.0.9"))
    assert ok.status_code == 200
    assert ok.json()["name"] == "Pixel-改" and ok.json()["connected"] is False
    ghost = client.put("/api/devices/dev_deadbeef", json=_body())
    assert ghost.status_code == 404 and "未知设备" in ghost.json()["detail"]


def test_delete_204_then_404(client, tmp_path):
    did = client.post("/api/devices", json=_body()).json()["id"]
    assert client.delete(f"/api/devices/{did}").status_code == 204
    assert client.delete(f"/api/devices/{did}").status_code == 404
    assert json.loads((tmp_path / "devices.json").read_text(encoding="utf-8"))["devices"] == []


def test_kind_enum_accepts_supported_values(client):
    for kind in ("M50", "1684"):
        resp = client.post("/api/devices", json=_body(name=f"设备-{kind}", kind=kind))
        assert resp.status_code == 201, resp.text
        assert resp.json()["kind"] == kind


def test_malformed_device_items_self_heal_on_read(tmp_path):
    (tmp_path / "devices.json").write_text(
        json.dumps({"version": 1, "devices": [
            {"id": "evil", "name": "坏地址", "kind": "M50", "addr": "bad host"},
            {"id": "dev_aaaaaaaa", "name": "老设备", "kind": "旧类型", "addr": "10.0.0.9",
             "updated": "2026-11-19 10:00"},
        ]}, ensure_ascii=False),
        encoding="utf-8")
    rows = TestClient(_app(tmp_path)).get("/api/devices").json()["devices"]
    assert [r["name"] for r in rows] == ["老设备"]
    row = rows[0]
    assert row["id"] == "dev_aaaaaaaa" and row["kind"] == "M50"
    assert row["connected"] is False
    assert row["probe_reason"] == "SSH 认证失败（用户名或密码错误）"


def test_probe_exception_degrades_to_disconnected(tmp_path):
    """探测实现抛异常时列表照常返回，单台折成未连接，不能整体 500。"""
    application = _app(tmp_path)
    c = TestClient(application)
    assert c.post("/api/devices", json=_body()).status_code == 201

    class _Boom:
        async def probe(self, host, port, user, password):
            raise RuntimeError("boom")

    application.state.device_probe = _Boom()
    resp = c.get("/api/devices")
    assert resp.status_code == 200
    assert resp.json()["devices"][0]["connected"] is False
    assert resp.json()["devices"][0]["probe_reason"]


def test_host_of_strips_port():
    assert host_of("10.0.0.8") == "10.0.0.8"
    assert host_of("10.0.0.8:8080") == "10.0.0.8"
    assert host_of("[::1]:9100") == "::1"


def test_ssh_probe_without_credentials_reports_reason():
    result = asyncio.run(SshDeviceProbe(timeout=0.5).probe("10.0.0.8", 22, "", ""))
    assert result.connected is False and "缺少默认 SSH 账号" in result.reason


def test_ssh_probe_unreachable_reports_reason():
    result = asyncio.run(SshDeviceProbe(timeout=0.5).probe("127.0.0.1", 1, "sky", "sky"))
    assert result.connected is False and result.reason
