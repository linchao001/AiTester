"""OCR 工具的模型可见文案：一律英文（对齐 file_tools/errors.py 的口径）。

`ToolException` 的 message 会原样回到模型手里，所以要写「怎么改」，别只写「错了」。
"""

from __future__ import annotations

from typing import NoReturn

from langchain_core.tools import ToolException


def raise_blank_path() -> NoReturn:
    raise ToolException("file_path must be a non-empty string")


def raise_ocr_not_found(display_path: str) -> NoReturn:
    raise ToolException(f'cannot run OCR on "{display_path}": not found')


def raise_ocr_no_images(display_path: str) -> NoReturn:
    raise ToolException(
        f'no images found in "{display_path}": point file_path at an image file, an image '
        "directory, or a markdown/text file that references images"
    )


def raise_ocr_no_engine() -> NoReturn:
    raise ToolException(
        "OCR engine unavailable: RapidOCR is required, install \"rapidocr\" and "
        "\"onnxruntime\" in the backend environment and restart the service"
    )
