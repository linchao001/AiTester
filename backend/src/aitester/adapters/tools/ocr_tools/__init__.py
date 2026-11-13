"""OCR 工具集：离线识别图片里的文字，不依赖多模态模型。"""

from aitester.adapters.tools.ocr_tools.engine import (
    ENGINE,
    OcrEngineMissing,
    engine_available,
    ocr_lines,
)
from aitester.adapters.tools.ocr_tools.ocr import (
    IMAGE_EXTS,
    OcrInput,
    OcrTool,
    collect_images,
)

OCR_TOOLS = [OcrTool]

__all__ = [
    "ENGINE",
    "IMAGE_EXTS",
    "OCR_TOOLS",
    "OcrEngineMissing",
    "OcrInput",
    "OcrTool",
    "collect_images",
    "engine_available",
    "ocr_lines",
]
