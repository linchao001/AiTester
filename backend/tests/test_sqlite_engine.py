"""SQLite 平台引擎：文档行 upsert、值保真、日志拼接、迁移幂等、schema/错误契约。本地文件，无门控。"""
import json
import sqlite3
from pathlib import Path

import pytest

from aitester.storage import ConfigStorageError, StorageEngineError, build_platform_storage


def test_document_upsert_round_trip_and_overwrite(tmp_path: Path):
    bundle = build_platform_storage("sqlite://", tmp_path, None)
    assert bundle.engine == "sqlite"
    doc = {"version": 1, "devices": [
        {"id": "dev_1", "name": "设备A", "kind": "M50", "addr": "10.0.0.8",
         "updated": "2026-12-01 10:00"}]}
    bundle.devices.save(doc)
    assert bundle.devices.load() == doc            # 中文无损
    bundle.devices.save({"version": 1, "devices": []})   # 整文档覆盖
    assert bundle.devices.load() == {"version": 1, "devices": []}
    assert bundle.projects.load() is None          # 其他槽位未写过 = None
    bundle.close()


def test_value_fidelity_none_bool_float(tmp_path: Path):
    bundle = build_platform_storage("sqlite://", tmp_path, None)
    doc = {"version": 1, "records": [
        {"status": "success", "finished_at": None, "exit_code": None,
         "started_at": 1764528000.25, "flag": True}]}
    bundle.deploy_records.save(doc)
    assert bundle.deploy_records.load() == doc     # None 保 None、bool 保 bool、float 原样
    bundle.close()


def test_log_store_append_read_delete_and_scope_isolation(tmp_path: Path):
    bundle = build_platform_storage("sqlite://", tmp_path, None)
    assert bundle.deploy_logs.read("t1") == ""     # 不存在的 key → 空串
    bundle.deploy_logs.append("t1", "first\n")
    bundle.deploy_logs.append("t1", "第二段\n")
    assert bundle.deploy_logs.read("t1") == "first\n第二段\n"
    bundle.deploy_logs.delete("t1")
    bundle.deploy_logs.delete("t1")                # 重复删不抛
    assert bundle.deploy_logs.read("t1") == ""
    bundle.deploy_logs.append("k", "d")            # scope 隔离：deploy 与 test_run 同 key 互不可见
    bundle.test_run_logs.append("k", "r")
    assert bundle.deploy_logs.read("k") == "d"
    assert bundle.test_run_logs.read("k") == "r"
    bundle.close()


def test_migration_imports_json_and_is_idempotent(tmp_path: Path):
    # 造 JSON 存量：devices.json + deploy/records.json + deploy/logs/task_1.log
    (tmp_path / "devices.json").write_text(json.dumps(
        {"version": 1, "devices": [{"id": "d1", "name": "旧设备"}]},
        ensure_ascii=False), encoding="utf-8")
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "records.json").write_text(
        '{"version":1,"records":[]}', encoding="utf-8")
    (tmp_path / "deploy" / "logs").mkdir()
    (tmp_path / "deploy" / "logs" / "task_1.log").write_text("旧日志", encoding="utf-8")

    first = build_platform_storage("sqlite://", tmp_path, None)
    assert first.devices.load()["devices"][0]["name"] == "旧设备"
    assert first.deploy_records.load() == {"version": 1, "records": []}
    assert first.deploy_logs.read("task_1") == "旧日志"
    first.close()

    # 模拟重启 + 源文件又被改动：库内已有数据绝不覆盖（幂等只填空）
    (tmp_path / "devices.json").write_text(
        '{"version":1,"devices":[{"id":"d2","name":"新设备"}]}', encoding="utf-8")
    second = build_platform_storage("sqlite://", tmp_path, None)
    assert second.devices.load()["devices"][0]["name"] == "旧设备"
    second.close()


def test_sqlite_dsn_explicit_path(tmp_path: Path):
    db = tmp_path / "sub" / "custom.db"
    bundle = build_platform_storage(f"sqlite:///{db.as_posix()}", tmp_path, None)
    bundle.projects.save({"version": 1, "projects": []})
    assert db.exists()
    assert not (tmp_path / "platform.db").exists()  # 显式路径胜过默认名
    bundle.close()


def test_corrupt_source_skipped_not_fatal(tmp_path: Path):
    (tmp_path / "devices.json").write_text("{ 坏 JSON", encoding="utf-8")
    bundle = build_platform_storage("sqlite://", tmp_path, None)   # 不抛：记 warning 跳过
    assert bundle.devices.load() is None
    bundle.close()


def test_corrupt_target_row_raises_config_error(tmp_path: Path):
    """目标行已损坏 → 抛 ConfigStorageError，绝不静默返回 None（否则会被默认值覆盖）。"""
    bundle = build_platform_storage("sqlite://", tmp_path, None)
    with sqlite3.connect(tmp_path / "platform.db") as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_config(namespace, doc)"
            " VALUES('devices', '{ 坏 JSON')"
        )
    with pytest.raises(ConfigStorageError):
        bundle.devices.load()
    bundle.close()


def test_newer_schema_version_refuses_startup(tmp_path: Path):
    """库比程序新（schema_version > 支持版本）→ 拒绝启动，不按旧结构静默读写。"""
    bundle = build_platform_storage("sqlite://", tmp_path, None)
    bundle.close()
    with sqlite3.connect(tmp_path / "platform.db") as conn:
        conn.execute("UPDATE store_meta SET value = '2' WHERE key = 'schema_version'")
    with pytest.raises(StorageEngineError):
        build_platform_storage("sqlite://", tmp_path, None)