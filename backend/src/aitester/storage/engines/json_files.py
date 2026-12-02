"""JSON 文件引擎：平台数据全部落 root 下的 JSON 文件与 .log（兼容引擎）。

布局与改造前逐字节一致（``<root>/model_config.json``、``<root>/deploy/records.json``、
``<root>/deploy/logs/<task_id>.log`` …），``StoragePaths`` 非空位逐个覆盖。
"""
from __future__ import annotations

from pathlib import Path

# 包 __init__ 在底部才 import 本模块，此时 PlatformStorage/StoragePaths 已定义
from aitester.storage.engines import PlatformStorage, StoragePaths
from aitester.storage.engines.log_files import FileLogStore
from aitester.storage.json_config_repo import FileJsonConfigRepository

ENGINE = "json-files"


def build_json_engine(dsn: str, root: Path, paths: StoragePaths | None) -> PlatformStorage:
    p = paths or StoragePaths()

    def doc(override: Path | None, *parts: str) -> FileJsonConfigRepository:
        return FileJsonConfigRepository(
            override if override is not None else root.joinpath(*parts)
        )

    deploy_dir = p.deploy_dir if p.deploy_dir is not None else root / "deploy"
    runs_dir = p.test_runs_dir if p.test_runs_dir is not None else root / "test_runs"
    return PlatformStorage(
        engine=ENGINE,
        model_config=doc(p.model_config_path, "model_config.json"),
        capability_config=doc(p.capability_config_path, "capability_config.json"),
        projects=doc(p.projects_path, "projects.json"),
        devices=doc(p.devices_path, "devices.json"),
        test_projects=doc(p.test_projects_path, "test_projects.json"),
        memory_config=doc(p.memory_config_path, "memory_config.json"),
        knowledge_config=doc(p.knowledge_config_path, "knowledge_config.json"),
        deploy_records=FileJsonConfigRepository(deploy_dir / "records.json"),
        deploy_logs=FileLogStore(deploy_dir / "logs"),
        test_run_records=FileJsonConfigRepository(runs_dir / "records.json"),
        test_run_logs=FileLogStore(runs_dir / "logs"),
        close=lambda: None,
    )