"""存储引擎注册表（SPI）：按 DSN scheme 分发引擎，产出统一的 PlatformStorage bundle。

服务层与 main.py 只面向 bundle / ports，不 import 任何具体引擎实现。
新增引擎 = 实现 ``factory(dsn, root, paths) -> PlatformStorage`` + ``register_engine()``。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import astuple, dataclass
from pathlib import Path

from aitester.storage.ports import ConfigRepository, LogStore


class StorageEngineError(RuntimeError):
    """DSN 指向未注册的存储引擎，或引擎初始化失败。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class StoragePaths:
    """create_app 的 9 个路径覆盖位（None = 用 root 下的默认位置）。"""

    model_config_path: Path | None = None
    capability_config_path: Path | None = None
    projects_path: Path | None = None
    devices_path: Path | None = None
    deploy_dir: Path | None = None
    test_projects_path: Path | None = None
    test_runs_dir: Path | None = None
    memory_config_path: Path | None = None
    knowledge_config_path: Path | None = None


@dataclass(frozen=True)
class PlatformStorage:
    """一个引擎产出的全部平台数据端口：7 份配置文档 + 2 组（记录, 日志）。"""

    engine: str
    model_config: ConfigRepository
    capability_config: ConfigRepository
    projects: ConfigRepository
    devices: ConfigRepository
    test_projects: ConfigRepository
    memory_config: ConfigRepository
    knowledge_config: ConfigRepository
    deploy_records: ConfigRepository
    deploy_logs: LogStore
    test_run_records: ConfigRepository
    test_run_logs: LogStore
    close: Callable[[], None]
    """释放引擎持有的连接；JSON 等无状态引擎传 no-op。"""


EngineFactory = Callable[[str, Path, StoragePaths], PlatformStorage]
_ENGINES: dict[str, EngineFactory] = {}


def register_engine(scheme: str, factory: EngineFactory) -> None:
    _ENGINES[scheme.strip().lower()] = factory


def build_platform_storage(
    dsn: str, root: Path, paths: StoragePaths | None = None
) -> PlatformStorage:
    dsn = (dsn or "").strip()
    paths = paths or StoragePaths()
    root = Path(root)
    if not dsn:
        # 一期默认规则：无路径覆盖 → SQLite 平台库（root/platform.db，构造时建表
        # 并幂等导入 JSON 存量）；有覆盖（测试/兼容）→ JSON 文件，与改造前逐字节一致。
        has_override = any(v is not None for v in astuple(paths))
        scheme = "sqlite" if not has_override else "json-files"
    else:
        scheme = dsn.split(":", 1)[0].strip().lower()
    factory = _ENGINES.get(scheme)
    if factory is None:
        # 不回显原始 DSN：连接串可能带密码
        known = ", ".join(sorted(_ENGINES)) or "（无）"
        raise StorageEngineError(
            f"不支持的存储引擎 DSN：{scheme}（可用引擎：{known}）"
        )
    try:
        return factory(dsn, root, paths)
    except StorageEngineError:
        raise
    except Exception as exc:
        raise StorageEngineError(
            f"存储引擎初始化失败（{type(exc).__name__}）：{exc}"
        ) from exc


# 内置引擎自注册（import 本包即生效）
from aitester.storage.engines import json_files as _json_files  # noqa: E402

register_engine("json", _json_files.build_json_engine)
register_engine("json-files", _json_files.build_json_engine)

from aitester.storage.engines import sqlite_platform as _sqlite_platform  # noqa: E402,F401

from aitester.storage.engines import mariadb as _mariadb  # noqa: E402,F401

from aitester.storage.engines import postgres as _postgres  # noqa: E402,F401