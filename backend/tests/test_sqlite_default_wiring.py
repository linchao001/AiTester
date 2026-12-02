"""main.py 装配基线 + 一期默认引擎（SQLite）接线。

- 有路径覆盖：空 DSN → JSON 引擎，服务拿到的就是 bundle 里的端口对象；
- 无路径覆盖：空 DSN → SQLite platform.db；显式 json:// 永远胜出；
- 存量 JSON 在默认引擎首次装配时幂等导入 platform.db。
"""
import json
from pathlib import Path

import aitester.config as config_module
import pytest
from fastapi.testclient import TestClient

from aitester.config import Settings
from aitester.main import create_app
from aitester.services.device_probe import ProbeResult
from aitester.storage import FileJsonConfigRepository


class _NoopProbe:
    """测试桩：避免创建设备时真去探测 10.0.0.8 拖慢测试。"""

    async def probe(self, host: str, port: int, user: str, password: str) -> ProbeResult:
        return ProbeResult(False, reason="测试桩不探测")


def test_create_app_wires_services_from_json_bundle(tmp_path: Path, monkeypatch):
    root = tmp_path / ".AiTester"
    monkeypatch.setattr(config_module, "APP_DATA_DIR", root)
    app = create_app(
        model_config_path=tmp_path / "m.json",
        projects_path=tmp_path / "projects.json",
        devices_path=tmp_path / "devices.json",
        deploy_dir=tmp_path / "deploy",
        test_projects_path=tmp_path / "tp.json",
        test_runs_dir=tmp_path / "runs",
    )
    storage = app.state.storage
    assert storage.engine == "json-files"
    assert isinstance(storage.model_config, FileJsonConfigRepository)
    assert storage.model_config._path == tmp_path / "m.json"                    # 覆盖位生效
    assert storage.capability_config._path == root / "capability_config.json"   # 未覆盖 → root 默认
    assert app.state.deploy_service._repo is storage.deploy_records
    assert app.state.deploy_service._logs is storage.deploy_logs
    assert app.state.test_runs._repo is storage.test_run_records
    assert app.state.test_runs._logs is storage.test_run_logs


def test_empty_dsn_without_overrides_uses_sqlite(tmp_path, monkeypatch):
    """一期默认：空 DSN + 无路径覆盖 → SQLite platform.db，且跨 app 实例持久。"""
    monkeypatch.setattr(config_module, "APP_DATA_DIR", tmp_path)
    app = create_app(settings=Settings(_env_file=None))
    app.state.device_probe = _NoopProbe()
    resp = TestClient(app).post(
        "/api/devices", json={"name": "设备A", "kind": "M50", "addr": "10.0.0.8"}
    )
    assert resp.status_code == 201, resp.text
    assert (tmp_path / "platform.db").exists()
    assert not (tmp_path / "devices.json").exists()      # 默认不再写 JSON

    app2 = create_app(settings=Settings(_env_file=None))  # 新 bundle、新连接
    app2.state.device_probe = _NoopProbe()
    names = [d["name"] for d in TestClient(app2).get("/api/devices").json()["devices"]]
    assert names == ["设备A"]                              # 数据确实在库里


def test_explicit_json_dsn_wins_over_default(tmp_path, monkeypatch):
    """显式 json:// 永远胜出：兼容回退路径有测试钉住。"""
    monkeypatch.setattr(config_module, "APP_DATA_DIR", tmp_path)
    app = create_app(settings=Settings(_env_file=None, storage_dsn="json://"))
    app.state.device_probe = _NoopProbe()
    resp = TestClient(app).post(
        "/api/devices", json={"name": "设备B", "kind": "M50", "addr": "10.0.0.8"}
    )
    assert resp.status_code == 201, resp.text
    assert (tmp_path / "devices.json").exists()
    assert not (tmp_path / "platform.db").exists()


def test_json_stock_migrates_into_default_sqlite(tmp_path, monkeypatch):
    """存量 JSON 在默认引擎首次装配时幂等导入 platform.db。"""
    monkeypatch.setattr(config_module, "APP_DATA_DIR", tmp_path)
    (tmp_path / "devices.json").write_text(json.dumps(
        {"version": 1, "devices": [
            {"id": "dev_old", "name": "旧设备", "kind": "M50",
             "addr": "10.0.0.8", "updated": "2026-11-30 09:00"}]},
        ensure_ascii=False), encoding="utf-8")

    app = create_app(settings=Settings(_env_file=None))
    app.state.device_probe = _NoopProbe()
    names = [d["name"] for d in TestClient(app).get("/api/devices").json()["devices"]]
    assert names == ["旧设备"]
    assert (tmp_path / "platform.db").exists()