"""PostgreSQL 引擎：文档行泛型仓库 + 复用引擎无关迁移器。

DSN：``postgresql://user:password@host:port/database``（密码特殊字符 URL 编码）。
首次装配建表并幂等导入 JSON 存量（只填空行/空 key，绝不覆盖库内已有数据）。
"""

from __future__ import annotations

from pathlib import Path

from aitester.storage.engines import (
    PlatformStorage,
    StoragePaths,
    register_engine,
)
from aitester.storage.engines.migrate_json import migrate_json_store
from aitester.storage.engines.postgres.connection import PostgresConn, parse_dsn
from aitester.storage.engines.postgres.repos import (
    PostgresConfigRepository,
    PostgresLogStore,
)


def postgres_engine(dsn: str, root: Path, paths: StoragePaths) -> PlatformStorage:
    conn = PostgresConn(parse_dsn(dsn))
    storage = PlatformStorage(
        engine="postgres",
        model_config=PostgresConfigRepository(conn, "model_config"),
        capability_config=PostgresConfigRepository(conn, "capability_config"),
        projects=PostgresConfigRepository(conn, "projects"),
        devices=PostgresConfigRepository(conn, "devices"),
        test_projects=PostgresConfigRepository(conn, "test_projects"),
        memory_config=PostgresConfigRepository(conn, "memory_config"),
        knowledge_config=PostgresConfigRepository(conn, "knowledge_config"),
        deploy_records=PostgresConfigRepository(conn, "deploy_records"),
        deploy_logs=PostgresLogStore(conn, "deploy"),
        test_run_records=PostgresConfigRepository(conn, "test_run_records"),
        test_run_logs=PostgresLogStore(conn, "test_run"),
        close=conn.close,
    )
    migrate_json_store(root, paths, storage)   # 引擎无关迁移器：与 SQLite 共用一份
    return storage


register_engine("postgresql", postgres_engine)
register_engine("postgres", postgres_engine)