"""存储层：实体持久化抽象 + 配置读写 + 项目级 SQLite。"""
from aitester.storage.base import Repository
from aitester.storage.in_memory import InMemoryRepository
from aitester.storage.json_config_repo import (
    ConfigStorageError,
    FileJsonConfigRepository,
    JsonConfigRepository,
)
from aitester.storage.sqlite import open_store

__all__ = [
    "Repository",
    "InMemoryRepository",
    "ConfigStorageError",
    "FileJsonConfigRepository",
    "JsonConfigRepository",
    "open_store",
]
