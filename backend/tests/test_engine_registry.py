"""引擎注册表：scheme 分发、bundle 字段装配、未知引擎报错。不依赖真库。"""
from pathlib import Path

import pytest

from aitester.storage import (
    FileJsonConfigRepository,
    FileLogStore,
    StorageEngineError,
    StoragePaths,
    build_platform_storage,
    register_engine,
)
from aitester.storage.engines import PlatformStorage


def _paths(tmp_path: Path) -> StoragePaths:
    return StoragePaths(
        model_config_path=tmp_path / "m.json",
        capability_config_path=tmp_path / "c.json",
        projects_path=tmp_path / "projects.json",
        devices_path=tmp_path / "devices.json",
        deploy_dir=tmp_path / "deploy",
        test_projects_path=tmp_path / "test_projects.json",
        test_runs_dir=tmp_path / "test_runs",
        memory_config_path=tmp_path / "memory.json",
        knowledge_config_path=tmp_path / "kb.json",
    )


def test_empty_dsn_with_overrides_builds_json_engine(tmp_path: Path):
    bundle = build_platform_storage("", tmp_path, _paths(tmp_path))
    assert bundle.engine == "json-files"
    assert isinstance(bundle.model_config, FileJsonConfigRepository)
    assert isinstance(bundle.deploy_logs, FileLogStore)
    assert bundle.deploy_logs.read("nope") == ""      # LogStore 端口可用
    bundle.devices.save({"version": 1, "devices": []})
    assert (tmp_path / "devices.json").exists()       # 路径覆盖生效
    bundle.close()                                     # JSON 引擎 close 是 no-op


def test_json_engine_defaults_without_overrides(tmp_path: Path):
    bundle = build_platform_storage("json://", tmp_path, None)  # 显式 JSON
    bundle.projects.save({"version": 1, "projects": []})
    assert (tmp_path / "projects.json").exists()       # 无覆盖 → root 下默认名
    bundle.deploy_records.save({"version": 1, "records": []})
    assert (tmp_path / "deploy" / "records.json").exists()
    bundle.test_run_logs.append("tr_x", "hi")
    assert (tmp_path / "test_runs" / "logs" / "tr_x.log").read_text(encoding="utf-8") == "hi"


def test_unknown_scheme_rejected(tmp_path: Path):
    with pytest.raises(StorageEngineError, match="mongodb"):
        build_platform_storage("mongodb://u:p@h/db", tmp_path, _paths(tmp_path))


def test_register_engine_dispatch(tmp_path: Path):
    built = {}

    def fake_engine(dsn: str, root: Path, paths: StoragePaths) -> PlatformStorage:
        built["args"] = (dsn, root, paths)
        return build_platform_storage("json://", root, paths)  # 复用 JSON bundle 占位

    register_engine("test-fake", fake_engine)
    bundle = build_platform_storage("test-fake://whatever", tmp_path, _paths(tmp_path))
    assert bundle.engine == "json-files"
    assert built["args"][0] == "test-fake://whatever"
    assert built["args"][1] == tmp_path