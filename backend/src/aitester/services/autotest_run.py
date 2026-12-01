"""自动化测试执行：在平台本机的托管工作区里跑指令，设备只作为 ``--ip`` 目标。

执行链路：准备/更新仓库 → 安装或复用 venv → 在本机执行指令，输出实时写日志。
项目不再保存执行指令，指令随每次请求传入；设备只参与直接执行的 ``--ip`` 拼接，
真正的 pytest 进程跑在 AiTester 所在机器上（与 zhb-api-auto 的 CI 一致）。

记录口径沿用部署任务：摘要落 ``run_dir/records.json``，完整日志落
``run_dir/logs/<run_id>.log``；读侧按字符偏移增量取。进程重启时未结束的记录
统一标被终止。同一项目同时只跑一个 run，后来的排队等前一个结束再自动开始，
避免互相污染工作区。

结果状态只有四态：pending（未开始）/ running（进行中）/ finished（已完成）/
terminated（被终止）。执行失败也算 completed——失败信息留在 ``error`` 与
``exit_code`` 上，徽标不细分成功失败。
"""

from __future__ import annotations

import copy
import json
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aitester.services.autotest_project_config import TestProjectService
from aitester.services.autotest_workspace import WorkspaceService
from aitester.services.device_config import DeviceService
from aitester.services.device_probe import host_of
from aitester.services.junit_report import parse_junit
from aitester.services.log_buffer import LogBuffer
from aitester.services.model_config import ConfigNotFoundError
from aitester.services.process_stream import build_venv_env, run_stream
from aitester.storage import FileJsonConfigRepository

RUN_MODES = ("direct", "custom")
RUN_STATUSES = ("pending", "running", "finished", "terminated")
# 未开始与进行中都属于「没结束」：不能删除，只能先停止
UNSETTLED_STATUSES = ("pending", "running")
# 旧记录只有 succeeded / failed / stopped，读侧统一折进四态
LEGACY_STATUS = {
    "succeeded": "finished",
    "failed": "finished",
    "stopped": "terminated",
}
_IPV4_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b"
)


def _extract_ip(command: str) -> str:
    """优先取 --ip 的值，否则取指令里第一个 IPv4；没有则返回空串。"""
    match = re.search(r"--ip(?:=|\s+)(\S+)", command)
    if match:
        value = match.group(1).strip("'\"")
        if _IPV4_RE.fullmatch(value):
            return value
    found = _IPV4_RE.search(command)
    return found.group(0) if found else ""


def _strip_from_report(command: str) -> str:
    """去掉已有的 --from-report 及其取值，重跑时按本次报告重新拼。"""
    return re.sub(r"\s--from-report(?:=|\s+)(\"[^\"]*\"|'[^']*'|\S+)", "", command).strip()


def rerun_command(command: str, report_ref: str) -> str:
    """在完整执行指令上追加 --from-report，只重跑报告里的失败用例。

    zframe 的口径是 ``pytest -q --from-report <report.html 或 run 目录>``；
    原指令若已带该参数，先剥掉再按本次报告重拼，避免两次选例互相打架。
    """
    base = _strip_from_report((command or "").strip())
    if not base:
        raise TestRunError("原执行记录没有保存执行指令，无法按报告重跑")
    if not report_ref:
        raise TestRunError("该执行没有生成测试报告，无法按报告重跑失败用例")
    return f'{base} --from-report "{report_ref}"'


class TestRunError(RuntimeError):
    """执行请求校验失败，交互层映射 400，detail 面向用户且可照做。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class TestRunNotRunningError(TestRunError):
    """停止一个已经结束的任务，交互层映射 409。"""


class TestRunRunningError(TestRunError):
    """删除一个未结束的任务，交互层映射 409。"""


def _with_junit(
    command: str, work_dir: Path, run_id: str, junit_path: str = ""
) -> tuple[str, Path | None]:
    """确定本次的 JUnit 输出路径；pytest 命令没写时自动追加 --junitxml。

    项目档案配置的 ``junit_path`` 优先于默认的 ``reports/junit-<run_id>.xml``；
    非 pytest 指令只在配置了路径时尝试解析，不擅自追加参数。
    """
    match = re.search(r"--junitxml(?:=|\s+)(\S+)", command)
    if match:
        raw = match.group(1).strip("'\"")
        path = Path(raw)
        return command, path if path.is_absolute() else work_dir / path
    configured = (junit_path or "").strip()
    if "pytest" not in command:
        return (command, work_dir / configured) if configured else (command, None)
    rel = configured or f"reports/junit-{run_id}.xml"
    return f'{command} --junitxml="{rel}"', work_dir / rel


@dataclass
class TestRun:
    run_id: str
    project_id: str
    project_name: str
    device_id: str
    device_name: str
    host: str
    repo_ssh: str
    command: str
    mode: str = "direct"  # direct / custom
    status: str = "pending"  # pending / running / finished / terminated
    error: str = ""
    exit_code: int | None = None
    git_commit: str = ""
    report_path: str = ""
    total_cases: int = 0
    passed_cases: int = 0
    failed_cases: int = 0
    skipped_cases: int = 0
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    # 日志分块累积：`log += line` 在大输出下是 O(n²) 复制（老实现每行复制整份日志，
    # 跑几分钟就把服务线程钉死）。LogBuffer 追加 O(1)，按偏移只取增量。
    _log: LogBuffer = field(default_factory=LogBuffer, repr=False)

    @property
    def log(self) -> str:
        return self._log.text

    def append_log(self, text: str) -> None:
        self._log.append(text)

    def log_from(self, offset: int) -> str:
        return self._log.from_offset(offset)

    def record(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "project_id": self.project_id,
            "project_name": self.project_name,
            "device_id": self.device_id,
            "device_name": self.device_name,
            "host": self.host,
            "repo_ssh": self.repo_ssh,
            "command": self.command,
            "mode": self.mode,
            "status": self.status,
            "error": self.error,
            "exit_code": self.exit_code,
            "git_commit": self.git_commit,
            "report_path": self.report_path,
            "total_cases": self.total_cases,
            "passed_cases": self.passed_cases,
            "failed_cases": self.failed_cases,
            "skipped_cases": self.skipped_cases,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class TestRunService:
    def __init__(
        self,
        projects: TestProjectService,
        devices: DeviceService,
        *,
        workspace: WorkspaceService | None = None,
        executor: Callable[
            [TestRun, dict[str, Any], dict[str, Any] | None, threading.Event], None
        ] | None = None,
        run_dir: Path | None = None,
        timeout: float | None = None,
    ) -> None:
        self._projects = projects
        self._devices = devices
        self._workspace = workspace
        self._executor = executor
        self._timeout = timeout
        self._runs: dict[str, TestRun] = {}
        # project_id -> 当前在跑的 run_id；同项目后来的 run 排进 _queue 等它结束
        self._active_projects: dict[str, str] = {}
        self._queue: dict[str, list[str]] = {}
        self._payloads: dict[str, tuple[dict[str, Any], dict[str, Any] | None]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._stop_requested: set[str] = set()
        self._lock = threading.Lock()
        self._run_dir = run_dir
        self._repo = (
            FileJsonConfigRepository(run_dir / "records.json")
            if run_dir is not None
            else None
        )
        self._log_dir = run_dir / "logs" if run_dir is not None else None
        self._records: list[dict[str, Any]] = self._load_records()

    def _load_records(self) -> list[dict[str, Any]]:
        if self._repo is None:
            return []
        raw = self._repo.load()
        items = raw.get("records") if isinstance(raw, dict) else None
        records: list[dict[str, Any]] = []
        interrupted = False
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or not item.get("run_id"):
                continue
            status = str(item.get("status") or "finished")
            status = LEGACY_STATUS.get(status, status)
            if status not in RUN_STATUSES:
                status = "finished"
            mode = str(item.get("mode") or "direct")
            if mode not in RUN_MODES:
                mode = "direct"
            record = {
                "run_id": str(item.get("run_id")),
                "project_id": str(item.get("project_id") or ""),
                "project_name": str(item.get("project_name") or ""),
                "device_id": str(item.get("device_id") or ""),
                "device_name": str(item.get("device_name") or ""),
                "host": str(item.get("host") or ""),
                "repo_ssh": str(item.get("repo_ssh") or ""),
                "command": str(item.get("command") or ""),
                "mode": mode,
                "status": status,
                "error": str(item.get("error") or ""),
                "exit_code": item.get("exit_code"),
                "git_commit": str(item.get("git_commit") or ""),
                "report_path": str(item.get("report_path") or ""),
                "total_cases": int(item.get("total_cases") or 0),
                "passed_cases": int(item.get("passed_cases") or 0),
                "failed_cases": int(item.get("failed_cases") or 0),
                "skipped_cases": int(item.get("skipped_cases") or 0),
                "started_at": float(item.get("started_at") or 0.0),
                "finished_at": item.get("finished_at"),
            }
            if record["status"] in UNSETTLED_STATUSES:
                record["status"] = "terminated"
                record["error"] = record["error"] or "服务重启，执行任务被终止"
                record["finished_at"] = time.time()
                interrupted = True
            records.append(record)
        if interrupted:
            self._repo.save({"version": 1, "records": records})
        return records

    def _save_records(self) -> None:
        if self._repo is not None:
            self._repo.save({"version": 1, "records": self._records})

    def list_records(self, project_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            rows = [
                copy.deepcopy(r) for r in self._records
                if not project_id or r["project_id"] == project_id
            ]
        rows.sort(key=lambda r: r["started_at"], reverse=True)
        return rows

    def start(
        self,
        project_id: str,
        device_id: str,
        command: str,
        mode: str = "direct",
    ) -> TestRun:
        clean_mode = (mode or "direct").strip()
        if clean_mode not in RUN_MODES:
            raise TestRunError("执行方式不正确，只能是 direct 或 custom")
        try:
            project = self._projects.get(project_id)
        except ConfigNotFoundError as exc:
            raise TestRunError(f"未知测试项目「{project_id}」") from exc

        # 请求没带指令时回退项目档案的默认指令，支持一键执行
        clean_command = (
            (command or "").strip() or str(project.get("command") or "").strip()
        )
        if not clean_command:
            raise TestRunError("请在项目档案里配置默认指令，或本次填写指令")

        device: dict[str, Any] | None = None
        host = ""
        if clean_mode == "direct":
            if not device_id:
                raise TestRunError("请选择执行设备")
            try:
                device = self._devices.get(device_id)
            except ConfigNotFoundError as exc:
                raise TestRunError(f"未知设备「{device_id}」") from exc
            host = host_of(device["addr"])
        else:
            ip = _extract_ip(clean_command)
            if ip:
                host = ip
                device = next(
                    (
                        d for d in self._devices.list_devices()
                        if host_of(d["addr"]) == ip
                    ),
                    None,
                )
        if host:
            clean_command = clean_command.replace("{ip}", host)

        run = TestRun(
            run_id=f"tr_{uuid.uuid4().hex[:12]}",
            project_id=project["id"],
            project_name=project["name"],
            device_id=device["id"] if device else "",
            device_name=device["name"] if device else "",
            host=host,
            repo_ssh=project["repo_ssh"],
            command=clean_command,
            mode=clean_mode,
        )
        cancel_event = threading.Event()
        with self._lock:
            self._cancel_events[run.run_id] = cancel_event
            self._runs[run.run_id] = run
            self._payloads[run.run_id] = (project, device)
            self._queue.setdefault(run.project_id, []).append(run.run_id)
            self._records.append(run.record())
            self._save_records()
        self._dispatch(run.project_id)
        return run

    def rerun_failed(self, run_id: str) -> TestRun:
        """按该次执行的报告重跑失败用例：新建一条执行记录，指令追加 --from-report。"""
        record = self.get_record(run_id)
        try:
            project = self._projects.get(record["project_id"])
        except ConfigNotFoundError as exc:
            raise TestRunError(
                f"原执行记录关联的项目「{record['project_name'] or record['project_id']}」"
                "已不存在，无法重跑"
            ) from exc
        if not record.get("report_path"):
            raise TestRunError("该执行没有生成测试报告，无法按报告重跑失败用例")
        if not project.get("rerun_failed"):
            raise TestRunError("该项目未开启「重跑失败用例」，请先在项目档案里开启")
        report_ref = str(record["report_path"])
        if self._workspace is not None:
            report_ref = self._workspace.relative_report(project, report_ref)
        return self.start(
            record["project_id"],
            str(record.get("device_id") or ""),
            rerun_command(str(record.get("command") or ""), report_ref),
            str(record.get("mode") or "direct"),
        )

    def _dispatch(self, project_id: str) -> None:
        """项目空闲时取队首开始执行；已有 run 在跑就继续排队（未开始）。"""
        while True:
            with self._lock:
                if project_id in self._active_projects:
                    return
                queue = self._queue.get(project_id)
                if not queue:
                    self._queue.pop(project_id, None)
                    return
                run_id = queue.pop(0)
                if not queue:
                    self._queue.pop(project_id, None)
                run = self._runs.get(run_id)
                if run is None or run.status != "pending":
                    continue
                run.status = "running"
                self._active_projects[project_id] = run_id
                self._sync_record(run)
                payload = self._payloads.pop(run_id, None)
                event = self._cancel_events[run_id]
                self._save_records()
            project, device = payload if payload else ({"id": run.project_id}, None)
            threading.Thread(
                target=self._run,
                args=(run, project, device, event),
                daemon=True,
            ).start()
            return

    def _sync_record(self, run: TestRun) -> None:
        """内存态回写记录行；调用方须持锁。"""
        for record in self._records:
            if record["run_id"] == run.run_id:
                record.update(run.record())
                break

    def stop(self, run_id: str) -> None:
        dequeued = False
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                raise KeyError(run_id)
            if run.status not in UNSETTLED_STATUSES:
                raise TestRunNotRunningError("该执行已经结束")
            if run.status == "pending":
                # 还没开始就不必等线程：直接出队并落被终止
                self._dequeue(run.run_id)
                self._payloads.pop(run_id, None)
                self._finish_locked(run, "terminated", "已手动停止")
                self._save_records()
                dequeued = True
            else:
                event = self._cancel_events.get(run_id)
                already = event.is_set() if event is not None else False
                self._stop_requested.add(run_id)
                if event is not None:
                    event.set()
        if dequeued:
            self._append(run, "\n[已终止] 用户手动停止执行。\n")
        elif not already:
            self._append(run, "\n[停止] 收到停止请求，正在终止执行……\n")

    def _dequeue(self, run_id: str) -> None:
        """把 run 从待执行队列里摘掉；调用方须持锁。"""
        for project_id, queue in list(self._queue.items()):
            if run_id in queue:
                queue.remove(run_id)
                if not queue:
                    self._queue.pop(project_id, None)
                return

    def snapshot(self, run_id: str, offset: int = 0) -> tuple[TestRun, str]:
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                raise KeyError(run_id)
            return run, run.log_from(offset)

    def read_log(self, run_id: str, offset: int = 0) -> tuple[dict[str, Any], str, int]:
        with self._lock:
            record = next((r for r in self._records if r["run_id"] == run_id), None)
            if record is None:
                raise KeyError(run_id)
            snapshot = copy.deepcopy(record)
            run = self._runs.get(run_id)
            if run is not None:
                # 运行期一律读内存分块：老实现每次轮询都整份 read_text 落盘日志，
                # 日志涨到几 MB 后每秒一次的全文读会把这个端点拖成瓶颈。
                return snapshot, run.log_from(offset), len(run._log)
            text = ""
            if self._log_dir is not None:
                path = self._log_dir / f"{run_id}.log"
                if path.exists():
                    # 进程重启后记录只剩磁盘日志：只读一次，按字符偏移切片
                    text = path.read_text(encoding="utf-8", errors="replace")
            return snapshot, text[max(0, offset):], len(text)

    def get_record(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            record = next((r for r in self._records if r["run_id"] == run_id), None)
            if record is None:
                raise KeyError(run_id)
            return copy.deepcopy(record)

    def delete(self, run_id: str) -> None:
        with self._lock:
            record = next((r for r in self._records if r["run_id"] == run_id), None)
            if record is None:
                raise KeyError(run_id)
            if record["status"] in UNSETTLED_STATUSES:
                raise TestRunRunningError("执行中的任务不能删除，请先停止")
            self._records.remove(record)
            self._runs.pop(run_id, None)
            self._payloads.pop(run_id, None)
            self._save_records()
        self._delete_log(run_id)

    def delete_many(self, run_ids: list[str]) -> tuple[int, int]:
        """删除选中的已结束记录，返回 (删除数, 跳过执行中数量)。"""
        wanted = {rid for rid in run_ids if rid}
        if not wanted:
            raise TestRunError("请选择要删除的执行记录")
        deleted_ids: list[str] = []
        skipped = 0
        with self._lock:
            remaining: list[dict[str, Any]] = []
            for record in self._records:
                rid = record["run_id"]
                if rid not in wanted:
                    remaining.append(record)
                elif record["status"] in UNSETTLED_STATUSES:
                    skipped += 1
                    remaining.append(record)
                else:
                    deleted_ids.append(rid)
                    self._runs.pop(rid, None)
                    self._payloads.pop(rid, None)
            self._records = remaining
            self._save_records()
        for rid in deleted_ids:
            self._delete_log(rid)
        return len(deleted_ids), skipped

    def _delete_log(self, run_id: str) -> None:
        if self._log_dir is None:
            return
        try:
            (self._log_dir / f"{run_id}.log").unlink(missing_ok=True)
        except OSError:
            pass

    def _run(
        self,
        run: TestRun,
        project: dict[str, Any],
        device: dict[str, Any] | None,
        cancel_event: threading.Event,
    ) -> None:
        try:
            if self._executor is not None:
                self._executor(run, project, device, cancel_event)
            else:
                self._execute(run, project, cancel_event)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落日志并终止，不能冒到线程外
            with self._lock:
                stopped = run.run_id in self._stop_requested
            if stopped:
                self._append(run, "\n[已终止] 用户手动停止执行。\n")
                self._finish(run, "terminated", "已手动停止")
            else:
                self._append(run, f"\n[失败] {exc}\n")
                self._finish(run, "finished", str(exc))
            return
        self._finish(run, "finished")

    def _finish(self, run: TestRun, status: str, error: str = "") -> None:
        with self._lock:
            self._finish_locked(run, status, error)
            self._save_records()
        # 前一个结束后放行同项目排队的下一个
        self._dispatch(run.project_id)

    def _finish_locked(self, run: TestRun, status: str, error: str = "") -> None:
        """落终态并释放项目占用；调用方须持锁。"""
        run.status = status
        run.error = error
        run.finished_at = time.time()
        self._sync_record(run)
        if self._active_projects.get(run.project_id) == run.run_id:
            self._active_projects.pop(run.project_id, None)
        self._cancel_events.pop(run.run_id, None)
        self._stop_requested.discard(run.run_id)

    def _append(self, run: TestRun, text: str) -> None:
        clean = text.replace("\r\n", "\n").replace("\r", "\n")
        with self._lock:
            run.append_log(clean)
            if self._log_dir is not None:
                self._log_dir.mkdir(parents=True, exist_ok=True)
                path = self._log_dir / f"{run.run_id}.log"
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(clean)

    def _execute(
        self, run: TestRun, project: dict[str, Any], cancel_event: threading.Event
    ) -> None:
        if self._workspace is None:
            raise RuntimeError("执行工作区未配置")
        if cancel_event.is_set():
            raise RuntimeError("已手动停止")
        emit = lambda text: self._append(run, text)
        emit(f"\n[执行] 目标设备：{run.host or '无（自定义指令）'}\n")
        info = self._workspace.prepare(project, emit, cancel_event=cancel_event)
        run.git_commit = info.commit
        if cancel_event.is_set():
            raise RuntimeError("已手动停止")
        emit(f"[执行] 工作目录：{info.work_dir}\n")
        command, junit_path = _with_junit(
            run.command,
            info.work_dir,
            run.run_id,
            str(project.get("junit_path") or ""),
        )
        if command != run.command:
            emit("[执行] 已自动追加 JUnit 输出。\n")
        if junit_path is not None:
            junit_path.parent.mkdir(parents=True, exist_ok=True)
        emit(f"[执行] $ {command}\n")
        env = build_venv_env(info.venv_dir)
        extra_env = {
            str(key): str(value)
            for key, value in (project.get("env_vars") or {}).items()
        }
        if extra_env:
            emit("[执行] 注入环境变量：" + ", ".join(sorted(extra_env)) + "\n")
            env.update(extra_env)
        timeout = project.get("timeout")
        if timeout is None:
            timeout = self._timeout
        timeout = float(timeout) if timeout else None
        try:
            code = run_stream(
                command,
                cwd=info.work_dir,
                emit=emit,
                timeout=timeout,
                env=env,
                cancel_event=cancel_event,
            )
        finally:
            run.report_path = self._latest_report(
                info.work_dir, str(project.get("report_entry") or "")
            )
            if junit_path is not None:
                counts = parse_junit(junit_path)
                if counts:
                    run.total_cases = counts["total"]
                    run.passed_cases = counts["passed"]
                    run.failed_cases = counts["failed"]
                    run.skipped_cases = counts["skipped"]
        run.exit_code = code
        if code != 0:
            raise RuntimeError(f"执行失败（exit={code}）")
        emit("\n执行完成。\n")

    def _latest_report(self, work_dir: Path, report_entry: str = "") -> str:
        """优先用项目档案的报告入口；否则回退 ZFrame 的 reports/latest.json。"""
        entry = (report_entry or "").strip()
        if entry:
            candidate = work_dir / entry
            if candidate.is_file():
                return str(candidate)
        latest = work_dir / "reports" / "latest.json"
        try:
            data = json.loads(latest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        if not isinstance(data, dict):
            return ""
        html = str(data.get("html") or "")
        absolute = str(data.get("absolute") or "")
        if absolute:
            base = Path(absolute)
            return str(base / html) if html else str(base)
        rel = str(data.get("path") or "")
        if rel:
            base = work_dir / "reports" / rel
            return str(base / html) if html else str(base)
        return ""
