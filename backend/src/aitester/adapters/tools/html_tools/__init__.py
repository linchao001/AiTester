"""HTML 工具集：把 HTML 原型读成结构化可见文本。

与 `ocr_tools` 同构——纯抽取能力在 `extract.py`，模型可调用的工具在 `read_html.py`，
一个包内「引擎 + 工具」成对。抽取能力同时被 `clarify_materials` 直接复用。
"""

from aitester.adapters.tools.html_tools.extract import (
    Coverage,
    ScriptCopy,
    analyze_page,
    html_title,
    html_to_text,
    prototype_body,
    read_html,
    script_copy,
)
from aitester.adapters.tools.html_tools.read_html import (
    HTML_EXTS,
    ReadHtmlInput,
    ReadHtmlTool,
)

HTML_TOOLS = [ReadHtmlTool]

__all__ = [
    "Coverage",
    "HTML_EXTS",
    "HTML_TOOLS",
    "ReadHtmlInput",
    "ReadHtmlTool",
    "ScriptCopy",
    "analyze_page",
    "html_title",
    "html_to_text",
    "prototype_body",
    "read_html",
    "script_copy",
]
