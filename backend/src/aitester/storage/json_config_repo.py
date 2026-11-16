import json
import os
from pathlib import Path
from typing import Any, Protocol


class ConfigStorageError(RuntimeError):
    """配置 JSON 文件读写失败，detail 面向用户且含文件路径。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class JsonConfigRepository(Protocol):
    """运行期配置 JSON 持久化抽象。"""

    def load(self) -> dict[str, Any] | None: ...

    def save(self, config: dict[str, Any]) -> None: ...


class FileJsonConfigRepository:
    """单 JSON 文件实现：同目录临时文件 + os.replace 原子替换。"""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> dict[str, Any] | None:
        if not self._path.exists():
            return None
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigStorageError(f"配置文件已损坏：{self._path}（{exc}）") from exc

    def save(self, config: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # 每进程独占的临时名：固定 ".tmp" 会让两个并发保存互相踩掉对方的半成品
        tmp = self._path.with_name(f"{self._path.name}.{os.getpid()}.tmp")
        try:
            with tmp.open("w", encoding="utf-8") as fh:
                fh.write(json.dumps(config, ensure_ascii=False, indent=2))
                # 落盘再 replace：os.replace 只保证读者看不到半截文件，
                # 不保证内容已经写进磁盘——断电可能留下零长度配置，
                # 而 model_config.json 里的 API Key 是唯一副本。
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self._path)
        finally:
            tmp.unlink(missing_ok=True)
