"""项目运行时目录 .AiTester 收口。"""

from pathlib import Path

from aitester.project_runtime import (
    PROJECT_RUNTIME_DIRNAME,
    design_root,
    project_runtime_root,
    session_history_root,
)


def test_runtime_roots(tmp_path: Path):
    assert project_runtime_root(tmp_path) == (tmp_path / ".AiTester").resolve()
    assert session_history_root(tmp_path) == (
        tmp_path / ".AiTester" / "session_history"
    ).resolve()
    assert design_root(tmp_path) == tmp_path / ".AiTester" / "design"
    assert PROJECT_RUNTIME_DIRNAME == ".AiTester"
