"""MariaDB 全链路接线：create_app(STORAGE_DSN=mariadb://) → API 写 → 库里有行 →
新 app 实例（新 bundle、新连接）从库里读回。AITESTER_MARIADB_DSN 门控
（须指向一次性测试库，测试开头清空文档表）。"""
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_DSN = os.environ.get("AITESTER_MARIADB_DSN", "")
pytestmark = pytest.mark.skipif(
    not _DSN, reason="未设置 AITESTER_MARIADB_DSN（须指向一次性测试库）"
)

from aitester import config as config_module
from aitester.config import Settings
from aitester.main import create_app
from aitester.services.device_probe import ProbeResult


class _NoopProbe:
    async def probe(self, host: str, port: int, user: str, password: str) -> ProbeResult:
        return ProbeResult(False, reason="测试桩不探测")


def test_full_stack_writes_and_reads_mariadb(tmp_path: Path, monkeypatch):
    # 家目录改道 tmp_path：迁移源（无 JSON 存量，不导入）与记忆层都不碰真实 ~/.AiTester
    monkeypatch.setattr(config_module, "APP_DATA_DIR", tmp_path)

    from aitester.storage.engines.mariadb.connection import MariadbConn, parse_dsn
    conn = MariadbConn(parse_dsn(_DSN))
    conn.execute("DELETE FROM app_config", ())
    conn.execute("DELETE FROM logs", ())
    conn.close()

    app = create_app(settings=Settings(_env_file=None, storage_dsn=_DSN))
    app.state.device_probe = _NoopProbe()
    resp = TestClient(app).post(
        "/api/devices", json={"name": "设备A", "kind": "M50", "addr": "10.0.0.8"})
    assert resp.status_code == 201, resp.text
    assert not (tmp_path / "devices.json").exists()      # 不走 JSON 引擎

    # 直查数据库：文档行确实落库（绕过端口断言，钉住物理落点）
    conn = MariadbConn(parse_dsn(_DSN))
    row = conn.execute(
        "SELECT doc FROM app_config WHERE namespace = 'devices'", ()).fetchone()
    conn.close()
    assert [d["name"] for d in json.loads(row[0])["devices"]] == ["设备A"]

    # 新 app 实例：数据从库里读回
    app2 = create_app(settings=Settings(_env_file=None, storage_dsn=_DSN))
    app2.state.device_probe = _NoopProbe()
    names = [d["name"] for d in TestClient(app2).get("/api/devices").json()["devices"]]
    assert names == ["设备A"]