import subprocess
from pathlib import Path

import pytest

from aitester.services.autotest_workspace import WorkspaceError, WorkspaceService
from aitester.services.process_stream import venv_paths


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )


def _make_remote(tmp_path: Path) -> tuple[Path, Path]:
    work = tmp_path / "source"
    work.mkdir()
    _git(["init", "-b", "main"], work)
    _git(["config", "user.email", "t@example.com"], work)
    _git(["config", "user.name", "tester"], work)
    (work / "requirements.txt").write_text("# empty\n", encoding="utf-8")
    (work / "case.py").write_text("print('v1')\n", encoding="utf-8")
    _git(["add", "."], work)
    _git(["commit", "-m", "init"], work)
    bare = tmp_path / "remote.git"
    _git(["init", "--bare", str(bare)], tmp_path)
    _git(["symbolic-ref", "HEAD", "refs/heads/main"], bare)
    _git(["remote", "add", "origin", str(bare)], work)
    _git(["push", "-u", "origin", "main"], work)
    return work, bare


def _push(work: Path, message: str) -> None:
    _git(["add", "."], work)
    _git(["commit", "-m", message], work)
    _git(["push", "origin", "main"], work)


def _installer(calls: list[Path], kinds: list[str] | None = None):
    def install(request, emit, cancel_event) -> None:
        calls.append(request.repo_dir)
        if kinds is not None:
            kinds.append(request.kind)
        _, python = venv_paths(request.venv_dir)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("", encoding="utf-8")
        emit("[测试] 安装假环境\n")

    return install


def test_prepare_clones_and_installs(tmp_path: Path):
    _, bare = _make_remote(tmp_path)
    calls: list[Path] = []
    logs: list[str] = []
    service = WorkspaceService(tmp_path / "ws", installer=_installer(calls))
    project = {"id": "tp_test0001", "repo_ssh": bare.as_uri()}

    info = service.prepare(project, logs.append)

    assert (info.repo_dir / "case.py").read_text(encoding="utf-8") == "print('v1')\n"
    assert info.commit
    assert calls == [info.repo_dir]
    status = service.status(project)
    assert status["cloned"] is True
    assert status["env_ready"] is True
    assert status["commit"] == info.commit
    assert any("克隆仓库" in line for line in logs)


def test_prepare_updates_and_skips_unchanged_env(tmp_path: Path):
    work, bare = _make_remote(tmp_path)
    calls: list[Path] = []
    service = WorkspaceService(tmp_path / "ws", installer=_installer(calls))
    project = {"id": "tp_test0002", "repo_ssh": bare.as_uri()}
    first = service.prepare(project, lambda _text: None)

    (work / "case.py").write_text("print('v2')\n", encoding="utf-8")
    _push(work, "v2")
    logs: list[str] = []
    second = service.prepare(project, logs.append)

    assert second.commit != first.commit
    assert (second.repo_dir / "case.py").read_text(encoding="utf-8") == "print('v2')\n"
    assert len(calls) == 1  # requirements 没变，不重装
    assert any("更新仓库" in line for line in logs)


def test_requirements_change_reinstalls(tmp_path: Path):
    work, bare = _make_remote(tmp_path)
    calls: list[Path] = []
    service = WorkspaceService(tmp_path / "ws", installer=_installer(calls))
    project = {"id": "tp_test0003", "repo_ssh": bare.as_uri()}
    service.prepare(project, lambda _text: None)

    (work / "requirements.txt").write_text("# changed\n", encoding="utf-8")
    _push(work, "requirements changed")
    service.prepare(project, lambda _text: None)

    assert len(calls) == 2


def _make_repo(tmp_path: Path, name: str, files: dict[str, str]) -> Path:
    work = tmp_path / name
    work.mkdir()
    _git(["init", "-b", "main"], work)
    _git(["config", "user.email", "t@example.com"], work)
    _git(["config", "user.name", "tester"], work)
    for rel, content in files.items():
        path = work / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(["add", "."], work)
    _git(["commit", "-m", "init"], work)
    bare = tmp_path / f"{name}.git"
    _git(["init", "--bare", str(bare)], tmp_path)
    _git(["symbolic-ref", "HEAD", "refs/heads/main"], bare)
    _git(["remote", "add", "origin", str(bare)], work)
    _git(["push", "-u", "origin", "main"], work)
    return bare


def test_repo_without_deps_skips_install(tmp_path: Path):
    bare = _make_repo(tmp_path, "nodeps", {"case.py": "print('x')\n"})
    calls: list[Path] = []
    kinds: list[str] = []
    service = WorkspaceService(
        tmp_path / "ws", installer=_installer(calls, kinds)
    )
    project = {"id": "tp_test0004", "repo_ssh": bare.as_uri()}

    info = service.prepare(project, lambda _text: None)

    assert calls == [info.repo_dir]
    assert kinds == ["none"]
    assert service.status(project)["env_ready"] is True


def test_pyproject_is_detected_and_reinstalled_on_change(tmp_path: Path):
    bare = _make_repo(
        tmp_path,
        "pyproj",
        {"pyproject.toml": "[project]\nname='x'\n", "case.py": "print('x')\n"},
    )
    calls: list[Path] = []
    kinds: list[str] = []
    service = WorkspaceService(
        tmp_path / "ws", installer=_installer(calls, kinds)
    )
    project = {"id": "tp_test0005", "repo_ssh": bare.as_uri()}
    service.prepare(project, lambda _text: None)
    assert kinds == ["pyproject"]

    work = tmp_path / "pyproj"
    (work / "pyproject.toml").write_text("[project]\nname='y'\n", encoding="utf-8")
    _push(work, "pyproject changed")
    service.prepare(project, lambda _text: None)
    assert len(calls) == 2


def test_custom_install_command_wins_over_detection(tmp_path: Path):
    bare = _make_repo(
        tmp_path,
        "custom",
        {"requirements.txt": "# empty\n", "case.py": "print('x')\n"},
    )
    kinds: list[str] = []
    service = WorkspaceService(
        tmp_path / "ws", installer=_installer([], kinds)
    )
    project = {
        "id": "tp_test0006",
        "repo_ssh": bare.as_uri(),
        "install_command": "pip install -r requirements.txt",
    }
    service.prepare(project, lambda _text: None)
    assert kinds == ["custom"]


def test_workdir_is_used_and_missing_workdir_fails(tmp_path: Path):
    bare = _make_repo(
        tmp_path,
        "mono",
        {"qa/api/requirements.txt": "# empty\n", "qa/api/case.py": "print('x')\n"},
    )
    service = WorkspaceService(tmp_path / "ws", installer=_installer([]))
    project = {
        "id": "tp_test0007",
        "repo_ssh": bare.as_uri(),
        "workdir": "qa/api",
    }
    info = service.prepare(project, lambda _text: None)
    assert info.work_dir == info.repo_dir / "qa/api"

    missing = {
        "id": "tp_test0008",
        "repo_ssh": bare.as_uri(),
        "workdir": "qa/missing",
    }
    with pytest.raises(WorkspaceError, match="工作目录不存在"):
        service.prepare(missing, lambda _text: None)


def test_python_version_is_forwarded(tmp_path: Path):
    bare = _make_repo(
        tmp_path,
        "pyver",
        {"requirements.txt": "# empty\n", "case.py": "print('x')\n"},
    )
    seen: list[str] = []

    def install(request, emit, cancel_event) -> None:
        seen.append(request.python_version)
        _, python = venv_paths(request.venv_dir)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("", encoding="utf-8")

    service = WorkspaceService(tmp_path / "ws", installer=install)
    project = {
        "id": "tp_test0009",
        "repo_ssh": bare.as_uri(),
        "python_version": "3.11",
    }
    service.prepare(project, lambda _text: None)
    assert seen == ["3.11"]
