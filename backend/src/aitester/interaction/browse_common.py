"""项目工作区文件层原语：路径锁、文本白名单、隐藏段判据、列一层、条目统计、写体。"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, Field

HIDDEN_DIRS = {".git", ".idea", ".vscode", ".locks", "__pycache__", "node_modules", ".obsidian"}
HIDDEN_FILES = {".ds_store", "thumbs.db"}
_NOISE_RE = re.compile(r"\.(pyc|pyo|pack|idx|rev|sample)$")

TEXT_EXT = {".md", ".markdown", ".txt", ".json", ".jsonl", ".py", ".js", ".ts", ".yaml", ".yml",
            ".sql", ".sh", ".bat", ".ini", ".cfg", ".csv", ".html", ".css", ".xml", ".toml",
            ".gitignore", ".log"}
MAX_TEXT = 2 * 1024 * 1024


def is_hidden(name: str) -> bool:
    """单段名隐藏判据：大小写不敏感（Windows 真实大小写不敏感），点前缀与噪音后缀一律隐藏。"""
    lower = name.lower()
    return (lower in HIDDEN_DIRS or lower in HIDDEN_FILES or name.startswith(".")
            or bool(_NOISE_RE.search(lower)))


def hidden_segment(rel_parts: tuple[str, ...]) -> str | None:
    """返回相对路径首个隐藏段（无则 None）；browse 403 与写侧工具共用。"""
    return next((seg for seg in rel_parts if is_hidden(seg)), None)


def mtime_ms(st: os.stat_result) -> int:
    """st_mtime_ns → 整毫秒；读写两侧与乐观锁基线的唯一换算口。"""
    return int(st.st_mtime_ns // 1_000_000)


def resolve_within(root: Path, rel: str, *, outside_detail: str) -> Path:
    """路径锁：拒 NUL、越界（resolve 后必须锁在根内）、隐藏段命中一律 403。"""
    if rel and "\0" in rel:
        raise HTTPException(status_code=403, detail=outside_detail)
    clean = rel.replace("\\", "/").lstrip("/")
    root_r = root.resolve()
    cand = (root_r / clean).resolve() if clean else root_r
    if cand != root_r and root_r not in cand.parents:
        raise HTTPException(status_code=403, detail=outside_detail)
    if hidden_segment(cand.relative_to(root_r).parts):
        raise HTTPException(status_code=403, detail=outside_detail)
    return cand


def rel_of(root: Path, abs: Path) -> str:
    return abs.relative_to(root).as_posix()


def is_text_file(abs: Path) -> bool:
    ext = abs.suffix.lower()
    return ext in TEXT_EXT or ext == ""


def stat_item(p: Path) -> dict[str, Any]:
    st = p.stat()
    return {"size": st.st_size, "mtime": mtime_ms(st)}


def listing(root: Path, target: Path) -> list[dict[str, Any]]:
    """列一层：隐藏剔除、逐条 stat（失败按 0 收敛）、dirs-first（lower() 近似 zh 序）。"""
    try:
        entries = list(target.iterdir())
    except OSError:
        # 瞬时列举失败按空目录收敛（与 stat_item 守卫同口径韧性）
        entries = []
    items = []
    for e in entries:
        if is_hidden(e.name):
            continue
        info: dict[str, Any] = {"name": e.name, "rel": rel_of(root, e), "dir": e.is_dir()}
        try:
            info.update(stat_item(e))
        except OSError:
            info.update({"size": 0, "mtime": 0})
        items.append(info)
    # dirs-first；zh 序用 lower() 近似（Global Constraints 偏差②）
    items.sort(key=lambda i: (not i["dir"], i["name"].lower()))
    return items


class BrowseWriteBody(BaseModel):
    content: str = Field(description="文件全文")
