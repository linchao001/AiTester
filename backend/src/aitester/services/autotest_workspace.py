"""自动化仓库工作区：克隆/更新仓库，并在其中准备 Python 执行环境。

工作区落 ``<root>/<project_id>/repo``，venv 落 ``repo/.venv``（仓库 .gitignore 已忽略），
执行目录取项目档案里的 ``workdir`` 子目录。依赖安装按以下顺序探测：
自定义安装指令 → ``uv.lock`` → ``requirements.txt`` → ``pyproject.toml`` → 无依赖跳过安装，
因此不再强制仓库根必须有 ``requirements.txt``。准备过程逐行写日志，失败抛
WorkspaceError，由 run 服务落成失败记录。同一项目用进程内锁串行化。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aitester.services.autotest_project_config import DEFAULT_PYTHON_VERSION
from aitester.services.process_stream import (
    ProcessStopped,
    ProcessTimeout,
    build_venv_env,
    run_stream,
    venv_paths,
)

GIT_TIMEOUT = 300.0
INSTALL_TIMEOUT = 1800.0
# 依赖文件探测顺序：锁文件优先于清单文件，避免 uv 项目走纯 pip
DEP_FILE_ORDER = ("uv.lock", "requirements.txt", "pyproject.toml", "poetry.lock")

Emit = Callable[[str], None]


class WorkspaceError(RuntimeError):
    """工作区准备失败，run 服务把它写进 error 与日志。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class WorkspaceInfo:
    repo_dir: Path
    work_dir: Path
    venv_dir: Path
    commit: str
    deps_hash: str


@dataclass(frozen=True)
class InstallRequest:
    venv_dir: Path
    repo_dir: Path
    work_dir: Path
    kind: str  # custom / uv / requirements / pyproject / none
    install_command: str
    python_version: str


Installer = Callable[[InstallRequest, Emit, threading.Event | None], None]


def _profile(project: dict[str, Any]) -> tuple[str, str, str]:
    """从项目档案取 (workdir, install_command, python_version)，缺字段回落默认。"""
    workdir = str(project.get("workdir") or "").strip().replace("\\", "/").strip("/")
    install_command = str(project.get("install_command") or "").strip()
    python_version = str(project.get("python_version") or "").strip()
    if "python_version" not in project:
        python_version = DEFAULT_PYTHON_VERSION
    return workdir, install_command, python_version


class WorkspaceService:
    def __init__(self, root: Path, *, installer: Installer | None = None) -> None:
        self._root = root
        self._installer = installer or self._install_env
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def prepare(
        self,
        project: dict[str, Any],
        emit: Emit,
        *,
        cancel_event: threading.Event | None = None,
    ) -> WorkspaceInfo:
        project_id = str(project["id"])
        repo_url = str(project.get("repo_ssh") or "").strip()
        if not repo_url:
            raise WorkspaceError("项目还没有配置 git 仓库 SSH 链接")
        workdir, install_command, python_version = _profile(project)
        with self._lock(project_id):
            repo_dir = self._repo_dir(project_id)
            repo_dir.parent.mkdir(parents=True, exist_ok=True)
            self._sync_repo(repo_dir, repo_url, emit, cancel_event)
            commit = self._capture(
                repo_dir, ["rev-parse", "--short", "HEAD"], lambda _text: None
            ).strip()
            emit(f"[准备] 当前提交：{commit or '未知'}\n")
            work_dir = self._work_dir(repo_dir, workdir)
            if not work_dir.is_dir():
                raise WorkspaceError(
                    f"工作目录不存在：{workdir}（请检查项目的执行档案）"
                )
            if work_dir != repo_dir:
                emit(f"[准备] 执行目录：{work_dir}\n")
            deps = self._dep_files(repo_dir, work_dir)
            kind = self._install_kind(install_command, deps)
            deps_hash = self._fingerprint(
                repo_dir, deps, install_command, python_version
            )
            venv_dir = repo_dir / ".venv"
            _, venv_python = venv_paths(venv_dir)
            marker = venv_dir / ".deps.sha256"
            ready = (
                venv_python.exists()
                and marker.is_file()
                and marker.read_text(encoding="utf-8", errors="replace").strip()
                == deps_hash
            )
            if ready:
                emit("[准备] 执行环境已就绪，跳过安装。\n")
            else:
                emit("[准备] 准备执行环境……\n")
                self._installer(
                    InstallRequest(
                        venv_dir=venv_dir,
                        repo_dir=repo_dir,
                        work_dir=work_dir,
                        kind=kind,
                        install_command=install_command,
                        python_version=python_version,
                    ),
                    emit,
                    cancel_event,
                )
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(deps_hash, encoding="utf-8")
                emit("[准备] 执行环境准备完成。\n")
            return WorkspaceInfo(repo_dir, work_dir, venv_dir, commit, deps_hash)

    def status(self, project: dict[str, Any]) -> dict[str, Any]:
        """只读状态：准备过程中可能短暂看到 env_ready=False，属正常。"""
        project_id = str(project.get("id"))
        workdir, install_command, python_version = _profile(project)
        repo_dir = self._repo_dir(project_id)
        cloned = (repo_dir / ".git").exists()
        commit = ""
        if cloned:
            try:
                commit = self._capture(
                    repo_dir, ["rev-parse", "--short", "HEAD"], lambda _text: None
                ).strip()
            except WorkspaceError:
                commit = ""
        deps = self._dep_files(repo_dir, repo_dir / workdir if workdir else repo_dir)
        deps_hash = self._fingerprint(
            repo_dir, deps, install_command, python_version
        )
        venv_dir = repo_dir / ".venv"
        _, venv_python = venv_paths(venv_dir)
        marker = venv_dir / ".deps.sha256"
        env_ready = bool(
            venv_python.exists()
            and marker.is_file()
            and marker.read_text(encoding="utf-8", errors="replace").strip()
            == deps_hash
        )
        return {
            "repo_dir": str(repo_dir),
            "workdir": workdir,
            "cloned": cloned,
            "commit": commit,
            "env_ready": env_ready,
            "deps_hash": deps_hash,
            "python_version": python_version,
        }

    def relative_report(self, project: dict[str, Any], report_path: str) -> str:
        """把记录里的绝对报告路径折算成执行目录下的相对路径。

        zframe 的 ``--from-report`` 按进程 cwd 解析，而 cwd 是执行目录，
        所以重跑指令必须写相对路径；不在执行目录下时原样返回绝对路径。
        """
        if not report_path:
            return ""
        target = Path(report_path)
        try:
            return target.resolve().relative_to(self.work_dir(project).resolve()).as_posix()
        except (ValueError, OSError):
            return report_path

    def work_dir(self, project: dict[str, Any]) -> Path:
        """执行目录（只算路径，不触发克隆与安装）。"""
        workdir, _, _ = _profile(project)
        return self._work_dir(self._repo_dir(str(project["id"])), workdir)

    def _lock(self, project_id: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(project_id)
            if lock is None:
                lock = self._locks[project_id] = threading.Lock()
            return lock

    def _repo_dir(self, project_id: str) -> Path:
        return self._root / project_id / "repo"

    def _work_dir(self, repo_dir: Path, workdir: str) -> Path:
        return repo_dir / workdir if workdir else repo_dir

    def _dep_files(self, repo_dir: Path, work_dir: Path) -> list[Path]:
        """执行目录优先，其次仓库根；同一文件名只取先命中的一份。"""
        bases: list[Path] = [work_dir]
        if work_dir != repo_dir:
            bases.append(repo_dir)
        found: list[Path] = []
        for base in bases:
            for name in DEP_FILE_ORDER:
                path = base / name
                if path.is_file() and path not in found:
                    found.append(path)
        return found

    def _install_kind(self, install_command: str, deps: Sequence[Path]) -> str:
        if install_command:
            return "custom"
        names = {path.name for path in deps}
        if "uv.lock" in names:
            return "uv"
        if "requirements.txt" in names:
            return "requirements"
        if "pyproject.toml" in names:
            return "pyproject"
        return "none"

    def _fingerprint(
        self,
        repo_dir: Path,
        deps: Sequence[Path],
        install_command: str,
        python_version: str,
    ) -> str:
        """依赖指纹：安装方式 + Python 版本 + 依赖文件内容，任一变化即重装。"""
        digest = hashlib.sha256()
        digest.update(f"install={install_command}\npython={python_version}\n".encode())
        for path in deps:
            try:
                label = path.relative_to(repo_dir).as_posix()
            except ValueError:
                label = path.name
            digest.update(label.encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
        return digest.hexdigest()

    def _sync_repo(
        self,
        repo_dir: Path,
        repo_url: str,
        emit: Emit,
        cancel_event: threading.Event | None,
    ) -> None:
        is_repo = (repo_dir / ".git").exists()
        if is_repo:
            current = self._capture(
                repo_dir, ["remote", "get-url", "origin"], emit, check=False
            ).strip()
            if current and current != repo_url:
                emit(f"[准备] 仓库地址已变更（{current} → {repo_url}），重新克隆……\n")
                self._remove_tree(repo_dir)
                is_repo = False
        if is_repo:
            emit("[准备] 更新仓库……\n")
            self._run_git(
                repo_dir, ["fetch", "--prune", "origin"], emit, GIT_TIMEOUT, cancel_event
            )
            self._run_git(
                repo_dir, ["reset", "--hard", "@{upstream}"], emit, GIT_TIMEOUT, cancel_event
            )
            return
        if repo_dir.exists():
            raise WorkspaceError(
                f"工作区 {repo_dir} 不是有效的 git 仓库，请清理该目录后重试"
            )
        emit(f"[准备] 克隆仓库 {repo_url}\n")
        self._run(
            ["git", "clone", "--depth", "1", repo_url, str(repo_dir)],
            cwd=self._root,
            emit=emit,
            timeout=GIT_TIMEOUT,
            env=self._git_env(),
            cancel_event=cancel_event,
        )

    def _capture(
        self,
        cwd: Path,
        args: list[str],
        emit: Emit,
        *,
        check: bool = True,
        timeout: float = GIT_TIMEOUT,
    ) -> str:
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise WorkspaceError(f"git {args[0]} 超时（>{timeout:.0f}s）") from exc
        if proc.stdout:
            emit(proc.stdout)
        if proc.stderr:
            emit(proc.stderr)
        if check and proc.returncode != 0:
            raise WorkspaceError(f"git {args[0]} 失败（exit={proc.returncode}）")
        return proc.stdout or ""

    def _run_git(
        self,
        cwd: Path,
        args: list[str],
        emit: Emit,
        timeout: float,
        cancel_event: threading.Event | None,
    ) -> None:
        self._run(
            ["git", *args],
            cwd=cwd,
            emit=emit,
            timeout=timeout,
            env=self._git_env(),
            cancel_event=cancel_event,
        )

    def _run(
        self,
        command: str | Sequence[str],
        *,
        cwd: Path,
        emit: Emit,
        timeout: float,
        env: dict[str, str] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        try:
            code = run_stream(
                command,
                cwd=cwd,
                emit=emit,
                timeout=timeout,
                env=env,
                cancel_event=cancel_event,
            )
        except ProcessStopped as exc:
            raise WorkspaceError(str(exc)) from exc
        except ProcessTimeout as exc:
            raise WorkspaceError(str(exc)) from exc
        if code != 0:
            if isinstance(command, str):
                label = command.strip().split()[0] if command.strip() else "安装指令"
            else:
                label = command[0]
            raise WorkspaceError(f"{label} 失败（exit={code}）")

    def _git_env(self) -> dict[str, str]:
        env = dict(os.environ)
        # 服务进程不能停在校验/密码提示上：BatchMode 让 SSH 直接失败并回传原因
        env["GIT_TERMINAL_PROMPT"] = "0"
        env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
        return env

    def _remove_tree(self, path: Path) -> None:
        try:
            shutil.rmtree(path)
        except OSError as exc:
            raise WorkspaceError(f"清理旧工作区失败：{exc}") from exc

    def _ensure_venv(
        self,
        venv_dir: Path,
        work_dir: Path,
        python_version: str,
        emit: Emit,
        cancel_event: threading.Event | None,
    ) -> Path:
        _, venv_python = venv_paths(venv_dir)
        if venv_python.exists():
            return venv_python
        uv = shutil.which("uv")
        if uv:
            label = python_version or "默认版本"
            emit(f"[准备] 使用 uv 创建 Python {label} 虚拟环境……\n")
            command = [uv, "venv"]
            if python_version:
                command += ["--python", python_version]
            command.append(str(venv_dir))
            try:
                code = run_stream(
                    command,
                    cwd=work_dir,
                    emit=emit,
                    timeout=INSTALL_TIMEOUT,
                    cancel_event=cancel_event,
                )
            except ProcessStopped as exc:
                raise WorkspaceError(str(exc)) from exc
            except ProcessTimeout as exc:
                raise WorkspaceError(str(exc)) from exc
            if code == 0 and venv_python.exists():
                return venv_python
            emit("[准备] uv 创建环境失败，回退到本机 Python。\n")
            shutil.rmtree(venv_dir, ignore_errors=True)
        emit("[准备] 使用本机 Python 创建虚拟环境……\n")
        self._run(
            [sys.executable, "-m", "venv", str(venv_dir)],
            cwd=work_dir,
            emit=emit,
            timeout=INSTALL_TIMEOUT,
            cancel_event=cancel_event,
        )
        if not venv_python.exists():
            raise WorkspaceError("创建虚拟环境失败：未找到虚拟环境里的 python")
        return venv_python

    def _install_env(
        self,
        request: InstallRequest,
        emit: Emit,
        cancel_event: threading.Event | None,
    ) -> None:
        venv_python = self._ensure_venv(
            request.venv_dir,
            request.work_dir,
            request.python_version,
            emit,
            cancel_event,
        )
        if request.kind == "none" or (
            request.kind not in ("custom", "uv", "requirements", "pyproject")
        ):
            emit("[准备] 未发现依赖文件，跳过安装。\n")
            return
        env = build_venv_env(request.venv_dir)
        if request.kind == "custom":
            emit(f"[准备] 执行安装指令：{request.install_command}\n")
            self._run(
                request.install_command,
                cwd=request.work_dir,
                emit=emit,
                timeout=INSTALL_TIMEOUT,
                env=env,
                cancel_event=cancel_event,
            )
            return
        uv = shutil.which("uv")
        deps = self._dep_files(request.repo_dir, request.work_dir)
        names = {path.name for path in deps}
        if request.kind == "uv" and uv:
            # uv sync 要在锁文件所属项目目录执行；依赖仍装进工作区固定的 .venv
            uv_lock = next(
                (path for path in deps if path.name == "uv.lock"), None
            )
            project_dir = (
                uv_lock.parent
                if uv_lock is not None
                and (uv_lock.parent / "pyproject.toml").is_file()
                else request.work_dir
            )
            env = dict(env)
            env["UV_PROJECT_ENVIRONMENT"] = str(request.venv_dir)
            emit("[准备] 使用 uv sync 安装依赖……\n")
            self._run(
                [uv, "sync", "--frozen"],
                cwd=project_dir,
                emit=emit,
                timeout=INSTALL_TIMEOUT,
                env=env,
                cancel_event=cancel_event,
            )
            return
        if request.kind == "uv":
            # 有 uv.lock 但没有 uv：退到清单文件，避免直接报错
            if "requirements.txt" in names:
                request = InstallRequest(
                    request.venv_dir,
                    request.repo_dir,
                    request.work_dir,
                    "requirements",
                    "",
                    request.python_version,
                )
            elif "pyproject.toml" in names:
                request = InstallRequest(
                    request.venv_dir,
                    request.repo_dir,
                    request.work_dir,
                    "pyproject",
                    "",
                    request.python_version,
                )
            else:
                raise WorkspaceError("需要 uv 才能按 uv.lock 安装依赖，请在本机安装 uv")
        if request.kind == "requirements":
            target = next(
                (path for path in deps if path.name == "requirements.txt"),
                request.work_dir / "requirements.txt",
            )
            command = (
                [uv, "pip", "install", "--python", str(venv_python), "-r", str(target)]
                if uv
                else [str(venv_python), "-m", "pip", "install", "-r", str(target)]
            )
            emit("[准备] 按 requirements.txt 安装依赖……\n")
            self._run(
                command,
                cwd=request.work_dir,
                emit=emit,
                timeout=INSTALL_TIMEOUT,
                env=env,
                cancel_event=cancel_event,
            )
            return
        # pyproject：在清单文件所在目录做可编辑安装
        pyproject = next(
            (path for path in deps if path.name == "pyproject.toml"), None
        )
        target_dir = pyproject.parent if pyproject is not None else request.work_dir
        command = (
            [uv, "pip", "install", "--python", str(venv_python), "-e", str(target_dir)]
            if uv
            else [str(venv_python), "-m", "pip", "install", "-e", str(target_dir)]
        )
        emit("[准备] 按 pyproject.toml 安装依赖……\n")
        self._run(
            command,
            cwd=request.work_dir,
            emit=emit,
            timeout=INSTALL_TIMEOUT,
            env=env,
            cancel_event=cancel_event,
        )
