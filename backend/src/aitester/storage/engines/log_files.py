"""文件日志引擎件：``<root>/<key>.log``，与旧内联落盘行为逐字节一致。

append 时 mkdir -p 并 UTF-8 追加；read 用 errors="replace" 容错；delete 缺文件不抛。
root 为 None 时全部空操作（与旧 ``_log_dir=None`` 的行为一致）。
"""

from __future__ import annotations

from pathlib import Path


class FileLogStore:
    """落盘 ``<root>/<key>.log``，实现 ports.LogStore。"""

    def __init__(self, root: Path | None) -> None:
        self._root = root

    def _path(self, key: str) -> Path | None:
        return self._root / f"{key}.log" if self._root is not None else None

    def append(self, key: str, text: str) -> None:
        path = self._path(key)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(text)

    def read(self, key: str) -> str:
        path = self._path(key)
        if path is None or not path.exists():
            return ""
        return path.read_text(encoding="utf-8", errors="replace")

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path is not None:
            path.unlink(missing_ok=True)