"""read_html 工具的模型可见文案：一律英文（对齐 file_tools / ocr_tools 的口径）。

`ToolException` 的 message 会原样回到模型手里，所以写「怎么改」，别只写「错了」。
"""

from __future__ import annotations

from typing import NoReturn

from langchain_core.tools import ToolException


def raise_html_not_found(display_path: str) -> NoReturn:
    raise ToolException(f'cannot read HTML at "{display_path}": file not found')


def raise_html_not_page(display_path: str) -> NoReturn:
    raise ToolException(
        f'"{display_path}" is not an HTML page: read_html only accepts .html / .htm. '
        "Use read for plain text, or ocr for images."
    )
