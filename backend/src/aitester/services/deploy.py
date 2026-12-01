"""环境部署任务：SSH 到设备上清场、下载安装包、解压并执行 setup.sh，日志实时可读。

命令序列对齐 zhb-api-auto/script/install_zhb.py：
  1. 准备远程目录 /data2/zhb（存在则清空）
  2. /etc/hosts 写 pkgs 域名映射
  3. wget -c / curl -C - 断点续传下载安装包
  4. tar 解压
  5. 定位 setup.sh 并 sudo 执行
SSH 账号按设备类型取默认值（``DEVICE_SSH_DEFAULTS``）。

每个任务在独立线程里跑（paramiko 是阻塞库）；日志写入任务对象，读侧按字符偏移增量取，
前端轮询即可拿到实时输出。任务摘要持久化在 ``deploy_dir/records.json``，完整日志落在
``deploy_dir/logs/<task_id>.log``，页面刷新或进程重启后仍可回看部署记录。
"""

from __future__ import annotations

import copy
import posixpath
import shlex
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import paramiko

from aitester.services.device_config import (
    DEVICE_SSH_DEFAULTS,
    SSH_PORT,
    DeviceService,
)
from aitester.services.device_probe import host_of
from aitester.services.log_buffer import LogBuffer
from aitester.services.model_config import ConfigNotFoundError
from aitester.storage import FileJsonConfigRepository

DEFAULT_REMOTE_DIR = "/data2/zhb"
DEFAULT_PKGS_HOST = "10.168.112.5"
DEFAULT_PKGS_DOMAIN = "pkgs.qifeng.ai"
DOWNLOAD_TIMEOUT = 7200.0
SETUP_TIMEOUT = 3600.0


class DeployError(RuntimeError):
    """部署请求校验失败，交互层映射 400，detail 面向用户且可照做。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def validate_package_url(url: str) -> str:
    """http/https 且路径里带文件名（与 install_zhb.py 的校验同口径）。"""
    value = (url or "").strip()
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise DeployError("请填写完整的安装包地址（http/https 开头）")
    filename = posixpath.basename(parsed.path.rstrip("/"))
    if not filename or filename in (".", ".."):
        raise DeployError("安装包地址缺少文件名，请填写到具体的安装包")
    return value


def package_filename(url: str) -> str:
    return posixpath.basename(urlparse(url).path.rstrip("/"))


def archive_stem(filename: str) -> str:
    for suffix in (".tar.gz", ".tgz", ".tar"):
        if filename.endswith(suffix):
            return filename[: -len(suffix)]
    return filename.rsplit(".", 1)[0] if "." in filename else filename


@dataclass
class DeployTask:
    task_id: str
    device_id: str
    device_name: str
    host: str
    package_url: str
    status: str = "running"  # running / succeeded / failed
    error: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    # 日志分块累积：`log += chunk` 在下载/安装的大输出下是 O(n²) 复制。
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
            "task_id": self.task_id,
            "device_id": self.device_id,
            "device_name": self.device_name,
            "host": self.host,
            "package_url": self.package_url,
            "status": self.status,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class DeployService:
    def __init__(
        self,
        devices: DeviceService,
        *,
        executor: Callable[[DeployTask, dict[str, Any]], None] | None = None,
        deploy_dir: Path | None = None,
        remote_dir: str = DEFAULT_REMOTE_DIR,
        pkgs_host: str = DEFAULT_PKGS_HOST,
        pkgs_domain: str = DEFAULT_PKGS_DOMAIN,
    ) -> None:
        self._devices = devices
        self._executor = executor or self._execute
        self._remote_dir = remote_dir
        self._pkgs_host = pkgs_host
        self._pkgs_domain = pkgs_domain
        self._tasks: dict[str, DeployTask] = {}
        self._lock = threading.Lock()
        # 部署记录持久化：records.json 存摘要，logs/<task_id>.log 存完整日志
        self._deploy_dir = deploy_dir
        self._repo = (
            FileJsonConfigRepository(deploy_dir / "records.json")
            if deploy_dir is not None
            else None
        )
        self._log_dir = deploy_dir / "logs" if deploy_dir is not None else None
        self._records: list[dict[str, Any]] = self._load_records()

    def _load_records(self) -> list[dict[str, Any]]:
        if self._repo is None:
            return []
        raw = self._repo.load()
        items = raw.get("records") if isinstance(raw, dict) else None
        records: list[dict[str, Any]] = []
        interrupted = False
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or not item.get("task_id"):
                continue
            record = {
                "task_id": str(item.get("task_id")),
                "device_id": str(item.get("device_id") or ""),
                "device_name": str(item.get("device_name") or ""),
                "host": str(item.get("host") or ""),
                "package_url": str(item.get("package_url") or ""),
                "status": str(item.get("status") or "failed"),
                "error": str(item.get("error") or ""),
                "started_at": float(item.get("started_at") or 0.0),
                "finished_at": item.get("finished_at"),
            }
            # 进程重启后不可能还有在跑的任务：统一标失败，避免记录永远停在「部署中」
            if record["status"] == "running":
                record["status"] = "failed"
                record["error"] = record["error"] or "服务重启，部署任务中断"
                record["finished_at"] = time.time()
                interrupted = True
            records.append(record)
        if interrupted:
            self._repo.save({"version": 1, "records": records})
        return records

    def _save_records(self) -> None:
        if self._repo is not None:
            self._repo.save({"version": 1, "records": self._records})

    def list_records(self, device_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            rows = [
                copy.deepcopy(r) for r in self._records
                if not device_id or r["device_id"] == device_id
            ]
        rows.sort(key=lambda r: r["started_at"], reverse=True)
        return rows

    def read_log(self, task_id: str, offset: int = 0) -> tuple[dict[str, Any], str, int]:
        with self._lock:
            record = next((r for r in self._records if r["task_id"] == task_id), None)
            if record is None:
                raise KeyError(task_id)
            snapshot = copy.deepcopy(record)
            task = self._tasks.get(task_id)
            if task is not None:
                # 运行期读内存分块，不再每次轮询整份 read_text 落盘日志
                return snapshot, task.log_from(offset), len(task._log)
            text = ""
            if self._log_dir is not None:
                path = self._log_dir / f"{task_id}.log"
                if path.exists():
                    text = path.read_text(encoding="utf-8", errors="replace")
            return snapshot, text[max(0, offset):], len(text)

    def start(self, device_ids: list[str], package_url: str) -> list[DeployTask]:
        url = validate_package_url(package_url)
        ids: list[str] = []
        for did in device_ids or []:
            if did and did not in ids:
                ids.append(did)
        if not ids:
            raise DeployError("请至少选择一台设备")
        devices: list[dict[str, Any]] = []
        for did in ids:
            try:
                devices.append(self._devices.get(did))
            except ConfigNotFoundError as exc:
                raise DeployError(f"未知设备「{did}」") from exc

        tasks: list[DeployTask] = []
        with self._lock:
            for device in devices:
                task = DeployTask(
                    task_id=f"dep_{uuid.uuid4().hex[:12]}",
                    device_id=device["id"],
                    device_name=device["name"],
                    host=host_of(device["addr"]),
                    package_url=url,
                )
                self._tasks[task.task_id] = task
                self._records.append(task.record())
                tasks.append(task)
            self._save_records()
        for task, device in zip(tasks, devices):
            threading.Thread(
                target=self._run, args=(task, device), daemon=True
            ).start()
        return tasks

    def snapshot(self, task_id: str, offset: int = 0) -> tuple[DeployTask, str]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(task_id)
            return task, task.log_from(offset)

    def _run(self, task: DeployTask, device: dict[str, Any]) -> None:
        try:
            self._executor(task, device)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落日志并终止，不能冒到线程外
            self._append(task, f"\n[失败] {exc}\n")
            self._finish(task, "failed", str(exc))
            return
        self._finish(task, "succeeded")

    def _finish(self, task: DeployTask, status: str, error: str = "") -> None:
        with self._lock:
            task.status = status
            task.error = error
            task.finished_at = time.time()
            for record in self._records:
                if record["task_id"] == task.task_id:
                    record.update(task.record())
                    break
            self._save_records()

    def _append(self, task: DeployTask, text: str) -> None:
        clean = text.replace("\r\n", "\n").replace("\r", "\n")
        with self._lock:
            task.append_log(clean)
            if self._log_dir is not None:
                self._log_dir.mkdir(parents=True, exist_ok=True)
                path = self._log_dir / f"{task.task_id}.log"
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(clean)

    def _execute(self, task: DeployTask, device: dict[str, Any]) -> None:
        kind = device["kind"]
        user, password = DEVICE_SSH_DEFAULTS.get(kind, ("", ""))
        if not user or not password:
            raise RuntimeError(f"设备类型 {kind} 缺少默认 SSH 账号")
        self._append(task, f"[1/5] 连接设备 {user}@{task.host}:{SSH_PORT}\n")
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=task.host,
                port=SSH_PORT,
                username=user,
                password=password,
                timeout=10.0,
                banner_timeout=10.0,
                auth_timeout=10.0,
                allow_agent=False,
                look_for_keys=False,
            )
            self._append(task, "[1/5] 连接成功，准备远程目录\n")
            self._run_stream(
                task, client,
                f"if [ -d {shlex.quote(self._remote_dir)} ]; then "
                f"find {shlex.quote(self._remote_dir)} -mindepth 1 -delete; "
                f"else mkdir -p {shlex.quote(self._remote_dir)} && "
                f"chown {shlex.quote(user)}:{shlex.quote(user)} "
                f"{shlex.quote(self._remote_dir)}; fi",
                timeout=600, sudo=True, password=password, label="清场",
            )

            self._append(task, "[2/5] 写入 pkgs 域名映射\n")
            entry = f"{self._pkgs_host} {self._pkgs_domain}"
            self._run_stream(
                task, client,
                f"grep -qF {shlex.quote(self._pkgs_domain)} /etc/hosts 2>/dev/null || "
                f"echo {shlex.quote(entry)} | tee -a /etc/hosts > /dev/null",
                timeout=120, sudo=True, password=password, label="hosts",
            )

            filename = package_filename(task.package_url)
            remote_tar = f"{self._remote_dir.rstrip('/')}/{filename}"
            self._append(task, f"[3/5] 下载安装包 {task.package_url}\n")
            self._run_stream(
                task, client,
                f"cd {shlex.quote(self._remote_dir)} && "
                "if command -v wget >/dev/null 2>&1; then "
                f"wget -c --progress=dot:giga -O {shlex.quote(filename)} "
                f"{shlex.quote(task.package_url)}; "
                "elif command -v curl >/dev/null 2>&1; then "
                f"curl -fL --retry 3 --connect-timeout 30 -C - "
                f"-o {shlex.quote(filename)} {shlex.quote(task.package_url)}; "
                "else echo '远程缺少 wget/curl，无法下载' >&2; exit 127; fi",
                timeout=DOWNLOAD_TIMEOUT, label="下载",
            )

            self._append(task, f"[4/5] 解压 {remote_tar}\n")
            self._run_stream(
                task, client,
                f"tar -xf {shlex.quote(remote_tar)} -C {shlex.quote(self._remote_dir)}",
                timeout=1800, label="解压",
            )

            stem = archive_stem(filename)
            preferred = f"{self._remote_dir.rstrip('/')}/{stem}/setup.sh"
            found = self._run_stream(
                task, client,
                f"if [ -f {shlex.quote(preferred)} ]; then echo {shlex.quote(preferred)}; "
                f"else find {shlex.quote(self._remote_dir)} -maxdepth 3 -type f "
                "-name setup.sh | head -n 1; fi",
                timeout=120, label="定位 setup.sh",
            )
            setup_path = found.strip().splitlines()[-1].strip() if found.strip() else ""
            if not setup_path:
                raise RuntimeError("解压后未找到 setup.sh")
            setup_dir = posixpath.dirname(setup_path)

            self._append(task, f"[5/5] 执行 setup.sh（{setup_dir}）\n")
            self._run_stream(
                task, client,
                f"cd {shlex.quote(setup_dir)} && bash setup.sh",
                timeout=SETUP_TIMEOUT, sudo=True, password=password, label="安装",
            )
            self._append(task, "\n部署完成。\n")
        finally:
            client.close()

    def _run_stream(
        self,
        task: DeployTask,
        client: paramiko.SSHClient,
        command: str,
        *,
        timeout: float,
        label: str,
        sudo: bool = False,
        password: str = "",
    ) -> str:
        """流式执行命令：边读边写日志，返回累计 stdout。"""
        if sudo:
            if password:
                inner = (
                    f"echo {shlex.quote(password)} | sudo -S -p '' "
                    f"bash -lc {shlex.quote(command)}"
                )
            else:
                inner = f"sudo -n bash -lc {shlex.quote(command)}"
        else:
            inner = command
        self._append(task, f"$ {label}\n")
        stdin, stdout, stderr = client.exec_command(inner, timeout=timeout)
        stdin.close()
        channel = stdout.channel
        channel.settimeout(None)
        deadline = time.monotonic() + timeout
        out: list[str] = []
        while True:
            if time.monotonic() > deadline:
                channel.close()
                raise RuntimeError(f"{label}超时（>{timeout:.0f}s）")
            progressed = False
            if channel.recv_ready():
                text = channel.recv(65535).decode("utf-8", errors="replace")
                out.append(text)
                self._append(task, text)
                progressed = True
            if channel.recv_stderr_ready():
                text = channel.recv_stderr(65535).decode("utf-8", errors="replace")
                self._append(task, text)
                progressed = True
            if channel.exit_status_ready():
                while channel.recv_ready():
                    text = channel.recv(65535).decode("utf-8", errors="replace")
                    out.append(text)
                    self._append(task, text)
                while channel.recv_stderr_ready():
                    self._append(
                        task,
                        channel.recv_stderr(65535).decode("utf-8", errors="replace"),
                    )
                break
            if not progressed:
                time.sleep(0.2)
        exit_code = int(channel.recv_exit_status())
        if exit_code != 0:
            raise RuntimeError(f"{label}失败（exit={exit_code}）")
        return "".join(out)
