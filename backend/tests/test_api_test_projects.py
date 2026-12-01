import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aitester.config import Settings
from aitester.main import create_app
from aitester.services.autotest_project_config import (
    TestProjectConfigError as _ConfigError,
)
from aitester.services.autotest_project_config import (
    _validate_repo_ssh,
)
from aitester.services.device_probe import ProbeResult


class _FakeProbe:
    async def probe(self, host, port, user, password):
        return ProbeResult(True, latency_ms=3)


def _app(tmp_path: Path, projects_path: Path | None = None):
    application = create_app(
        model_config_path=tmp_path / "m.json",
        capability_config_path=tmp_path / "c.json",
        projects_path=tmp_path / "projects.json",
        devices_path=tmp_path / "devices.json",
        deploy_dir=tmp_path / "deploy",
        test_projects_path=projects_path or tmp_path / "test_projects.json",
        test_runs_dir=tmp_path / "test_runs",
        settings=Settings(_env_file=None),
    )
    application.state.device_probe = _FakeProbe()
    return application


def _body(**over):
    payload = {
        "name": "订单接口自动化",
        "desc": "订单主链路",
        "repo_ssh": "git@github.com:org/order-api-test.git",
    }
    payload.update(over)
    return payload


def _device(client: TestClient, name="设备A", addr="10.0.0.8"):
    resp = client.post("/api/devices", json={"name": name, "kind": "M50", "addr": addr})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    return TestClient(_app(tmp_path))


def test_list_is_empty(client):
    resp = client.get("/api/test-projects")
    assert resp.status_code == 200
    assert resp.json() == {"projects": []}


def test_create_lists_and_persists(client, tmp_path):
    resp = client.post("/api/test-projects", json=_body())
    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert created["id"].startswith("tp_")
    assert created["name"] == "订单接口自动化"
    assert created["repo_ssh"] == "git@github.com:org/order-api-test.git"
    # 执行档案全部走默认值：老项目行为不变
    assert created["command"] == ""
    assert created["workdir"] == ""
    assert created["python_version"] == "3.12"
    assert created["install_command"] == ""
    assert created["env_vars"] == {}
    assert created["timeout"] is None
    assert created["report_entry"] == ""
    assert created["junit_path"] == ""
    assert created["rerun_failed"] is False
    assert created["default_device_id"] == ""
    assert created["updated"]

    rows = client.get("/api/test-projects").json()["projects"]
    assert [r["id"] for r in rows] == [created["id"]]

    # 台账落盘：新进程/新服务从磁盘读同一份
    fresh = _app(tmp_path)
    rows = TestClient(fresh).get("/api/test-projects").json()["projects"]
    assert rows[0]["id"] == created["id"]


def test_update_and_delete(client):
    pid = client.post("/api/test-projects", json=_body()).json()["id"]
    resp = client.put(
        f"/api/test-projects/{pid}",
        json=_body(name="订单回归"),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["name"] == "订单回归"
    assert resp.json()["command"] == ""

    assert client.put("/api/test-projects/tp_missing", json=_body()).status_code == 404
    assert client.delete(f"/api/test-projects/{pid}").status_code == 204
    assert client.get("/api/test-projects").json() == {"projects": []}
    assert client.delete(f"/api/test-projects/{pid}").status_code == 404


@pytest.mark.parametrize(
    ("over", "word"),
    [
        ({"name": " "}, "请填写项目名称"),
        ({"name": "名" * 31}, "项目名称不能超过"),
        ({"desc": "描" * 201}, "项目描述不能超过"),
        ({"repo_ssh": ""}, "SSH 链接"),
        ({"repo_ssh": "https://github.com/org/repo.git"}, "SSH 形式的仓库链接"),
        ({"repo_ssh": "git@github.com/org/repo.git"}, "SSH 形式的仓库链接"),
        ({"repo_ssh": "ssh://git@host/"}, "缺少仓库路径"),
        ({"repo_ssh": "git@github.com:org/repo .git"}, "不能包含空格"),
        ({"workdir": "../outside"}, "不能包含"),
        ({"workdir": "/abs/path"}, "相对路径"),
        ({"report_entry": "reports/../x.html"}, "不能包含"),
        ({"python_version": "2.7"}, "Python 版本"),
        ({"timeout": 10}, "执行超时"),
        ({"env_vars": {"1BAD": "x"}}, "环境变量名"),
        ({"env_vars": {"TOKEN": "v" * 501}}, "不能超过"),
    ],
)
def test_create_validation(client, over, word):
    resp = client.post("/api/test-projects", json=_body(**over))
    assert resp.status_code == 400, resp.text
    assert word in resp.json()["detail"]


def test_execution_profile_round_trip(client):
    payload = _body(
        workdir="qa/api",
        command="pytest -q --ip {ip}",
        python_version="3.11",
        install_command="pip install -r requirements.txt",
        env_vars={"BASE_URL": "http://10.0.0.1"},
        timeout=43200,
        report_entry="reports/report.html",
        junit_path="reports/junit.xml",
    )
    created = client.post("/api/test-projects", json=payload).json()
    assert created["workdir"] == "qa/api"
    assert created["command"] == "pytest -q --ip {ip}"
    assert created["env_vars"] == {"BASE_URL": "http://10.0.0.1"}
    assert created["timeout"] == 43200
    assert created["report_entry"] == "reports/report.html"

    updated = client.put(
        f"/api/test-projects/{created['id']}",
        json=_body(workdir="qa/e2e", timeout=600),
    ).json()
    assert updated["workdir"] == "qa/e2e"
    assert updated["timeout"] == 600
    # 未传的档案字段回落默认值（PUT 是整体替换）
    assert updated["python_version"] == "3.12"
    assert updated["env_vars"] == {}


def test_rerun_failed_switch_round_trip(client):
    created = client.post(
        "/api/test-projects", json=_body(rerun_failed=True)
    ).json()
    assert created["rerun_failed"] is True

    updated = client.put(
        f"/api/test-projects/{created['id']}", json=_body(rerun_failed=False)
    ).json()
    assert updated["rerun_failed"] is False

    # 整体替换语义：不传即回落默认关闭
    reset = client.put(
        f"/api/test-projects/{created['id']}", json=_body(rerun_failed=True)
    ).json()
    assert reset["rerun_failed"] is True
    off = client.put(
        f"/api/test-projects/{created['id']}", json=_body()
    ).json()
    assert off["rerun_failed"] is False


def test_default_device_can_be_configured_and_cleared(client):
    did = _device(client)
    resp = client.post("/api/test-projects", json=_body(default_device_id=did))
    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert created["default_device_id"] == did

    resp = client.put(
        f"/api/test-projects/{created['id']}",
        json=_body(default_device_id=""),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["default_device_id"] == ""


def test_workspace_status_for_new_project(client):
    pid = client.post("/api/test-projects", json=_body()).json()["id"]
    resp = client.get(f"/api/test-projects/{pid}/workspace")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["cloned"] is False
    assert data["env_ready"] is False
    assert data["commit"] == ""


def test_unknown_default_device_rejected(client):
    resp = client.post(
        "/api/test-projects",
        json=_body(default_device_id="dev_deadbeef"),
    )
    assert resp.status_code == 400
    assert "默认关联设备不存在" in resp.json()["detail"]


def test_duplicate_name_rejected(client):
    assert client.post("/api/test-projects", json=_body()).status_code == 201
    resp = client.post("/api/test-projects", json=_body())
    assert resp.status_code == 400
    assert "已存在同名项目" in resp.json()["detail"]

    pid = client.get("/api/test-projects").json()["projects"][0]["id"]
    same = client.put(f"/api/test-projects/{pid}", json=_body(name="订单接口自动化"))
    assert same.status_code == 200


def test_repo_ssh_accepts_scp_and_ssh_url():
    for value in (
        "git@github.com:org/repo.git",
        "host.example.com:org/repo.git",
        "ssh://git@host:2222/org/repo.git",
    ):
        assert _validate_repo_ssh(value) == value
    for value in ("git://host/org/repo.git", "git@host:", "user@host", "just-a-name"):
        with pytest.raises(_ConfigError):
            _validate_repo_ssh(value)


def test_read_side_drops_bad_rows_and_regenerates_ids(tmp_path):
    path = tmp_path / "test_projects.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": [
                    {
                        "id": "bad-id",
                        "name": "有效项目",
                        "repo_ssh": "git@host:org/repo.git",
                        "command": "pytest",
                        "default_device_id": "bad-shape",
                    },
                    {
                        "id": "tp_aaaaaaaa",
                        "name": "坏仓库",
                        "repo_ssh": "https://host/org/repo.git",
                        "command": "pytest",
                    },
                    {
                        "id": "tp_bbbbbbbb",
                        "name": "有效项目",
                        "repo_ssh": "git@host:org/other.git",
                        "command": "pytest",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rows = TestClient(_app(tmp_path, projects_path=path)).get(
        "/api/test-projects"
    ).json()["projects"]
    assert [r["name"] for r in rows] == ["有效项目"]
    assert rows[0]["id"].startswith("tp_")
    assert rows[0]["id"] != "bad-id"
    # 历史 command 字段读成默认指令，其余执行档案字段补默认值；非法设备 id 回落为空
    assert rows[0]["command"] == "pytest"
    assert rows[0]["workdir"] == ""
    assert rows[0]["python_version"] == "3.12"
    assert rows[0]["env_vars"] == {}
    assert rows[0]["timeout"] is None
    assert rows[0]["default_device_id"] == ""


def test_read_side_keeps_project_when_profile_field_invalid(tmp_path):
    path = tmp_path / "test_projects.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": [
                    {
                        "id": "tp_cccccccc",
                        "name": "档案字段损坏",
                        "repo_ssh": "git@host:org/repo.git",
                        "workdir": "../escape",
                        "python_version": "2.7",
                        "env_vars": {"1BAD": "x"},
                        "timeout": 1,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rows = TestClient(_app(tmp_path, projects_path=path)).get(
        "/api/test-projects"
    ).json()["projects"]
    assert [r["name"] for r in rows] == ["档案字段损坏"]
    assert rows[0]["workdir"] == ""
    assert rows[0]["python_version"] == "3.12"
    assert rows[0]["env_vars"] == {}
    assert rows[0]["timeout"] is None
