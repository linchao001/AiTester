"""OCR 工具行为测试：图片收集三态、封套形状、引擎缺失报错与注册接线。

识别本身（RapidOCR）不在这里钉——它依赖本机装了什么，测试里统一替身掉，只验工具
自己的契约。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import ToolMessage
from langchain_core.tools import ToolException

from aitester.adapters.tools import OcrTool, build_default_registry
from aitester.adapters.tools.ocr_tools import ocr as ocr_module
from aitester.context.usage import ContextUsage


@pytest.fixture
def registry(tmp_path: Path):
    return build_default_registry(cwd=str(tmp_path))


@pytest.fixture
def ocr_stub(monkeypatch):
    """替身引擎：texts 决定每张图识别出什么，calls 记录被识别过的图。"""
    texts: dict[str, list[str]] = {}
    calls: list[str] = []

    def _lines(path: Path) -> list[str]:
        calls.append(path.name)
        return texts.get(path.name, [])

    monkeypatch.setattr(ocr_module, "engine_available", lambda: True)
    monkeypatch.setattr(ocr_module, "ocr_lines", _lines)
    return SimpleNamespace(texts=texts, calls=calls)


def _call(tool, args: dict, call_id: str = "call_1") -> ToolMessage:
    result = tool.invoke(
        {"name": tool.name, "args": args, "id": call_id, "type": "tool_call"}
    )
    assert isinstance(result, ToolMessage)
    return result


def _image(folder: Path, name: str) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n")
    return path


# ---------- 输入三态 ----------


def test_single_image_envelope(registry, tmp_path: Path, ocr_stub) -> None:
    _image(tmp_path, "弹窗.png")
    ocr_stub.texts["弹窗.png"] = ["标题：新增用户", "确定 取消"]

    msg = _call(registry.get("ocr"), {"file_path": "弹窗.png"})

    assert "<engine>rapid</engine>" in msg.content
    assert "<images>1</images>" in msg.content
    assert "### 弹窗.png" in msg.content
    assert "标题：新增用户" in msg.content and "确定 取消" in msg.content
    assert msg.artifact["engine"] == "rapid"
    assert msg.artifact["images"] == [
        {"path": str((tmp_path / "弹窗.png").resolve()), "chars": len("标题：新增用户\n确定 取消"),
         "included": True}
    ]
    assert msg.artifact["totalChars"] > 0
    assert msg.artifact["truncated"] is False
    assert ocr_stub.calls == ["弹窗.png"]


def test_text_file_collects_only_referenced_images(registry, tmp_path: Path, ocr_stub) -> None:
    _image(tmp_path, "a.png")
    _image(tmp_path, "b.png")
    _image(tmp_path, "unused.png")
    ocr_stub.texts["a.png"] = ["引用一"]
    (tmp_path / "PRD.md").write_text(
        "# 需求\n![流程图](a.png)\n![缺图](missing.png)\n<img src='b.png'>\n",
        encoding="utf-8",
    )

    msg = _call(registry.get("ocr"), {"file_path": "PRD.md"})

    assert "<images>2</images>" in msg.content
    assert "引用一" in msg.content
    assert [name for name in ocr_stub.calls] == ["a.png", "b.png"]
    assert "unused.png" not in msg.content


def test_directory_honours_recursive_flag(registry, tmp_path: Path, ocr_stub) -> None:
    _image(tmp_path / "shots", "top.png")
    _image(tmp_path / "shots" / "nested", "deep.png")

    flat = _call(registry.get("ocr"), {"file_path": "shots"})
    assert "<images>1</images>" in flat.content
    deep = _call(registry.get("ocr"), {"file_path": "shots", "recursive": True})
    assert "<images>2</images>" in deep.content
    assert "deep.png" in deep.content
    assert deep.artifact["recursive"] is True


def test_no_text_keeps_the_image_visible(registry, tmp_path: Path, ocr_stub) -> None:
    _image(tmp_path, "blank.png")

    msg = _call(registry.get("ocr"), {"file_path": "blank.png"})

    assert "### blank.png" in msg.content
    assert "(no text recognized)" in msg.content
    assert msg.artifact["images"][0]["chars"] == 0


# ---------- 报错 ----------


def test_rejects_blank_missing_and_non_image(registry, tmp_path: Path) -> None:
    with pytest.raises(ToolException, match="must be a non-empty string"):
        _call(registry.get("ocr"), {"file_path": "  "})
    with pytest.raises(ToolException, match="not found"):
        _call(registry.get("ocr"), {"file_path": "nope.png"})
    (tmp_path / "doc.pdf").write_bytes(b"%PDF-1.4")
    with pytest.raises(ToolException, match="no images found"):
        _call(registry.get("ocr"), {"file_path": "doc.pdf"})


def test_directory_without_images(registry, tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    with pytest.raises(ToolException, match="no images found"):
        _call(registry.get("ocr"), {"file_path": "empty"})


def test_reports_when_engine_missing(registry, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ocr_module, "engine_available", lambda: False)
    _image(tmp_path, "a.png")

    with pytest.raises(ToolException, match="OCR engine unavailable"):
        _call(registry.get("ocr"), {"file_path": "a.png"})


# ---------- 接线 ----------


def test_registry_registers_ocr_with_shared_ledger() -> None:
    usage = ContextUsage(window=1000)
    tool = build_default_registry(usage=usage).get("ocr")
    assert isinstance(tool, OcrTool)
    assert tool.tool_id() == "ocr"
    assert tool.usage is usage
