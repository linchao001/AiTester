import json
import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from aitester.config import Settings
from aitester.main import create_app
from aitester.services import autotest_run as run_mod
from aitester.services.autotest_run import TestRunService as _RunService
from aitester.services.autotest_run import (
    _extract_ip,
    _strip_from_report,
    _with_junit,
    rerun_command,
)
from aitester.services.autotest_workspace import WorkspaceInfo, WorkspaceService


class _FakeProbe:
    async def probe(self, host, port, user, password):
        from aitester.services.device_probe import ProbeResult

        return ProbeResult(True, latency_ms=3)


def _app(tmp_path: Path):
    application = create_app(
        model_config_path=tmp_path / "m.json",
        capability_config_path=tmp_path / "c.json",
        projects_path=tmp_path / "projects.json",
        devices_path=tmp_path / "devices.json",
        deploy_dir=tmp_path / "deploy",
        test_projects_path=tmp_path / "test_projects.json",
        test_runs_dir=tmp_path / "test_runs",
        settings=Settings(_env_file=None),
    )
    application.state.device_probe = _FakeProbe()
    return application


def _project(c: TestClient, name="订单接口自动化", *, rerun_failed: bool = False):
    resp = c.post(
        "/api/test-projects",
        json={
            "name": name,
            "desc": "订单主链路",
            "repo_ssh": "git@github.com:org/order-api-test.git",
            "rerun_failed": rerun_failed,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


RUN_CMD = "cd order-api-test && pytest -q"


def _device(c: TestClient, name="设备A", addr="10.0.0.8", kind="M50"):
    resp = c.post("/api/devices", json={"name": name, "kind": kind, "addr": addr})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _ok_executor(service: _RunService):
    def run(task, project, device, cancel_event):
        service._append(task, "[1/2] 连接成功\n")
        time.sleep(0.05)
        service._append(task, "[2/2] 执行完成\n")

    return run


def _noop_executor(task, project, device, cancel_event):
    return None


def _client_with_executor(tmp_path: Path, executor):
    application = _app(tmp_path)
    application.state.test_runs = _RunService(
        application.state.test_projects,
        application.state.device_config,
        executor=executor,
        run_dir=tmp_path / "test_runs",
    )
    return TestClient(application)


def _wait_done(c: TestClient, run_id: str, timeout: float = 3.0):
    offset = 0
    log = ""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = c.get(f"/api/test-runs/{run_id}/log", params={"offset": offset})
        assert resp.status_code == 200, resp.text
        d = resp.json()
        log += d["log"]
        offset = d["next_offset"]
        if d["status"] != "running":
            return d, log
        time.sleep(0.05)
    raise AssertionError("执行任务未在超时内结束")


def test_start_requires_known_project_and_device(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    pid = _project(c)
    did = _device(c)

    resp = c.post(
        "/api/test-runs",
        json={"project_id": "tp_missing", "device_id": did, "command": RUN_CMD},
    )
    assert resp.status_code == 400 and "未知测试项目" in resp.json()["detail"]
    resp = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": "dev_missing", "command": RUN_CMD},
    )
    assert resp.status_code == 400 and "未知设备" in resp.json()["detail"]


def test_start_requires_command(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    pid = _project(c)
    did = _device(c)

    started = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": "  "},
    )
    assert started.status_code == 400
    assert "默认指令" in started.json()["detail"]


def test_custom_mode_runs_without_device(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    pid = _project(c)

    resp = c.post(
        "/api/test-runs",
        json={"project_id": pid, "command": "pytest -q", "mode": "custom"},
    )
    assert resp.status_code == 202, resp.text
    started = resp.json()
    assert started["mode"] == "custom"
    assert started["device_id"] == "" and started["host"] == ""
    done, _ = _wait_done(c, started["run_id"])
    assert done["status"] == "finished"


def test_extract_ip_prefers_ip_flag():
    assert _extract_ip("pytest -q --ip 192.168.112.201") == "192.168.112.201"
    assert _extract_ip("pytest --ip=10.0.0.8 --config x") == "10.0.0.8"
    assert _extract_ip("curl http://192.168.1.5/api") == "192.168.1.5"
    assert _extract_ip("pytest -q") == ""


def test_custom_mode_records_ip_as_device(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    pid = _project(c)
    did = _device(c, name="设备A", addr="10.0.0.8")

    matched = c.post(
        "/api/test-runs",
        json={
            "project_id": pid,
            "command": "pytest -q --ip 10.0.0.8",
            "mode": "custom",
        },
    ).json()
    assert matched["device_id"] == did
    assert matched["device_name"] == "设备A"
    assert matched["host"] == "10.0.0.8"
    _wait_done(c, matched["run_id"])

    unknown = c.post(
        "/api/test-runs",
        json={
            "project_id": pid,
            "command": "pytest -q --ip 192.168.9.9",
            "mode": "custom",
        },
    ).json()
    assert unknown["device_id"] == ""
    assert unknown["device_name"] == ""
    assert unknown["host"] == "192.168.9.9"


def test_invalid_mode_rejected(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    pid = _project(c)

    resp = c.post(
        "/api/test-runs",
        json={"project_id": pid, "command": "pytest -q", "mode": "weird"},
    )
    assert resp.status_code == 400
    assert "执行方式不正确" in resp.json()["detail"]


def test_same_project_runs_are_queued(tmp_path):
    """同项目连续启动不拒绝：后一个先标未开始，前一个结束后自动开始。"""
    started = threading.Event()
    release = threading.Event()

    def hold(task, project, device, cancel_event):
        started.set()
        release.wait(5)

    c = _client_with_executor(tmp_path, hold)
    pid = _project(c)
    did = _device(c)
    first = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    )
    assert first.status_code == 202
    assert started.wait(2)

    second = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    )
    assert second.status_code == 202
    queued = second.json()
    assert queued["status"] == "pending"

    rows = {r["run_id"]: r for r in c.get("/api/test-runs").json()["runs"]}
    assert rows[first.json()["run_id"]]["status"] == "running"
    assert rows[queued["run_id"]]["status"] == "pending"

    release.set()
    _wait_done(c, first.json()["run_id"])
    done, _ = _wait_done(c, queued["run_id"])
    assert done["status"] == "finished"


def test_stop_pending_run_terminates_without_starting(tmp_path):
    started = threading.Event()
    release = threading.Event()

    def hold(task, project, device, cancel_event):
        started.set()
        release.wait(5)

    c = _client_with_executor(tmp_path, hold)
    pid = _project(c)
    did = _device(c)
    first = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    ).json()
    assert started.wait(2)
    queued = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    ).json()
    assert queued["status"] == "pending"

    assert c.post(f"/api/test-runs/{queued['run_id']}/stop").status_code == 200
    record = c.get(f"/api/test-runs/{queued['run_id']}/log").json()
    assert record["status"] == "terminated"

    release.set()
    _wait_done(c, first["run_id"])


def test_stop_running_run_and_reject_finished(tmp_path):
    started = threading.Event()

    def cancellable(task, project, device, cancel_event):
        started.set()
        cancel_event.wait(5)
        raise RuntimeError("已手动停止")

    c = _client_with_executor(tmp_path, cancellable)
    pid = _project(c)
    did = _device(c)
    run_id = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    ).json()["run_id"]
    assert started.wait(2)

    resp = c.post(f"/api/test-runs/{run_id}/stop")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True

    done, log = _wait_done(c, run_id)
    assert done["status"] == "terminated"
    assert "停止" in log

    again = c.post(f"/api/test-runs/{run_id}/stop")
    assert again.status_code == 409
    assert c.post("/api/test-runs/tr_missing/stop").status_code == 404


def test_delete_run_and_batch_delete(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    pid = _project(c)
    did = _device(c)
    ids: list[str] = []
    for _ in range(3):
        run_id = c.post(
            "/api/test-runs",
            json={"project_id": pid, "device_id": did, "command": RUN_CMD},
        ).json()["run_id"]
        _wait_done(c, run_id)
        ids.append(run_id)

    assert c.delete(f"/api/test-runs/{ids[0]}").status_code == 204
    assert c.get(f"/api/test-runs/{ids[0]}/log").status_code == 404
    assert c.delete(f"/api/test-runs/{ids[0]}").status_code == 404
    remaining = {r["run_id"] for r in c.get("/api/test-runs").json()["runs"]}
    assert remaining == {ids[1], ids[2]}

    resp = c.post(
        "/api/test-runs/batch-delete",
        json={"run_ids": [ids[1], "tr_missing"]},
    )
    assert resp.status_code == 200
    assert resp.json() == {"deleted": 1, "skipped_unsettled": 0}
    remaining = c.get("/api/test-runs").json()["runs"]
    assert [r["run_id"] for r in remaining] == [ids[2]]
    assert c.post(
        "/api/test-runs/batch-delete", json={"run_ids": []}
    ).status_code == 400


def test_delete_running_run_rejected(tmp_path):
    started = threading.Event()
    release = threading.Event()

    def hold(task, project, device, cancel_event):
        started.set()
        release.wait(2)

    c = _client_with_executor(tmp_path, hold)
    pid = _project(c)
    did = _device(c)
    run_id = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    ).json()["run_id"]
    assert started.wait(2)

    resp = c.delete(f"/api/test-runs/{run_id}")
    assert resp.status_code == 409
    assert "执行中的任务不能删除" in resp.json()["detail"]

    batch = c.post(
        "/api/test-runs/batch-delete",
        json={"run_ids": [run_id, "tr_missing"]},
    )
    assert batch.status_code == 200
    assert batch.json() == {"deleted": 0, "skipped_unsettled": 1}

    release.set()
    _wait_done(c, run_id)
    assert c.delete(f"/api/test-runs/{run_id}").status_code == 204


def test_start_runs_and_streams_incremental_log(tmp_path):
    application = _app(tmp_path)
    service = _RunService(
        application.state.test_projects,
        application.state.device_config,
        run_dir=tmp_path / "test_runs",
    )
    service._executor = _ok_executor(service)
    application.state.test_runs = service
    c = TestClient(application)
    pid = _project(c)
    did = _device(c)

    resp = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    )
    assert resp.status_code == 202, resp.text
    started = resp.json()
    assert started["project_id"] == pid
    assert started["device_id"] == did
    assert started["device_name"] == "设备A"
    assert started["host"] == "10.0.0.8"
    assert started["repo_ssh"] == "git@github.com:org/order-api-test.git"
    assert started["command"] == RUN_CMD

    done, log = _wait_done(c, started["run_id"])
    assert done["status"] == "finished" and done["error"] == ""
    assert "[1/2] 连接成功" in log and "[2/2] 执行完成" in log

    more = c.get(
        f"/api/test-runs/{started['run_id']}/log",
        params={"offset": done["next_offset"]},
    ).json()
    assert more["log"] == "" and more["next_offset"] == done["next_offset"]


def test_failed_executor_marks_failed_with_error(tmp_path):
    def boom(task, project, device, cancel_event):
        raise RuntimeError("执行失败（exit=1）")

    c = _client_with_executor(tmp_path, boom)
    pid = _project(c)
    did = _device(c)
    run_id = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    ).json()["run_id"]

    done, log = _wait_done(c, run_id)
    assert done["status"] == "finished"
    assert "执行失败" in done["error"]
    assert "[失败]" in log


def test_records_filter_by_project(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    p1 = _project(c, "项目一")
    p2 = _project(c, "项目二")
    did = _device(c)
    c.post(
        "/api/test-runs",
        json={"project_id": p1, "device_id": did, "command": RUN_CMD},
    )
    c.post(
        "/api/test-runs",
        json={"project_id": p2, "device_id": did, "command": RUN_CMD},
    )

    rows = c.get("/api/test-runs", params={"project_id": p1}).json()["runs"]
    assert len(rows) == 1 and rows[0]["project_id"] == p1
    assert rows[0]["log"] == ""

    all_rows = c.get("/api/test-runs").json()["runs"]
    assert len(all_rows) == 2


def test_records_and_log_survive_new_service(tmp_path):
    application = _app(tmp_path)
    run_dir = tmp_path / "test_runs"
    service = _RunService(
        application.state.test_projects,
        application.state.device_config,
        run_dir=run_dir,
    )
    service._executor = _ok_executor(service)
    application.state.test_runs = service
    c = TestClient(application)
    pid = _project(c)
    did = _device(c)
    run_id = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    ).json()["run_id"]
    _wait_done(c, run_id)

    fresh = _RunService(
        application.state.test_projects,
        application.state.device_config,
        run_dir=run_dir,
    )
    rows = fresh.list_records(pid)
    assert rows[0]["run_id"] == run_id and rows[0]["status"] == "finished"
    record, chunk, _ = fresh.read_log(run_id, 0)
    assert record["status"] == "finished" and "[2/2] 执行完成" in chunk


def test_interrupted_running_record_marked_terminated(tmp_path):
    run_dir = tmp_path / "test_runs"
    run_dir.mkdir()
    (run_dir / "records.json").write_text(
        json.dumps(
            {
                "version": 1,
                "records": [
                    {
                        "run_id": "tr_aaaaaaaaaaaa",
                        "project_id": "tp_aaaaaaaa",
                        "project_name": "项目一",
                        "device_id": "dev_aaaaaaaa",
                        "device_name": "设备A",
                        "host": "10.0.0.8",
                        "repo_ssh": "git@host:org/repo.git",
                        "command": "pytest",
                        "status": "running",
                        "error": "",
                        "exit_code": None,
                        "started_at": 1.0,
                        "finished_at": None,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    application = _app(tmp_path)
    service = _RunService(
        application.state.test_projects,
        application.state.device_config,
        run_dir=run_dir,
    )
    row = service.list_records("tp_aaaaaaaa")[0]
    assert row["status"] == "terminated"
    assert "服务重启" in row["error"]
    assert row["finished_at"] is not None


def test_legacy_status_records_fold_into_four_states(tmp_path):
    run_dir = tmp_path / "test_runs"
    run_dir.mkdir()
    base = {
        "project_id": "tp_aaaaaaaa",
        "project_name": "项目一",
        "host": "",
        "repo_ssh": "git@host:org/repo.git",
        "command": "pytest",
        "exit_code": 0,
        "started_at": 1.0,
        "finished_at": 2.0,
    }
    (run_dir / "records.json").write_text(
        json.dumps(
            {
                "version": 1,
                "records": [
                    {"run_id": "tr_1", "status": "succeeded", **base},
                    {"run_id": "tr_2", "status": "failed", **base},
                    {"run_id": "tr_3", "status": "stopped", **base},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    application = _app(tmp_path)
    service = _RunService(
        application.state.test_projects,
        application.state.device_config,
        run_dir=run_dir,
    )
    statuses = {r["run_id"]: r["status"] for r in service.list_records()}
    assert statuses == {
        "tr_1": "finished",
        "tr_2": "finished",
        "tr_3": "terminated",
    }


def test_unknown_run_log_404(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    assert c.get("/api/test-runs/tr_missing/log").status_code == 404


def test_rerun_command_appends_from_report():
    command = rerun_command(
        "pytest -q --ip 192.168.112.201", "reports/20261117_092845/report.html"
    )
    assert command == (
        'pytest -q --ip 192.168.112.201 '
        '--from-report "reports/20261117_092845/report.html"'
    )


def test_rerun_command_replaces_previous_from_report():
    command = rerun_command(
        'pytest -q --from-report "reports/old/report.html" --ip 10.0.0.8',
        "reports/new/report.html",
    )
    assert command == 'pytest -q --ip 10.0.0.8 --from-report "reports/new/report.html"'

    spaced = rerun_command(
        "pytest -q --from-report reports/old --ip 10.0.0.8",
        "reports/new/report.html",
    )
    assert spaced == 'pytest -q --ip 10.0.0.8 --from-report "reports/new/report.html"'
    assert _strip_from_report("pytest -q") == "pytest -q"


def test_rerun_command_requires_command_and_report():
    with pytest.raises(run_mod.TestRunError) as no_command:
        rerun_command("", "reports/x/report.html")
    assert "没有保存执行指令" in no_command.value.detail

    with pytest.raises(run_mod.TestRunError) as no_report:
        rerun_command("pytest -q", "")
    assert "没有生成测试报告" in no_report.value.detail


def test_rerun_failed_creates_new_run_from_report(tmp_path):
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    (report_dir / "report.html").write_text("<html>ok</html>", encoding="utf-8")
    captured: list[str] = []

    def with_report(task, project, device, cancel_event):
        task.report_path = str(report_dir / "report.html")
        task.total_cases = 4
        task.passed_cases = 1
        task.failed_cases = 3

    def record_command(task, project, device, cancel_event):
        captured.append(task.command)

    c = _client_with_executor(tmp_path, with_report)
    pid = _project(c, rerun_failed=True)
    did = _device(c, addr="192.168.112.201")
    origin = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": "pytest -q --ip {ip}"},
    ).json()
    assert origin["command"] == "pytest -q --ip 192.168.112.201"
    _wait_done(c, origin["run_id"])

    application = c.app
    application.state.test_runs._executor = record_command
    rerun = c.post(f"/api/test-runs/{origin['run_id']}/rerun-failed")
    assert rerun.status_code == 202, rerun.text
    created = rerun.json()
    assert created["run_id"] != origin["run_id"]
    assert created["project_id"] == pid
    assert created["device_id"] == did
    assert created["host"] == "192.168.112.201"
    assert created["command"] == (
        f'pytest -q --ip 192.168.112.201 --from-report "{report_dir / "report.html"}"'
    )
    _wait_done(c, created["run_id"])
    assert captured == [created["command"]]

    rows = c.get("/api/test-runs").json()["runs"]
    assert {r["run_id"] for r in rows} == {origin["run_id"], created["run_id"]}


def test_rerun_failed_rejects_project_with_switch_off(tmp_path):
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    (report_dir / "report.html").write_text("<html>ok</html>", encoding="utf-8")

    def with_report(task, project, device, cancel_event):
        task.report_path = str(report_dir / "report.html")

    c = _client_with_executor(tmp_path, with_report)
    pid = _project(c)  # 默认关闭
    did = _device(c)
    run_id = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    ).json()["run_id"]
    _wait_done(c, run_id)

    resp = c.post(f"/api/test-runs/{run_id}/rerun-failed")
    assert resp.status_code == 400
    assert "未开启" in resp.json()["detail"]


def test_rerun_failed_rejects_run_without_report(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    pid = _project(c)
    did = _device(c)
    run_id = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    ).json()["run_id"]
    _wait_done(c, run_id)

    resp = c.post(f"/api/test-runs/{run_id}/rerun-failed")
    assert resp.status_code == 400
    assert "没有生成测试报告" in resp.json()["detail"]
    assert c.post("/api/test-runs/tr_missing/rerun-failed").status_code == 404


def test_rerun_failed_uses_workdir_relative_report(tmp_path):
    """报告落在执行目录下时，--from-report 必须写相对路径（zframe 按 cwd 解析）。"""
    application = _app(tmp_path)
    project = application.state.test_projects.create(
        name="相对报告",
        desc="",
        repo_ssh="git@host:org/repo.git",
        default_device_id="",
        workdir="qa",
        rerun_failed=True,
    )
    workspace = WorkspaceService(tmp_path / "ws")
    report = workspace.work_dir(project) / "reports" / "20261117_092845" / "report.html"
    report.parent.mkdir(parents=True)
    report.write_text("<html>ok</html>", encoding="utf-8")

    service = _RunService(
        application.state.test_projects,
        application.state.device_config,
        workspace=workspace,
        run_dir=tmp_path / "runs",
    )
    service._records.append(
        {
            "run_id": "tr_origin000001",
            "project_id": project["id"],
            "project_name": project["name"],
            "device_id": "",
            "device_name": "",
            "host": "192.168.1.5",
            "repo_ssh": project["repo_ssh"],
            "command": "pytest -q --ip 192.168.1.5",
            "mode": "custom",
            "status": "finished",
            "error": "",
            "exit_code": 1,
            "git_commit": "",
            "report_path": str(report),
            "total_cases": 2,
            "passed_cases": 0,
            "failed_cases": 2,
            "skipped_cases": 0,
            "started_at": 1.0,
            "finished_at": 2.0,
        }
    )
    run = service.rerun_failed("tr_origin000001")
    assert run.command == (
        'pytest -q --ip 192.168.1.5 --from-report "reports/20261117_092845/report.html"'
    )


def test_report_endpoint_serves_html_and_blocks_traversal(tmp_path):
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    (report_dir / "report.html").write_text("<html><body>ok</body></html>", encoding="utf-8")
    (report_dir / "style.css").write_text("body{color:red}", encoding="utf-8")
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")

    def with_report(task, project, device, cancel_event):
        task.report_path = str(report_dir / "report.html")
        task.total_cases = 3
        task.passed_cases = 2
        task.failed_cases = 1

    c = _client_with_executor(tmp_path, with_report)
    pid = _project(c)
    did = _device(c)
    run_id = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    ).json()["run_id"]
    _wait_done(c, run_id)

    rows = c.get("/api/test-runs").json()["runs"]
    assert rows[0]["total_cases"] == 3
    assert rows[0]["passed_cases"] == 2
    assert rows[0]["failed_cases"] == 1

    page = c.get(f"/api/test-runs/{run_id}/report/report.html")
    assert page.status_code == 200
    assert "ok" in page.text

    asset = c.get(f"/api/test-runs/{run_id}/report/style.css")
    assert asset.status_code == 200
    assert "color:red" in asset.text

    redirect = c.get(f"/api/test-runs/{run_id}/report", follow_redirects=False)
    assert redirect.status_code == 307

    assert c.get(
        f"/api/test-runs/{run_id}/report/%2e%2e%2fsecret.txt"
    ).status_code == 404


def test_report_endpoint_404_without_report(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    pid = _project(c)
    did = _device(c)
    run_id = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    ).json()["run_id"]
    _wait_done(c, run_id)
    resp = c.get(f"/api/test-runs/{run_id}/report/report.html")
    assert resp.status_code == 404
    assert "还没有生成报告" in resp.json()["detail"]


def test_report_index_follows_configured_entry_name(tmp_path):
    report_dir = tmp_path / "out"
    report_dir.mkdir()
    (report_dir / "result.html").write_text("<html>custom</html>", encoding="utf-8")

    def with_report(task, project, device, cancel_event):
        task.report_path = str(report_dir / "result.html")

    c = _client_with_executor(tmp_path, with_report)
    pid = _project(c)
    did = _device(c)
    run_id = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": RUN_CMD},
    ).json()["run_id"]
    _wait_done(c, run_id)

    redirect = c.get(f"/api/test-runs/{run_id}/report", follow_redirects=False)
    assert redirect.status_code == 307
    assert redirect.headers["location"].endswith("/report/result.html")
    page = c.get(f"/api/test-runs/{run_id}/report/result.html")
    assert page.status_code == 200
    assert "custom" in page.text


def test_command_falls_back_to_project_default_and_substitutes_ip(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    created = c.post(
        "/api/test-projects",
        json={
            "name": "默认指令项目",
            "repo_ssh": "git@github.com:org/repo.git",
            "command": "pytest -q --ip {ip}",
        },
    ).json()
    did = _device(c, addr="10.0.0.9")

    run = c.post(
        "/api/test-runs",
        json={"project_id": created["id"], "device_id": did, "command": ""},
    )
    assert run.status_code == 202, run.text
    assert run.json()["command"] == "pytest -q --ip 10.0.0.9"
    assert run.json()["host"] == "10.0.0.9"


def test_empty_command_without_project_default_rejected(tmp_path):
    c = _client_with_executor(tmp_path, _noop_executor)
    pid = _project(c)
    did = _device(c)
    resp = c.post(
        "/api/test-runs",
        json={"project_id": pid, "device_id": did, "command": ""},
    )
    assert resp.status_code == 400, resp.text
    assert "默认指令" in resp.json()["detail"]


def test_with_junit_uses_project_configuration(tmp_path):
    command, path = _with_junit("pytest -q", tmp_path, "tr_x", "qa/junit.xml")
    assert command == 'pytest -q --junitxml="qa/junit.xml"'
    assert path == tmp_path / "qa" / "junit.xml"

    # 非 pytest 指令不追加参数，只按配置的路径尝试解析
    command, path = _with_junit("python run_tests.py", tmp_path, "tr_y", "out/j.xml")
    assert command == "python run_tests.py"
    assert path == tmp_path / "out" / "j.xml"

    # 指令自带 --junitxml 时以指令为准
    command, _ = _with_junit(
        "pytest --junitxml=own.xml", tmp_path, "tr_z", "qa/junit.xml"
    )
    assert command == "pytest --junitxml=own.xml"


def test_project_timeout_and_env_vars_reach_process(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    captured: dict = {}

    class _Workspace:
        def prepare(self, project, emit, cancel_event=None):
            return WorkspaceInfo(repo, repo, tmp_path / "venv", "abc", "hash")

    def fake_run_stream(command, *, cwd, emit, timeout, env=None, cancel_event=None):
        captured.update(
            command=command, cwd=cwd, timeout=timeout, env=dict(env or {})
        )
        return 0

    monkeypatch.setattr(run_mod, "run_stream", fake_run_stream)

    application = _app(tmp_path)
    c = TestClient(application)
    did = _device(c)
    project = application.state.test_projects.create(
        name="环境注入",
        desc="",
        repo_ssh="git@host:org/repo.git",
        default_device_id="",
        env_vars={"BASE_URL": "http://10.0.0.1"},
        timeout=300,
    )
    service = _RunService(
        application.state.test_projects,
        application.state.device_config,
        workspace=_Workspace(),
        run_dir=tmp_path / "runs",
    )

    run = service.start(project["id"], did, "pytest -q", "direct")
    deadline = time.monotonic() + 3
    record = service.get_record(run.run_id)
    while record["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.02)
        record = service.get_record(run.run_id)

    assert record["status"] == "finished", record["error"]
    assert captured["timeout"] == 300
    assert captured["cwd"] == repo
    assert captured["env"]["BASE_URL"] == "http://10.0.0.1"
    assert captured["command"].startswith("pytest -q --junitxml=")
