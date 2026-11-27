import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aitester.config import Settings
from aitester.main import create_app
from aitester.services.deploy import (
    DeployError,
    DeployService,
    archive_stem,
    package_filename,
    validate_package_url,
)
from aitester.services.device_probe import ProbeResult

PKG_URL = "https://pkgs.qifeng.ai/zhb/install_2.1.1.tar"


class _FakeProbe:
    async def probe(self, host, port, user, password):
        return ProbeResult(True, latency_ms=5)


def _app(tmp_path: Path):
    application = create_app(
        model_config_path=tmp_path / "m.json",
        capability_config_path=tmp_path / "c.json",
        projects_path=tmp_path / "projects.json",
        devices_path=tmp_path / "devices.json",
        settings=Settings(_env_file=None),
    )
    application.state.device_probe = _FakeProbe()
    return application


def _client_with_executor(tmp_path: Path, executor):
    application = _app(tmp_path)
    application.state.deploy_service = DeployService(
        application.state.device_config, executor=executor
    )
    return TestClient(application)


def _device(c: TestClient, name="设备A", addr="10.0.0.8", kind="M50"):
    resp = c.post("/api/devices", json={"name": name, "kind": kind, "addr": addr})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _fast_ok(service: DeployService):
    def run(task, device):
        service._append(task, "[1/5] 连接成功\n")
        time.sleep(0.05)
        service._append(task, "[5/5] 安装完成\n")
    return run


def _wait_done(c: TestClient, task_id: str, timeout: float = 3.0):
    offset = 0
    log = ""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = c.get(f"/api/deploy/tasks/{task_id}", params={"offset": offset})
        assert resp.status_code == 200, resp.text
        d = resp.json()
        log += d["log"]
        offset = d["next_offset"]
        if d["status"] != "running":
            return d, log
        time.sleep(0.05)
    raise AssertionError("部署任务未在超时内结束")


def test_start_requires_devices_and_valid_url(tmp_path):
    c = _client_with_executor(tmp_path, lambda task, device: None)
    assert c.post("/api/deploy/tasks", json={"device_ids": [], "package_url": PKG_URL}).status_code == 400
    did = _device(c)
    for url, word in [
        ("", "完整的安装包地址"),
        ("ftp://x/y.tar", "完整的安装包地址"),
        ("https://pkgs.qifeng.ai/", "缺少文件名"),
    ]:
        resp = c.post("/api/deploy/tasks", json={"device_ids": [did], "package_url": url})
        assert resp.status_code == 400 and word in resp.json()["detail"]
    unknown = c.post("/api/deploy/tasks", json={"device_ids": ["dev_deadbeef"], "package_url": PKG_URL})
    assert unknown.status_code == 400 and "未知设备" in unknown.json()["detail"]


def test_batch_start_creates_one_task_per_device_and_streams_logs(tmp_path):
    application = _app(tmp_path)
    service = DeployService(application.state.device_config)
    service._executor = _fast_ok(service)
    application.state.deploy_service = service
    c = TestClient(application)
    a = _device(c, "设备A", "10.0.0.8")
    b = _device(c, "设备B", "10.0.0.9", "1684")

    resp = c.post("/api/deploy/tasks", json={"device_ids": [a, b], "package_url": PKG_URL})
    assert resp.status_code == 202, resp.text
    tasks = resp.json()["tasks"]
    assert [t["device_id"] for t in tasks] == [a, b]
    assert all(t["host"] in ("10.0.0.8", "10.0.0.9") for t in tasks)

    for task in tasks:
        done, log = _wait_done(c, task["task_id"])
        assert done["status"] == "succeeded" and done["error"] == ""
        assert "[1/5] 连接成功" in log and "[5/5] 安装完成" in log


def test_log_offset_returns_increment_only(tmp_path):
    application = _app(tmp_path)
    service = DeployService(application.state.device_config)
    service._executor = _fast_ok(service)
    application.state.deploy_service = service
    c = TestClient(application)
    did = _device(c)
    task = c.post("/api/deploy/tasks", json={"device_ids": [did], "package_url": PKG_URL}).json()["tasks"][0]

    first = _wait_done(c, task["task_id"])
    offset = first[0]["next_offset"]
    more = c.get(f"/api/deploy/tasks/{task['task_id']}", params={"offset": offset}).json()
    assert more["log"] == "" and more["next_offset"] == offset


def test_failed_executor_marks_failed_with_error(tmp_path):
    def boom(task, device):
        raise RuntimeError("setup.sh 失败（exit=1）")

    c = _client_with_executor(tmp_path, boom)
    did = _device(c)
    task = c.post("/api/deploy/tasks", json={"device_ids": [did], "package_url": PKG_URL}).json()["tasks"][0]
    done, log = _wait_done(c, task["task_id"])
    assert done["status"] == "failed"
    assert "setup.sh 失败" in done["error"]
    assert "[失败]" in log


def test_unknown_task_404(tmp_path):
    c = _client_with_executor(tmp_path, lambda task, device: None)
    assert c.get("/api/deploy/tasks/dep_missing").status_code == 404


def test_records_persist_and_log_survives_new_service(tmp_path):
    application = _app(tmp_path)
    deploy_dir = tmp_path / "deploy"
    service = DeployService(application.state.device_config, deploy_dir=deploy_dir)
    service._executor = _fast_ok(service)
    application.state.deploy_service = service
    c = TestClient(application)
    did = _device(c)
    task = c.post(
        "/api/deploy/tasks", json={"device_ids": [did], "package_url": PKG_URL}
    ).json()["tasks"][0]
    _wait_done(c, task["task_id"])

    rows = c.get("/api/deploy/records", params={"device_id": did}).json()["records"]
    assert len(rows) == 1
    assert rows[0]["task_id"] == task["task_id"]
    assert rows[0]["status"] == "succeeded"
    assert rows[0]["package_url"] == PKG_URL
    assert rows[0]["started_at"] > 0 and rows[0]["finished_at"] is not None
    assert (deploy_dir / "records.json").exists()

    log = c.get(f"/api/deploy/records/{task['task_id']}/log").json()
    assert log["status"] == "succeeded"
    assert "[1/5] 连接成功" in log["log"] and "[5/5] 安装完成" in log["log"]

    # 模拟刷新/重启：新服务从磁盘读记录，日志仍可读
    fresh = DeployService(application.state.device_config, deploy_dir=deploy_dir)
    assert fresh.list_records(did)[0]["task_id"] == task["task_id"]
    record, chunk, _ = fresh.read_log(task["task_id"], 0)
    assert record["status"] == "succeeded" and "[5/5] 安装完成" in chunk


def test_interrupted_running_record_marked_failed(tmp_path):
    import json

    deploy_dir = tmp_path / "deploy"
    deploy_dir.mkdir()
    (deploy_dir / "records.json").write_text(
        json.dumps({"version": 1, "records": [{
            "task_id": "dep_aaaaaaaaaaaa",
            "device_id": "dev_aaaaaaaa",
            "device_name": "设备A",
            "host": "10.0.0.8",
            "package_url": PKG_URL,
            "status": "running",
            "error": "",
            "started_at": 1.0,
            "finished_at": None,
        }]}, ensure_ascii=False),
        encoding="utf-8",
    )
    application = _app(tmp_path)
    service = DeployService(application.state.device_config, deploy_dir=deploy_dir)
    row = service.list_records("dev_aaaaaaaa")[0]
    assert row["status"] == "failed"
    assert "服务重启" in row["error"]
    assert row["finished_at"] is not None


def test_url_helpers():
    assert validate_package_url(" https://h/a/install_2.1.1.tar ") == "https://h/a/install_2.1.1.tar"
    with pytest.raises(DeployError):
        validate_package_url("https://h/")
    assert package_filename(PKG_URL) == "install_2.1.1.tar"
    assert archive_stem("install_2.1.1.tar.gz") == "install_2.1.1"
    assert archive_stem("install_2.1.1.tar") == "install_2.1.1"
