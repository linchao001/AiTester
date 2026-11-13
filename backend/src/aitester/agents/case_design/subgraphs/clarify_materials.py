"""澄清子图的材料读取器：把 PRD 引用的配图（OCR）与同批 HTML 原型读成文本。

**只服务 clarify 子图**，不是智能体级共享能力：材料发现规则（哪些目录算材料、
同名图怎么去重、页面无可见文本时怎么退到图片 OCR）是这条澄清工作流的口径，
别的子图不继承它。

PRD 正文仍是需求的唯一来源，两类材料都只是补充：

- 配图 OCR：图片即需求证据，但只用来补全正文写到的细节；与正文冲突以正文为准，
  不得据此新增正文没提的需求；
- HTML 原型：只作参考，PRD 没写的内容一律忽略，只能用来确认正文已写内容的界面
  位置与控件形态。

两张材料都单独成段返回，不改写 `prd_text`（原文）与 `base_text`（本轮底稿）——
第二轮底稿换成上一轮产物时，材料还在状态里，不用重读重识别。

**为什么不走工具调用**：clarify 是固定工作流，模型不决定读哪个文件；材料还必须进
state 供五个判断点在多轮里反复引用，走 messages 会每轮重付这份 OCR。所以这里直读、
读进状态，与「read 工具只用来留观察记录」那条分工一致。

抽取能力本身都在层外复用：HTML 在 `adapters/materials/html`（也是 `read_html` 工具的
实现），OCR 引擎在 `adapters/tools/ocr_tools`（也是 `ocr` 工具的实现）——本模块不留第二套。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from aitester.adapters.tools.html_tools.extract import analyze_page, html_title, read_html
from aitester.adapters.tools.ocr_tools.engine import OcrEngineMissing, ocr_lines

_IMG_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"})
_HTML_EXTS = frozenset({".html", ".htm"})
# markdown 里的图片/链接引用，与 HTML 里的 <img src>：原型截图也常在正文里被引用。
_IMG_REF = re.compile(r"\(([^)\n]+?\.(?:png|jpe?g|webp|bmp|gif|tiff?))", re.IGNORECASE)
_HTML_REF = re.compile(r"""([^\s"'`()\[\]<>，。；：、]+\.html?)""", re.IGNORECASE)
# 材料可能在 PRD 同层，也可能在常见的附件/原型子目录里（Axure 导出会再套一层）。
_MATERIAL_DIRS = ("", "images", "img", "assets", "图片和附件", "prototype", "原型")
# 目录扫描里跳过纯装饰图：图标识别不出业务信息，白花 OCR 预算。
_SKIP_NAME = re.compile(r"(icon|logo|favicon|avatar|sprite)", re.IGNORECASE)
# 材料正文不设字数上限：抽到什么给什么，剪掉了什么记在每页的「覆盖」账本里。
# 只剩两个图片上限——OCR 是逐张识别的耗时成本，图片又是原型的截图而不是原型本身。
_MAX_IMAGES = 8
# 图片化原型兜底时最多读几张图：图的顺序就是信息顺序，后面的先不读。
_MAX_PROTO_IMAGES = 3
# 原型页里点名的配图：只用来在页面没有可见文本时兜底 OCR。
_IMG_SRC_RE = re.compile(r"""<img\b[^>]*\bsrc\s*=\s*["']([^"']+)["']""", re.IGNORECASE)


@dataclass(frozen=True)
class Materials:
    """需求的两类补充材料；空串表示这条需求没有这类材料。"""

    ocr: str = ""
    prototype: str = ""


# ---------------------------------------------------------------- 定位


def _resolve_ref(base: Path, ref: str) -> Path | None:
    """相对路径按材料基准目录解析；远程与内联资源不读。"""
    raw = ref.strip().strip("<>").strip()
    if not raw or raw.startswith(("http://", "https://", "data:")):
        return None
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        candidate = candidate.resolve()
    except OSError:
        return None
    return candidate if candidate.is_file() else None


def _iter_files(folder: Path, exts: frozenset[str], depth: int) -> Iterator[Path]:
    """按层扫目录：depth=0 只看本层，depth=1 再进一层（附件目录常见再套一层）。"""
    if depth < 0 or not folder.is_dir():
        return
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            is_dir = entry.is_dir()
        except OSError:
            continue
        if is_dir:
            yield from _iter_files(entry, exts, depth - 1)
        elif entry.suffix.lower() in exts:
            yield entry


def _dedup_key(path: Path) -> str:
    """去重键：同一个文件可能以长路径与 8.3 短名两种写法出现，不能让同一张图被收两遍。"""
    try:
        return os.path.normcase(str(path.resolve()))
    except OSError:
        return os.path.normcase(str(path))


def _collect(
    base: Path, text: str, ref_re: re.Pattern[str], exts: frozenset[str],
    limit: int | None = None,
) -> list[Path]:
    """正文点名的文件优先，其次同层与附件/原型目录里的同类文件。

    `limit=None` 表示不限量：原型页面属于「该读全」的材料，页面数不该被预算切掉。
    """
    picked: list[Path] = []
    seen: set[str] = set()
    for match in ref_re.finditer(text or ""):
        path = _resolve_ref(base, match.group(1))
        if path is None or path.suffix.lower() not in exts:
            continue
        key = _dedup_key(path)
        if key in seen:
            continue
        seen.add(key)
        picked.append(path)
        if limit is not None and len(picked) >= limit:
            return picked
    for rel in _MATERIAL_DIRS:
        folder = base / rel if rel else base
        for path in _iter_files(folder, exts, 0 if not rel else 1):
            if limit is not None and len(picked) >= limit:
                return picked
            if _SKIP_NAME.search(path.stem):
                continue
            key = _dedup_key(path)
            if key in seen:
                continue
            seen.add(key)
            picked.append(path)
    return picked


def collect_images(base: Path, text: str) -> list[Path]:
    return _collect(base, text, _IMG_REF, _IMG_EXTS, _MAX_IMAGES)


def collect_prototypes(base: Path, text: str) -> list[Path]:
    return _collect(base, text, _HTML_REF, _HTML_EXTS)



# ---------------------------------------------------------------- 组装


def _ocr_block(images: list[Path]) -> str:
    if not images:
        return ""
    header = ("## 需求配图 OCR（图片即需求证据：只补全正文细节，与正文冲突以正文为准，"
              "不得新增正文没提的需求）")
    blocks: list[str] = []
    blind = False
    for path in images:
        try:
            lines = ocr_lines(path)
        except OcrEngineMissing:
            # 环境没装 RapidOCR：如实说明并给出配图清单，别让模型以为图是空的。
            listing = "\n".join(f"- `{p}`" for p in images)
            return (f"{header}\n\n> 注：本机未安装 RapidOCR，配图未做识别；"
                    f"以下仅列出正文引用的配图。\n\n{listing}")
        if not lines:
            blind = True
            blocks.append(f"### {path.name}\n- 来源：`{path}`\n- 识别文字：（未识别到文字）")
            continue
        body = "\n".join(lines)
        blocks.append(f"### {path.name}\n- 来源：`{path}`\n- 识别文字：\n\n{body}")
    if blind:
        header += "\n> 注：部分配图未识别出文字，已列出的文件名仍说明正文存在这些配图。"
    return f"{header}\n\n" + "\n\n".join(blocks)


def _prototype_images(path: Path, raw: str) -> list[Path]:
    """图片化原型要读的图：先认页面里点名的，再退到同目录的（跳过图标装饰）。"""
    picked: list[Path] = []
    seen: set[str] = set()
    for match in _IMG_SRC_RE.finditer(raw or ""):
        found = _resolve_ref(path.parent, match.group(1))
        if found is None or found.suffix.lower() not in _IMG_EXTS:
            continue
        key = _dedup_key(found)
        if key in seen:
            continue
        seen.add(key)
        picked.append(found)
        if len(picked) >= _MAX_PROTO_IMAGES:
            return picked
    for folder in (path.parent, path.parent / "images", path.parent / "img"):
        for image in _iter_files(folder, _IMG_EXTS, 0):
            if len(picked) >= _MAX_PROTO_IMAGES:
                return picked
            if _SKIP_NAME.search(image.stem):
                continue
            key = _dedup_key(image)
            if key in seen:
                continue
            seen.add(key)
            picked.append(image)
    return picked


def _image_prototype_text(path: Path, raw: str) -> str:
    """图片化原型兜底：页面没有可见文本时，把图上的字读出来。

    读不出也要说明白：这页原型不是空的，只是这一层读不到。
    """
    images = _prototype_images(path, raw)
    if not images:
        return "（本页无可见文本，疑似图片原型；未找到可识别的配图）"
    blocks: list[str] = []
    blind: list[str] = []
    for image in images:
        try:
            lines = ocr_lines(image)
        except OcrEngineMissing:
            listing = "\n".join(f"- `{item}`" for item in images)
            return ("（本页无可见文本，疑似图片原型；本机未安装 RapidOCR，"
                    f"图上的文字未识别）\n{listing}")
        if not lines:
            blind.append(image.name)
            continue
        body = "\n".join(lines)
        blocks.append(f"- `{image.name}` 识别文字：\n\n{body}")
    if not blocks:
        return ("（本页无可见文本，疑似图片原型；配图未识别到文字："
                f"{'、'.join(blind)}）")
    note = "（本页无可见文本，疑似图片原型，以下为配图 OCR）\n\n" + "\n\n".join(blocks)
    if blind:
        note += f"\n\n> 注：{'、'.join(blind)} 未识别到文字。"
    return note


def _prototype_block(paths: list[Path]) -> str:
    if not paths:
        return ""
    blocks: list[str] = []
    for path in paths:
        raw = read_html(path)
        title = html_title(raw, path.stem)
        body, coverage = analyze_page(raw)
        if not body:
            body = _image_prototype_text(path, raw)
        # 带上原文路径与读取账本：判断材料缺不缺、要不要回读整页原文，都靠这两行。
        blocks.append(f"### {path.name}（原型页面：{title}）\n"
                      f"- 来源：`{path}`\n"
                      f"> 覆盖：{coverage.line()}\n\n{body}")
    if not blocks:
        return ""
    parts = ["## HTML 原型（仅作参考：PRD 没写的内容一律忽略，不得据此新增需求；"
             "「［必填］/［禁用］/［最多 N 字］/［标签页］/［隐藏内容］」这类标记"
             "只用来确认正文已写到的控件形态、文案与校验）"]
    parts.append("\n\n".join(blocks))
    return "\n\n".join(parts)


def read_materials(prd: Path | None, cwd: Path, text: str) -> Materials:
    """读一条需求的补充材料。

    `prd` 是需求原文（找不到时为 None，此时以 `cwd` 为基准找正文点名的文件）；
    `text` 是需求原文或用户这句话——只有它点名的材料才会被优先收进来。
    任何一步读不出来都不抛：材料是补充，不该把澄清整条链路带崩。
    """
    base = prd.parent if prd is not None else cwd
    try:
        images = collect_images(base, text)
    except OSError:
        images = []
    try:
        prototypes = collect_prototypes(base, text)
    except OSError:
        prototypes = []
    return Materials(ocr=_ocr_block(images), prototype=_prototype_block(prototypes))
