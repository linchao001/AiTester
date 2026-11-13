"""read_html 工具契约：结构保留、封套形状、空壳页指引、报错与注册接线。

抽取规则本身由 test_materials 钉（两者共用 `adapters/materials/html`）；
这里只验「工具这一层」：路径解析、封套、账本行、错误文案与注册。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import ToolMessage
from langchain_core.tools import ToolException

from aitester.adapters.tools import ReadHtmlTool, build_default_registry
from aitester.context.usage import ContextUsage


@pytest.fixture
def registry(tmp_path: Path):
    return build_default_registry(cwd=str(tmp_path))


def _call(tool, args: dict, call_id: str = "call_1") -> ToolMessage:
    result = tool.invoke(
        {"name": tool.name, "args": args, "id": call_id, "type": "tool_call"}
    )
    assert isinstance(result, ToolMessage)
    return result


def _page(folder: Path, name: str, html: str) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")
    return path


def test_returns_structured_text_not_markup(registry, tmp_path: Path) -> None:
    _page(tmp_path, "原型.html", (
        "<html><head><title>新建项目</title></head><body>"
        "<style>.a{color:red}</style>"
        "<h1>项目管理</h1>"
        '<input placeholder="请输入项目名称" required maxlength="20">'
        '<div class="modal"><h2>确认删除</h2></div>'
        "<script>var tip = '删除后不可恢复';</script>"
        "</body></html>"
    ))

    msg = _call(registry.get("read_html"), {"file_path": "原型.html"})

    # 结构留下：标题层级、属性补漏、约束标记、弹窗归属
    assert "#### 项目管理" in msg.content
    assert "［提示：请输入项目名称］" in msg.content
    assert "［必填］" in msg.content
    assert "［最多 20 字］" in msg.content
    assert "［弹窗：确认删除］" in msg.content
    # 标签与样式不进正文
    assert "<style>" not in msg.content
    assert "color:red" not in msg.content
    assert "var tip" not in msg.content
    # 封套 + 账本
    assert "<title>新建项目</title>" in msg.content
    assert "> 覆盖：原文" in msg.content
    assert msg.artifact["title"] == "新建项目"


def test_js_rendered_shell_mines_script_copy(registry, tmp_path: Path) -> None:
    """空壳页：analyze_page 自己补脚本文案，调用方不需要开关。"""
    _page(tmp_path, "shell.html", (
        "<html><body><div id='app'></div>"
        "<script>const a = '请输入正确的手机号'; const b = 'projModalTitle';</script>"
        "</body></html>"
    ))

    msg = _call(registry.get("read_html"), {"file_path": "shell.html"})

    assert "请输入正确的手机号" in msg.content
    assert "projModalTitle" not in msg.content


def test_page_without_any_text_points_to_ocr(registry, tmp_path: Path) -> None:
    _page(tmp_path, "blank.html", "<html><body><div></div></body></html>")

    msg = _call(registry.get("read_html"), {"file_path": "blank.html"})

    assert "图片化原型" in msg.content
    assert "ocr" in msg.content


def test_rejects_blank_missing_and_non_html(registry, tmp_path: Path) -> None:
    with pytest.raises(ToolException, match="must be a non-empty string"):
        _call(registry.get("read_html"), {"file_path": "  "})
    with pytest.raises(ToolException, match="not found"):
        _call(registry.get("read_html"), {"file_path": "nope.html"})
    (tmp_path / "notes.md").write_text("# x", encoding="utf-8")
    with pytest.raises(ToolException, match="not an HTML page"):
        _call(registry.get("read_html"), {"file_path": "notes.md"})


def test_html_reader_does_not_require_the_ocr_engine(registry, tmp_path: Path) -> None:
    """两个工具互补：read_html 不认脚本/图片之外的东西，也不该依赖 RapidOCR。"""
    _page(tmp_path, "页面.htm", "<p>只有文字</p>")

    msg = _call(registry.get("read_html"), {"file_path": "页面.htm"})

    assert "只有文字" in msg.content


def test_registry_registers_read_html_with_shared_ledger(tmp_path: Path) -> None:
    usage = ContextUsage(window=1000)
    tool = build_default_registry(cwd=str(tmp_path), usage=usage).get("read_html")
    assert isinstance(tool, ReadHtmlTool)
    assert tool.tool_id() == "read_html"
    assert tool.usage is usage
