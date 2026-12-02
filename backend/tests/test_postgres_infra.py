"""PostgreSQL 引擎基础设施（无门控，不连真库）：
DSN 解析、文档行 DDL 形状、连接失败的错误包装（不静默回落、不泄露密码）。"""
from pathlib import Path

import pytest

from aitester.storage import StorageEngineError, build_platform_storage
from aitester.storage.engines.postgres.connection import DDL, parse_dsn


def test_parse_dsn_decodes_url_encoded_password():
    t = parse_dsn("postgresql://root:p%40ss%21@127.0.0.1:5433/aitester")
    assert (t.host, t.port, t.user, t.password, t.database) == (
        "127.0.0.1", 5433, "root", "p@ss!", "aitester")    # %40→@、%21→!


def test_parse_dsn_defaults_port_and_empty_password():
    t = parse_dsn("postgresql://root@db.local/aitester")
    assert t.port == 5432
    assert t.password == ""


def test_parse_dsn_rejects_missing_database():
    with pytest.raises(ValueError):
        parse_dsn("postgresql://root@db.local")


def test_ddl_is_document_row_pg_native():
    joined = " ".join(DDL).lower()
    assert "namespace" in joined                     # 文档行主键
    assert "doc text" in joined                      # 整文档列：TEXT 无长度上限
    assert "chunk_id" in joined and "bigserial" in joined   # 日志分块行 + 全局追加序
    assert "store_meta" in joined                    # schema 版本保护
    assert "create index if not exists logs_key" in joined


def test_connection_refused_raises_engine_error_without_password(tmp_path: Path):
    """引擎失败绝不静默回落；DSN 密码不得泄露到错误信息。
    127.0.0.1:1 是保留端口，连接被拒绝即刻失败——不依赖外部 PG，也不等超时。"""
    with pytest.raises(StorageEngineError) as ei:
        build_platform_storage(
            "postgresql://root:secret_pw@127.0.0.1:1/aitester", tmp_path, None)
    assert "secret_pw" not in str(ei.value)
    assert "secret_pw" not in repr(ei.value)