"""OCR 工具：把图片里的文字读成文本，供模型阅读需求截图、流程图与界面稿。

输入三态：单张图片、图片目录（可递归）、或引用了图片的 md/txt（只取正文点名的那些，
不回退扫同目录——与 qa skill 的 `_collect_images` 一致，行为可预测）。

输出对齐 read 工具的封套：`<path>/<engine>/<images>/<content>`，每张图一节；
识别不出文字的图照常列出来但标注「no text recognized」，不静默丢图。
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from aitester.adapters.tools.file_tools.fs_tool import FsTool
from aitester.adapters.tools.ocr_tools.engine import (
    ENGINE,
    OcrEngineMissing,
    engine_available,
    ocr_lines,
)
from aitester.adapters.tools.ocr_tools.errors import (
    raise_blank_path,
    raise_ocr_no_engine,
    raise_ocr_no_images,
    raise_ocr_not_found,
)

IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"})
TEXT_EXTS = frozenset({".md", ".markdown", ".txt"})

MAX_IMAGES = 20
MAX_IMAGE_CHARS = 4000
MAX_TOTAL_CHARS = 16000

# 正文里任何以图片后缀结尾的路径片段（markdown 链接、<img src>、裸路径都能命中）。
_IMG_REF = re.compile(
    r"([^\s()\[\]{}\"'`<>]+?\.(?:png|jpe?g|webp|bmp|gif|tiff?))", re.IGNORECASE
)


def _ref_images(source: Path) -> list[Path]:
    """从 md/txt 正文里抽引用到的图片；远程与内联资源不读。"""
    try:
        text = source.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    picked: list[Path] = []
    seen: set[Path] = set()
    for match in _IMG_REF.finditer(text):
        raw = match.group(1).strip()
        if raw.startswith(("http://", "https://", "data:")):
            continue
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = source.parent / candidate
        try:
            candidate = candidate.resolve()
        except OSError:
            continue
        if candidate in seen or not candidate.is_file():
            continue
        if candidate.suffix.lower() not in IMAGE_EXTS:
            continue
        seen.add(candidate)
        picked.append(candidate)
    return picked


def _dir_images(folder: Path, recursive: bool) -> list[Path]:
    try:
        entries = sorted(folder.rglob("*") if recursive else folder.glob("*"))
    except OSError:
        return []
    return [p for p in entries if p.is_file() and p.suffix.lower() in IMAGE_EXTS]


def collect_images(source: Path, recursive: bool = False) -> list[Path]:
    """待识别图片：单图直取，md/txt 取正文引用，目录按层或递归扫描。"""
    if source.is_dir():
        return _dir_images(source, recursive)
    suffix = source.suffix.lower()
    if suffix in IMAGE_EXTS:
        return [source]
    if suffix in TEXT_EXTS:
        return _ref_images(source)
    return []


def format_ocr_output(
    display_path: str,
    engine: str,
    blocks: list[str],
    total_images: int,
    omitted: int,
    skipped: int,
) -> str:
    head = (
        f"<path>{display_path}</path>\n"
        f"<engine>{engine}</engine>\n"
        f"<images>{total_images}</images>"
    )
    parts = [head, "<content>", *blocks]
    footers: list[str] = []
    if omitted:
        footers.append(
            f"(Showing the first {MAX_IMAGES} of {total_images} images; "
            "pass a narrower file_path to cover the rest.)"
        )
    if skipped:
        footers.append(f"(Output capped at {MAX_TOTAL_CHARS} chars; {skipped} images not shown.)")
    if footers:
        parts.append("\n".join(footers))
    parts.append("</content>")
    return "\n\n".join(parts)


class OcrInput(BaseModel):
    file_path: str = Field(
        description="Image file, image directory, or a markdown/text file that references images "
        "(absolute, or relative to the working directory)."
    )
    recursive: bool = Field(
        default=False,
        description="Scan nested subdirectories when file_path is a directory.",
    )


class OcrTool(FsTool):
    name: str = "ocr"
    description: str = (
        "Extract text from images with an offline OCR engine. Point file_path at an image, an "
        "image directory, or a markdown/text file that references images. Use it to read "
        "requirement screenshots, flow charts and UI mockups that a text reader cannot."
    )
    args_schema: type[BaseModel] = OcrInput
    response_format: Literal["content", "content_and_artifact"] = "content_and_artifact"

    def _run(
        self, file_path: str, recursive: bool = False
    ) -> tuple[str, dict[str, Any]]:
        if not file_path.strip():
            raise_blank_path()

        target = self._resolve(file_path)
        display = str(target)
        if not target.exists():
            raise_ocr_not_found(display)
        images = collect_images(target, recursive)
        if not images:
            raise_ocr_no_images(display)
        if not engine_available():
            raise_ocr_no_engine()

        started = time.perf_counter()
        picked = images[:MAX_IMAGES]
        blocks: list[str] = []
        details: list[dict[str, Any]] = []
        total = 0
        truncated = False
        skipped = 0
        for path in picked:
            if total >= MAX_TOTAL_CHARS:
                skipped += 1
                details.append({"path": str(path), "chars": 0, "included": False})
                blocks.append(f"### {path.name}\n(not shown: output budget exhausted)")
                continue
            try:
                lines = ocr_lines(path)
            except OcrEngineMissing:
                raise_ocr_no_engine()
            if lines:
                body = "\n".join(lines)
                if len(body) > MAX_IMAGE_CHARS:
                    body = body[:MAX_IMAGE_CHARS].rstrip() + "…"
                    truncated = True
                block = f"### {path.name}\nsource: {path}\n\n{body}"
            else:
                body = ""
                block = f"### {path.name}\nsource: {path}\n\n(no text recognized)"
            if total + len(block) > MAX_TOTAL_CHARS:
                skipped += 1
                details.append({"path": str(path), "chars": 0, "included": False})
                blocks.append(f"### {path.name}\n(not shown: output budget exhausted)")
                continue
            blocks.append(block)
            total += len(block)
            details.append({"path": str(path), "chars": len(body), "included": True})

        omitted = len(images) - len(picked)
        artifact = {
            "path": display,
            "engine": ENGINE,
            "recursive": recursive,
            "images": details,
            "totalChars": total,
            "truncated": truncated or bool(omitted),
            "durationMs": int((time.perf_counter() - started) * 1000),
        }
        return format_ocr_output(display, ENGINE, blocks, len(images), omitted, skipped), artifact
