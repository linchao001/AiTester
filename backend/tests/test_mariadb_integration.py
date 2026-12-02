"""MariaDB 引擎集成测试：需要真库，未设置 AITESTER_MARIADB_DSN 时整文件 skip。

DSN 必须指向一次性测试库（用例会清空其中 app_config/logs 两张表）。本机起库：
  docker run --rm -e MARIADB_ROOT_PASSWORD=root -e MARIADB_DATABASE=aitester_test \\
    -p 3306:3306 mariadb:11
运行：
  AITESTER_MARIADB_DSN='mariadb://root:root@127.0.0.1:3306/aitester_test' \\
    uv run pytest tests/test_mariadb_integration.py -v

用例镜像 test_sqlite_engine.py 的核心语义（文档行 upsert、值保真、日志分块、迁移幂等、
错误契约、schema 版本）：同一端口的语义必须在每个引擎上一致。显式库路径只对 SQLite 有意义；
源文件损坏跳过由共用迁移器覆盖。
"""
import json
import os
from pathlib import Path

import pytest

_DSN = os.environ.get("AITESTER_MARIADB_DSN", "")
pytestmark = pytest.mark.skipif(
    not _DSN, reason="未设置 AITESTER_MARIADB_DSN（须指向一次性测试库）"
)

from aitester.storage import (
    ConfigStorageError,
    StorageEngineError,
    build_platform_storage,
)


@pytest.fixture()
def clean_db():
    """用例间清空文档表并复位 schema_version：互不影响（DSN 指向的必须是可清空的测试库）。"""
    from aitester.storage.engines.mariadb.connection import MariadbConn, parse_dsn

    conn = MariadbConn(parse_dsn(_DSN))
    conn.execute("DELETE FROM app_config", ())
    conn.execute("DELETE FROM logs", ())
    conn.execute("UPDATE store_meta SET `value` = '1' WHERE `key` = 'schema_version'", ())
    conn.close()


@pytest.fixture()
def bundle(clean_db, tmp_path: Path):
    b = build_platform_storage(_DSN, tmp_path, None)
    yield b
    b.close()


def test_document_upsert_round_trip_and_overwrite(bundle):
    assert bundle.engine == "mariadb"
    doc = {"version": 1, "devices": [
        {"id": "dev_1", "name": "设备A", "kind": "M50", "addr": "10.0.0.8",
         "updated": "2026-12-01 10:00"}]}
    bundle.devices.save(doc)
    assert bundle.devices.load() == doc                  # utf8mb4 中文无损
    bundle.devices.save({"version": 1, "devices": []})   # 整文档覆盖
    assert bundle.devices.load() == {"version": 1, "devices": []}
    assert bundle.projects.load() is None                # 其他 namespace 未写过


def test_value_fidelity_none_bool_float(bundle):
    doc = {"version": 1, "records": [
        {"status": "success", "finished_at": None, "exit_code": None,
         "started_at": 1764528000.25, "flag": True}]}
    bundle.deploy_records.save(doc)
    assert bundle.deploy_records.load() == doc           # None/bool/float 往返无损


def test_log_store_append_read_delete_and_scope_isolation(bundle):
    assert bundle.deploy_logs.read("t1") == ""           # 不存在的 key → 空串
    bundle.deploy_logs.append("t1", "first\n")
    bundle.deploy_logs.append("t1", "第二段\n")
    assert bundle.deploy_logs.read("t1") == "first\n第二段\n"
    bundle.deploy_logs.delete("t1")
    bundle.deploy_logs.delete("t1")                      # 重复删不抛
    assert bundle.deploy_logs.read("t1") == ""
    bundle.deploy_logs.append("k", "d")                  # scope 隔离
    bundle.test_run_logs.append("k", "r")
    assert bundle.deploy_logs.read("k") == "d"
    assert bundle.test_run_logs.read("k") == "r"


def test_migration_imports_json_and_is_idempotent(clean_db, tmp_path: Path):
    (tmp_path / "devices.json").write_text(json.dumps(
        {"version": 1, "devices": [{"id": "d1", "name": "旧设备"}]},
        ensure_ascii=False), encoding="utf-8")

    first = build_platform_storage(_DSN, tmp_path, None)
    assert first.devices.load()["devices"][0]["name"] == "旧设备"
    first.close()

    # 模拟重启 + 源文件又被改动：库内已有数据绝不覆盖（幂等只填空）
    (tmp_path / "devices.json").write_text(
        '{"version":1,"devices":[{"id":"d2","name":"新设备"}]}', encoding="utf-8")
    second = build_platform_storage(_DSN, tmp_path, None)
    assert second.devices.load()["devices"][0]["name"] == "旧设备"
    second.close()


def test_corrupt_target_row_raises_config_error(clean_db, tmp_path: Path):
    """与 SQLite 版同一错误契约：目标行损坏 → ConfigStorageError，不静默返回 None。"""
    from aitester.storage.engines.mariadb.connection import MariadbConn, parse_dsn

    conn = MariadbConn(parse_dsn(_DSN))
    conn.execute(
        "INSERT INTO app_config(namespace, doc) VALUES('devices', '{ 坏 JSON')"
        " ON DUPLICATE KEY UPDATE doc = VALUES(doc)", ())
    conn.close()
    b = build_platform_storage(_DSN, tmp_path, None)     # 无 JSON 存量，不触发迁移
    with pytest.raises(ConfigStorageError):
        b.devices.load()
    b.close()


def test_newer_schema_version_refuses_startup(clean_db, tmp_path: Path):
    """与 SQLite 版同一保护：库比程序新 → 拒绝启动，不按旧结构静默读写。"""
    from aitester.storage.engines.mariadb.connection import MariadbConn, parse_dsn

    conn = MariadbConn(parse_dsn(_DSN))
    conn.execute(
        "UPDATE store_meta SET `value` = '2' WHERE `key` = 'schema_version'", ())
    conn.close()
    try:
        with pytest.raises(StorageEngineError):
            build_platform_storage(_DSN, tmp_path, None)
    finally:
        # 复位共享测试库，避免污染后续测试文件（裸连接绕过 __init__ 的版本校验）
        import pymysql

        t = parse_dsn(_DSN)
        raw = pymysql.connect(
            host=t.host, port=t.port, user=t.user, password=t.password,
            database=t.database, charset="utf8mb4", autocommit=True,
        )
        with raw.cursor() as cur:
            cur.execute(
                "UPDATE store_meta SET `value` = '1' WHERE `key` = 'schema_version'")
        raw.close()