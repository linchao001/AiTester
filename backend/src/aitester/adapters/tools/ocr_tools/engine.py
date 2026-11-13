"""图片 OCR 引擎：只走 RapidOCR（环境必备依赖）。

实现与 qa skill `gen-func-req-analysis/scripts/ocr_images.py` 同源，刻意不同之处：

- 不做运行期 `pip install`：缺依赖是环境该保证的事，不在工具里偷偷装重依赖；
- 不保留 Windows 内置 OCR 兜底：识别质量不稳，还会掩盖「环境没装 RapidOCR」；
- 缺 RapidOCR 直接抛 `OcrEngineMissing`，不静默返回空文本——「没引擎」和「图里没字」
  必须能区分开。

查引擎可用性只 `find_spec` 不 import：rapidocr 会连带加载 onnxruntime，能力配置界面
每次加载都付这个代价不值得。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

ENGINE = "rapid"

_INSTALL_HINT = 'install "rapidocr" and "onnxruntime" in the backend environment'

# 进程内缓存：(路径, mtime, 大小) → 识别行；同一张图别重复识别。
_OCR_CACHE: dict[tuple[str, int, int], list[str]] = {}
_RAPID_ENGINE: Any = None


class OcrEngineMissing(RuntimeError):
    """本机 RapidOCR 不可用：环境没配好，不是「这张图里没有文字」。"""

    def __init__(self) -> None:
        super().__init__(f"RapidOCR is not available: {_INSTALL_HINT}")


def engine_available() -> bool:
    """RapidOCR 装了没：只看 import 规格，不触发重型依赖加载。"""
    try:
        return importlib.util.find_spec("rapidocr") is not None
    except (ImportError, ValueError):
        return False


def _rapid_engine() -> Any:
    """进程内复用一个 RapidOCR 实例；装了却起不来（模型缺失等）同样按环境问题报。"""
    global _RAPID_ENGINE
    if _RAPID_ENGINE is None:
        if not engine_available():
            raise OcrEngineMissing
        try:
            from rapidocr import RapidOCR
        except Exception as exc:
            raise OcrEngineMissing from exc
        try:
            _RAPID_ENGINE = RapidOCR()
        except Exception as exc:
            raise OcrEngineMissing from exc
    return _RAPID_ENGINE


def _rapid_lines(engine: Any, path: Path) -> list[str]:
    """识别一张图的文字行；引擎调用本身失败按「没识别到」处理，不连带整批图失败。"""
    try:
        out = engine(str(path))
    except Exception:
        return []
    txts = getattr(out, "txts", None)
    if txts is not None:
        return [str(item) for item in txts]
    data = out[0] if isinstance(out, (list, tuple)) and out else out
    try:
        return [str(item[1]) for item in data]
    except Exception:
        return []


def ocr_lines(path: Path) -> list[str]:
    """一张图的文字行。

    缺 RapidOCR 抛 `OcrEngineMissing`（环境问题，调用方须如实报错）；文件读不了或
    识别不出文字返回空列表——单张图失败不该把整条链路带崩。
    """
    engine = _rapid_engine()
    try:
        stat = path.stat()
    except OSError:
        return []
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    cached = _OCR_CACHE.get(key)
    if cached is not None:
        return cached
    cleaned = [text for text in
               (line.strip().lstrip("\ufeff") for line in _rapid_lines(engine, path))
               if text]
    _OCR_CACHE[key] = cleaned
    return cleaned
