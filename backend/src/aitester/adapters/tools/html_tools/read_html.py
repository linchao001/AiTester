"""read_html 工具：把 HTML 原型读成带层级的可见文本，供模型阅读界面稿。

与 `ocr` 互补：`ocr` 读图片里的字，`read_html` 读 HTML 里的结构。直接对原型跑 `read`
只能拿到 `<style>` / `<script>` 与全部标签，这个工具把那些剥掉，但**留下语义**：

- 标题层级、弹窗/层归属、重复面板只留一份；
- 占位提示、按钮文案、默认值、图片说明这些只写在属性上的信息；
- 字段约束与状态（必填 / 禁用 / 最多 N 字 / 标签页当前 / 隐藏内容）。

页面是 JS 渲染的空壳时，`analyze_page` 会自己补一段「脚本内文案」——与澄清子图读材料
走的是同一条判定，不需要调用方再选开关。

输出与 `read` / `ocr` 同一套封套（`<path>/<title>/<content>`），并额外给一行剪枝账本：
原文多少字、样式脚本多少字没进正文、哪些引号串判为代码舍弃。**不按字数截断**——
抽到什么给什么，剪掉了什么由账本交代；真正的上下文预算由上层 `cap_result` 兜。

抽取实现住在同包的 `extract.py`，澄清子图读原型材料也复用它（引擎与工具同包，
与 `ocr_tools/{engine,ocr}.py` 同构）。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from aitester.adapters.tools.file_tools.errors import raise_blank_path
from aitester.adapters.tools.file_tools.fs_tool import FsTool
from aitester.adapters.tools.html_tools.errors import (
    raise_html_not_found,
    raise_html_not_page,
)
from aitester.adapters.tools.html_tools.extract import (
    analyze_page,
    html_title,
    read_html,
)

HTML_EXTS = frozenset({".html", ".htm"})


class ReadHtmlInput(BaseModel):
    file_path: str = Field(
        description="HTML page to read (absolute, or relative to the working directory)."
    )


def format_read_html_output(
    display_path: str, title: str, body: str, coverage: str
) -> str:
    return (
        f"<path>{display_path}</path>\n"
        f"<title>{title}</title>\n"
        f"<content>\n> 覆盖：{coverage}\n\n{body}\n</content>"
    )


class ReadHtmlTool(FsTool):
    name: str = "read_html"
    description: str = (
        "Read an HTML prototype as structured visible text instead of raw markup: headings keep "
        "their level, dialogs and hidden blocks are marked, form constraints (required / disabled "
        "/ maxlength / current tab) survive tag stripping, and JS-rendered pages fall back to copy "
        "mined from inline scripts. Use it for UI mockups that the plain text reader would only "
        "show as tags. For images use ocr instead."
    )
    args_schema: type[BaseModel] = ReadHtmlInput
    response_format: Literal["content", "content_and_artifact"] = "content_and_artifact"

    def _run(self, file_path: str) -> tuple[str, dict[str, Any]]:
        if not file_path.strip():
            raise_blank_path()

        target = self._resolve(file_path)
        display = str(target)
        if not target.is_file():
            raise_html_not_found(display)
        if target.suffix.lower() not in HTML_EXTS:
            raise_html_not_page(display)

        raw = read_html(target)
        body, coverage = analyze_page(raw)
        if not body:
            # 连脚本文案都没捞到：说清楚下一步该换哪个工具，别让模型以为这页是空的。
            body = ("（本页没有可见文本，也没有从脚本里读到业务文案：可能是图片化原型。"
                    "图片化请改用 ocr 读同目录的配图。）")
        title = html_title(raw, target.stem)
        self._mark_observed(target)

        artifact = {
            "path": display,
            "title": title,
            "chars": len(body),
            "coverage": coverage.line(),
        }
        return format_read_html_output(display, title, body, coverage.line()), artifact
