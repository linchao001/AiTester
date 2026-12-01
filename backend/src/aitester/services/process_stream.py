"""本机进程执行：合并 stdout/stderr 流式回调，超时杀整棵进程树。

工作区准备（git / uv）与自动化执行（pytest / 自定义指令）共用这一段，
避免两处各写一遍读取循环与清理逻辑。
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

Emit = Callable[[str], None]


class ProcessTimeout(RuntimeError):
    """命令执行超时，调用方负责把它落进日志/记录。"""


class ProcessStopped(RuntimeError):
    """收到停止请求，进程树已被终止。"""


def venv_paths(venv_dir: Path) -> tuple[Path, Path]:
    """返回 (bin/Scripts 目录, python 可执行文件)。"""
    if os.name == "nt":
        return venv_dir / "Scripts", venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin", venv_dir / "bin" / "python"


def build_venv_env(venv_dir: Path) -> dict[str, str]:
    """把虚拟环境放到 PATH 最前，并钉住无缓冲 UTF-8 输出。"""
    bin_dir, _ = venv_paths(venv_dir)
    env = dict(os.environ)
    env["VIRTUAL_ENV"] = str(venv_dir)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _kill_tree(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _wait_quietly(process: subprocess.Popen[str]) -> None:
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def run_stream(
    command: str | Sequence[str],
    *,
    cwd: Path,
    emit: Emit,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    cancel_event: threading.Event | None = None,
) -> int:
    """执行命令并逐行回调输出，返回退出码；超时抛 ProcessTimeout。

    ``timeout`` 为 None 时不设截止时间，只受 ``cancel_event`` 约束。
    ``cancel_event`` 被置位时终止整棵进程树并抛 ProcessStopped。
    ``command`` 是字符串时走 shell（自定义指令），序列时直接 exec（git/uv）。
    """
    kwargs: dict = {
        "cwd": str(cwd),
        "env": dict(env) if env is not None else None,
        # 不继承服务端 stdin：交互式提示（密码、确认、pdb）会直接读到 EOF 失败，
        # 而不是把进程挂到超时或永久等待。
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    if isinstance(command, str):
        kwargs["shell"] = True
    process = subprocess.Popen(command, **kwargs)
    assert process.stdout is not None

    def pump() -> None:
        for line in iter(process.stdout.readline, ""):
            emit(line)

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    deadline = None if timeout is None else time.monotonic() + timeout
    try:
        while True:
            if (
                cancel_event is not None
                and cancel_event.is_set()
                and process.poll() is None
            ):
                _kill_tree(process)
                _wait_quietly(process)
                raise ProcessStopped("已手动停止")
            wait_for = 0.5
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _kill_tree(process)
                    _wait_quietly(process)
                    raise ProcessTimeout(f"命令执行超时（>{timeout:.0f}s）")
                wait_for = min(wait_for, remaining)
            try:
                code = process.wait(timeout=wait_for)
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        reader.join(timeout=5)
    return code
