"""存储层：引擎中立端口（ports）+ 引擎注册表（engines）+ JSON 文件/SQLite 现实现。"""
from aitester.storage.base import Repository
from aitester.storage.engines import (
    PlatformStorage,
    StorageEngineError,
    StoragePaths,
    build_platform_storage,
    register_engine,
)
from aitester.storage.checkpoints import build_checkpoint_backend
from aitester.storage.engines.log_files import FileLogStore
from aitester.storage.in_memory import InMemoryRepository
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
    "PlatformStorage",
    "StorageEngineError",
    "StoragePaths",
    "build_platform_storage",
    "build_checkpoint_backend",
    "register_engine",
    "open_store",
]