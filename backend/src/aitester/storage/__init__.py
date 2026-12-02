"""存储层：引擎中立端口（ports）+ JSON 文件/SQLite 现实现 + 引擎注册表（engines）。"""
from aitester.storage.base import Repository
from aitester.storage.in_memory import InMemoryRepository
from aitester.storage.engines.log_files import FileLogStore
from aitester.storage.json_config_repo import (
    ConfigStorageError,
    FileJsonConfigRepository,
    JsonConfigRepository,
)
from aitester.storage.ports import (
    ConfigRepository,
    LogStore,
    ProjectStoreBackend,
    TaskStoreProtocol,
)
from aitester.storage.sqlite import open_store

__all__ = [
    "Repository",
    "InMemoryRepository",
    "ConfigStorageError",
    "FileJsonConfigRepository",
    "JsonConfigRepository",
    "FileLogStore",
    "ConfigRepository",
    "LogStore",
    "ProjectStoreBackend",
    "TaskStoreProtocol",
    "open_store",
]