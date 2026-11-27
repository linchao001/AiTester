"""项目运行时目录：AiTester 在绑定项目下的全部平台产物收口到 ``.AiTester/``。

不自动迁移历史散落目录（session_history/、design/ 等）。
"""

from __future__ import annotations

from pathlib import Path

PROJECT_RUNTIME_DIRNAME = ".AiTester"


def project_runtime_root(project_dir: str | Path) -> Path:
    """``{project.dir}/.AiTester``（已 expanduser + resolve）。"""
    return Path(project_dir).expanduser().resolve() / PROJECT_RUNTIME_DIRNAME


def session_history_root(project_dir: str | Path) -> Path:
    return project_runtime_root(project_dir) / "session_history"


def design_root(project_dir: str | Path) -> Path:
    """用例设计产物根：``{project.dir}/.AiTester/design``（不做 resolve，保持相对构造）。"""
    return Path(project_dir) / PROJECT_RUNTIME_DIRNAME / "design"
