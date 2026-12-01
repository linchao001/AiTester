"""日志分块累积与增量读取：大输出下不能把服务线程钉死。

老实现用 `run.log += chunk`，每追加一行都复制整份日志（O(n²)）；读侧每次轮询还要把
整份落盘日志 read_text 一遍。pytest 全量输出几分钟就能涨到几 MB，两条叠加会把后端
线程与前端主线程一起拖死（页面表现为 ANR）。这里钉住改后的行为。
"""

from pathlib import Path

from aitester.config import Settings
from aitester.main import create_app
# pytest 会收集名字以 Test 开头的类：别用原名字进测试模块命名空间
from aitester.services.autotest_run import TestRun as Run
from aitester.services.autotest_run import TestRunService as RunService
from aitester.services.deploy import DeployService, DeployTask
from aitester.services.log_buffer import COMPACT_THRESHOLD


def _services(tmp_path: Path):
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
    runs = RunService(
        application.state.test_projects,
        application.state.device_config,
        run_dir=tmp_path / "test_runs",
    )
    deploy = DeployService(
        application.state.device_config, deploy_dir=tmp_path / "deploy"
    )
    return runs, deploy


def _run(run_id: str = "tr_x") -> Run:
    return Run(
        run_id=run_id, project_id="tp_x", project_name="p", device_id="",
        device_name="", host="", repo_ssh="", command="pytest",
    )


def _seed_run(runs: RunService, run: Run) -> None:
    with runs._lock:
        runs._runs[run.run_id] = run
        runs._records.append(run.record())


def test_append_is_linear_not_quadratic():
    """追加不再复制已有内容：分块存储后块数随追加增长，总量只累加。"""
    run = _run()
    for i in range(2000):
        run.append_log(f"line {i}\n")
    assert len(run._log) == len(run.log)
    assert len(run._log._parts) == 2000


def test_parts_are_compacted_to_bound_memory():
    """块数越界后前半合并：稳态块数有上限，不会因几十万行小字符串撑爆内存。"""
    run = _run()
    for _ in range(COMPACT_THRESHOLD * 3):
        run.append_log("x\n")
    assert len(run._log._parts) <= COMPACT_THRESHOLD
    assert len(run.log) == COMPACT_THRESHOLD * 3 * 2


def test_log_from_returns_only_the_increment():
    run = _run()
    run.append_log("aaa\n")
    run.append_log("bbb\n")
    run.append_log("ccc\n")
    assert run.log_from(0) == "aaa\nbbb\nccc\n"
    assert run.log_from(4) == "bbb\nccc\n"
    assert run.log_from(8) == "ccc\n"
    assert run.log_from(12) == ""
    # 越界偏移收敛为空，不抛异常
    assert run.log_from(9999) == ""


def test_log_from_splits_inside_a_chunk():
    """偏移落在某一块中间：不能整块丢弃，也不能重复下发前半段。"""
    run = _run()
    run.append_log("0123456789")
    run.append_log("abcdefghij")
    assert run.log_from(3) == "3456789abcdefghij"
    assert run.log_from(10) == "abcdefghij"
    assert run.log_from(15) == "fghij"


def test_large_log_reads_stay_incremental(tmp_path):
    """几 MB 日志下按偏移读取只返回增量，不再重新拼装前面所有内容。"""
    runs, _ = _services(tmp_path)
    run = _run()
    _seed_run(runs, run)
    chunk = "x" * 1000 + "\n"
    total = 3000
    for _ in range(total):
        runs._append(run, chunk)
    size = total * len(chunk)
    assert size > 2_000_000

    _, chunk_out, next_offset = runs.read_log(run.run_id, 0)
    assert len(chunk_out) == size and next_offset == size

    # 读最后 10 行：返回量必须是 10 行的长度，而不是整份日志
    offset = size - 10 * len(chunk)
    _, last, next2 = runs.read_log(run.run_id, offset)
    assert len(last) == 10 * len(chunk)
    assert next2 == size


def test_deploy_log_reads_stay_incremental(tmp_path):
    _, deploy = _services(tmp_path)
    task = DeployTask(
        task_id="dep_x", device_id="", device_name="", host="",
        package_url="http://x/y.tar.gz",
    )
    with deploy._lock:
        deploy._tasks[task.task_id] = task
        deploy._records.append(task.record())
    for _ in range(500):
        deploy._append(task, "y" * 500 + "\n")

    _, chunk, next_offset = deploy.read_log(task.task_id, 0)
    assert len(chunk) == len(task._log) == next_offset

    offset = len(task._log) - 501
    _, tail, _ = deploy.read_log(task.task_id, offset)
    assert len(tail) == 501


def test_snapshot_still_serves_increment(tmp_path):
    runs, _ = _services(tmp_path)
    run = _run()
    with runs._lock:
        runs._runs[run.run_id] = run
    runs._append(run, "hello\n")
    _, chunk = runs.snapshot(run.run_id, 0)
    assert chunk == "hello\n"
    _, again = runs.snapshot(run.run_id, 6)
    assert again == ""


def test_read_log_falls_back_to_disk_after_restart(tmp_path):
    """进程重启后内存里没有 run，只能读落盘日志；按偏移切片仍要正确。"""
    runs, _ = _services(tmp_path)
    log_dir = tmp_path / "test_runs" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "tr_disk.log").write_text("first\nsecond\n", encoding="utf-8")
    with runs._lock:
        runs._records.append(_run("tr_disk").record())

    _, chunk, next_offset = runs.read_log("tr_disk", 0)
    assert chunk == "first\nsecond\n" and next_offset == 13
    _, tail, _ = runs.read_log("tr_disk", 6)
    assert tail == "second\n"
