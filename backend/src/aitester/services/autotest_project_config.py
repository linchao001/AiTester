"""自动化测试项目注册表：JSON 落盘为唯一真相，仓库只登记 SSH 链接。

项目是「测试代码仓库 + 执行档案」的登记项，创建时不克隆仓库、不接触 git；
执行档案（工作目录、默认指令、Python 版本、依赖安装、环境变量、超时、报告入口）
只描述怎么在本机准备与运行，默认值等价于 ZFrame/pytest 的既有行为。
校验失败抛 ``TestProjectConfigError``，交互层映射 400，detail 面向用户且可照做。
读侧与设备台账同口径：坏条目自愈丢弃、同名只留第一条、非法 id 重新生成；
执行档案里的单项非法值回落默认值，不因此丢掉整条项目。
"""

from __future__ import annotations

import copy
import re
import time
import uuid
from typing import Any
from urllib.parse import urlparse

from aitester.services.model_config import ConfigNotFoundError
from aitester.storage import JsonConfigRepository

ID_RE = re.compile(r"^tp_[0-9a-f]{8}$")
# 与 device_config 的 id 形状同口径；这里只校验形态，存在性由交互层查设备台账。
DEVICE_ID_RE = re.compile(r"^dev_[0-9a-f]{8}$")
NAME_MAX = 30
DESC_MAX = 200
REPO_MAX = 500
WORKDIR_MAX = 200
COMMAND_MAX = 1000
PATH_MAX = 300
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ENV_MAX_COUNT = 30
ENV_VALUE_MAX = 500
PY_VERSION_RE = re.compile(r"^3\.\d{1,2}$")
TIMEOUT_MIN = 60
# 超时留空/为空表示不限制；只约束有值时的最小秒数，不设上限
DEFAULT_PYTHON_VERSION = "3.12"
# scp 形式左半边的 [user@]host：域名 / IPv4 / 带方括号的 IPv6
HOST_RE = re.compile(
    r"^(?:[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\])$"
)
REPO_EXAMPLE = "例如 git@github.com:org/repo.git 或 ssh://git@host:22/org/repo.git"


class TestProjectConfigError(RuntimeError):
    """测试项目配置校验失败，交互层映射 400，detail 面向用户且可照做。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def _new_id(existing: list[dict[str, Any]]) -> str:
    ids = {str(p.get("id")) for p in existing}
    while True:
        pid = f"tp_{uuid.uuid4().hex[:8]}"
        if pid not in ids:
            return pid


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _validate_repo_ssh(repo: str) -> str:
    """只认 SSH 仓库地址：``ssh://`` URL 或 ``[user@]host:path`` 的 scp 形式。"""
    value = (repo or "").strip()
    if not value:
        raise TestProjectConfigError("请填写 git 仓库的 SSH 链接")
    if len(value) > REPO_MAX:
        raise TestProjectConfigError(f"git 仓库 SSH 链接不能超过 {REPO_MAX} 字")
    if any(ch.isspace() for ch in value):
        raise TestProjectConfigError("git 仓库 SSH 链接不能包含空格或换行")
    if "://" in value:
        parsed = urlparse(value)
        if parsed.scheme.lower() != "ssh" or not parsed.hostname:
            raise TestProjectConfigError(f"请填写 SSH 形式的仓库链接，{REPO_EXAMPLE}")
        if not parsed.path.strip("/"):
            raise TestProjectConfigError(f"仓库链接缺少仓库路径，{REPO_EXAMPLE}")
        return value
    left, sep, right = value.partition(":")
    # 左半边出现「/」说明是本地路径；单字母左半边是 Windows 盘符（C:/...），都不是 host
    if (
        not sep
        or not left
        or "/" in left
        or re.fullmatch(r"[A-Za-z]", left)
        or not right.strip("/")
    ):
        raise TestProjectConfigError(f"请填写 SSH 形式的仓库链接，{REPO_EXAMPLE}")
    host = left.rpartition("@")[2]
    if not HOST_RE.match(host):
        raise TestProjectConfigError(f"仓库链接的主机名不正确，{REPO_EXAMPLE}")
    return value


def _clean_rel_path(value: Any, label: str, max_len: int = PATH_MAX) -> str:
    """仓库内相对路径：统一成 / 分隔，拒绝绝对路径与 .. 上跳。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) > max_len:
        raise TestProjectConfigError(f"{label}不能超过 {max_len} 字")
    normalized = raw.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise TestProjectConfigError(f"{label}请填写仓库内的相对路径")
    parts = [part for part in normalized.split("/") if part and part != "."]
    if any(part == ".." for part in parts):
        raise TestProjectConfigError(f"{label}不能包含「..」")
    return "/".join(parts)


def _clean_env_vars(value: Any) -> dict[str, str]:
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise TestProjectConfigError("环境变量格式不正确，请按 KEY=VALUE 逐行填写")
    if len(value) > ENV_MAX_COUNT:
        raise TestProjectConfigError(f"环境变量不能超过 {ENV_MAX_COUNT} 个")
    clean: dict[str, str] = {}
    for raw_key, raw_value in value.items():
        key = str(raw_key).strip()
        if not key:
            raise TestProjectConfigError("环境变量名不能为空")
        if not ENV_KEY_RE.match(key):
            raise TestProjectConfigError(
                f"环境变量名「{key}」不合法，只能包含字母、数字与下划线且不能以数字开头"
            )
        text = "" if raw_value is None else str(raw_value)
        if len(text) > ENV_VALUE_MAX:
            raise TestProjectConfigError(f"环境变量「{key}」的值不能超过 {ENV_VALUE_MAX} 字")
        clean[key] = text
    return clean


def _clean_timeout(value: Any) -> int | None:
    """超时为 None/空串表示不限时；有值时必须是 ≥ TIMEOUT_MIN 的整数秒。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        seconds = int(value)
    except (TypeError, ValueError) as exc:
        raise TestProjectConfigError("执行超时请填写整数秒，留空表示不限制") from exc
    if seconds < TIMEOUT_MIN:
        raise TestProjectConfigError(
            f"执行超时需不小于 {TIMEOUT_MIN} 秒，留空表示不限制"
        )
    return seconds


def _clean_python_version(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if not PY_VERSION_RE.match(text):
        raise TestProjectConfigError("Python 版本请填写 3.x 形式，例如 3.11 或 3.12")
    return text


def _clean_command(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if len(text) > COMMAND_MAX:
        raise TestProjectConfigError(f"{label}不能超过 {COMMAND_MAX} 字")
    return text


def _default_profile() -> dict[str, Any]:
    return {
        "workdir": "",
        "command": "",
        "python_version": DEFAULT_PYTHON_VERSION,
        "install_command": "",
        "env_vars": {},
        "timeout": None,
        "report_entry": "",
        "junit_path": "",
        # 执行记录的「重跑失败用例」入口开关：默认关闭，开启后才在列表里给出该操作
        "rerun_failed": False,
    }


def _validate(
    *,
    name: str,
    desc: str,
    repo_ssh: str,
    default_device_id: str,
    workdir: Any = "",
    command: Any = "",
    python_version: Any = DEFAULT_PYTHON_VERSION,
    install_command: Any = "",
    env_vars: Any = None,
    timeout: Any = None,
    report_entry: Any = "",
    junit_path: Any = "",
    rerun_failed: Any = False,
) -> dict[str, Any]:
    clean_name = (name or "").strip()
    if not clean_name:
        raise TestProjectConfigError("请填写项目名称")
    if len(clean_name) > NAME_MAX:
        raise TestProjectConfigError(f"项目名称不能超过 {NAME_MAX} 字")
    clean_desc = (desc or "").strip()
    if len(clean_desc) > DESC_MAX:
        raise TestProjectConfigError(f"项目描述不能超过 {DESC_MAX} 字")
    clean_repo = _validate_repo_ssh(repo_ssh)
    clean_device = (default_device_id or "").strip()
    if clean_device and not DEVICE_ID_RE.match(clean_device):
        raise TestProjectConfigError("默认关联设备不正确，请重新选择")
    return {
        "name": clean_name,
        "desc": clean_desc,
        "repo_ssh": clean_repo,
        "default_device_id": clean_device,
        "workdir": _clean_rel_path(workdir, "工作目录", WORKDIR_MAX),
        "command": _clean_command(command, "默认指令"),
        "python_version": _clean_python_version(python_version),
        "install_command": _clean_command(install_command, "安装指令"),
        "env_vars": _clean_env_vars(env_vars),
        "timeout": _clean_timeout(timeout),
        "report_entry": _clean_rel_path(report_entry, "报告入口"),
        "junit_path": _clean_rel_path(junit_path, "JUnit 路径"),
        "rerun_failed": bool(rerun_failed),
    }


def _default_config() -> dict[str, Any]:
    return {"version": 1, "projects": []}


def _lenient(getter: Any, fallback: Any) -> Any:
    try:
        return getter()
    except TestProjectConfigError:
        return fallback


def _normalized(config: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    raw = config.get("projects")
    raw = raw if isinstance(raw, list) else []
    projects: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            # 读侧对失效设备 id 只回落为空，不因此丢掉整条项目
            raw_device = str(item.get("default_device_id") or "").strip()
            device_id = raw_device if DEVICE_ID_RE.match(raw_device) else ""
            # 执行档案单项非法只回落默认值，项目本身保留
            clean = _validate(
                name=str(item.get("name") or ""),
                desc=str(item.get("desc") or ""),
                repo_ssh=str(item.get("repo_ssh") or ""),
                default_device_id=device_id,
                workdir=_lenient(
                    lambda: _clean_rel_path(item.get("workdir"), "工作目录", WORKDIR_MAX),
                    "",
                ),
                command=_lenient(
                    lambda: _clean_command(item.get("command"), "默认指令"), ""
                ),
                python_version=_lenient(
                    lambda: _clean_python_version(item.get("python_version"))
                    if str(item.get("python_version") or "").strip()
                    else DEFAULT_PYTHON_VERSION,
                    DEFAULT_PYTHON_VERSION,
                ),
                install_command=_lenient(
                    lambda: _clean_command(item.get("install_command"), "安装指令"), ""
                ),
                env_vars=_lenient(lambda: _clean_env_vars(item.get("env_vars")), {}),
                timeout=_lenient(
                    lambda: _clean_timeout(item.get("timeout")), None
                ),
                report_entry=_lenient(
                    lambda: _clean_rel_path(item.get("report_entry"), "报告入口"), ""
                ),
                junit_path=_lenient(
                    lambda: _clean_rel_path(item.get("junit_path"), "JUnit 路径"), ""
                ),
                rerun_failed=bool(item.get("rerun_failed")),
            )
        except TestProjectConfigError:
            continue
        if clean["name"] in seen_names:
            continue
        seen_names.add(clean["name"])
        pid = str(item.get("id") or "")
        if not ID_RE.match(pid) or any(p["id"] == pid for p in projects):
            pid = _new_id(projects)
        projects.append({
            "id": pid,
            **clean,
            "updated": str(item.get("updated") or _now()),
        })
    normalized = {"version": 1, "projects": projects}
    return normalized, normalized != config


class TestProjectService:
    """测试项目真相：构造时 load（缺则种子并落盘），每次变更立即 save。"""

    def __init__(self, repo: JsonConfigRepository) -> None:
        self._repo = repo
        config = repo.load()
        if config is None:
            config = _default_config()
            repo.save(config)
        else:
            config, drifted = _normalized(config)
            if drifted:
                repo.save(config)
        self._config = config

    def _find(self, project_id: str) -> dict[str, Any]:
        for project in self._config["projects"]:
            if project["id"] == project_id:
                return project
        raise ConfigNotFoundError(f"未知测试项目「{project_id}」")

    def _ensure_name_free(self, name: str, exclude_id: str | None) -> None:
        for project in self._config["projects"]:
            if project["name"] == name and project["id"] != exclude_id:
                raise TestProjectConfigError(f"已存在同名项目「{name}」，请换一个名称")

    def list_projects(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(p) for p in self._config["projects"]]

    def get(self, project_id: str) -> dict[str, Any]:
        return copy.deepcopy(self._find(project_id))

    def create(
        self,
        *,
        name: str,
        desc: str,
        repo_ssh: str,
        default_device_id: str,
        workdir: Any = "",
        command: Any = "",
        python_version: Any = DEFAULT_PYTHON_VERSION,
        install_command: Any = "",
        env_vars: Any = None,
        timeout: Any = None,
        report_entry: Any = "",
        junit_path: Any = "",
        rerun_failed: Any = False,
    ) -> dict[str, Any]:
        clean = _validate(
            name=name,
            desc=desc,
            repo_ssh=repo_ssh,
            default_device_id=default_device_id,
            workdir=workdir,
            command=command,
            python_version=python_version,
            install_command=install_command,
            env_vars=env_vars,
            timeout=timeout,
            report_entry=report_entry,
            junit_path=junit_path,
            rerun_failed=rerun_failed,
        )
        self._ensure_name_free(clean["name"], None)
        record = {
            "id": _new_id(self._config["projects"]),
            **clean,
            "updated": _now(),
        }
        self._config["projects"].append(record)
        self._repo.save(self._config)
        return copy.deepcopy(record)

    def update(
        self,
        project_id: str,
        *,
        name: str,
        desc: str,
        repo_ssh: str,
        default_device_id: str,
        workdir: Any = "",
        command: Any = "",
        python_version: Any = DEFAULT_PYTHON_VERSION,
        install_command: Any = "",
        env_vars: Any = None,
        timeout: Any = None,
        report_entry: Any = "",
        junit_path: Any = "",
        rerun_failed: Any = False,
    ) -> dict[str, Any]:
        stored = self._find(project_id)
        clean = _validate(
            name=name,
            desc=desc,
            repo_ssh=repo_ssh,
            default_device_id=default_device_id,
            workdir=workdir,
            command=command,
            python_version=python_version,
            install_command=install_command,
            env_vars=env_vars,
            timeout=timeout,
            report_entry=report_entry,
            junit_path=junit_path,
            rerun_failed=rerun_failed,
        )
        self._ensure_name_free(clean["name"], project_id)
        stored.update(clean)
        stored["updated"] = _now()
        self._repo.save(self._config)
        return copy.deepcopy(stored)

    def delete(self, project_id: str) -> None:
        stored = self._find(project_id)
        self._config["projects"].remove(stored)
        self._repo.save(self._config)
