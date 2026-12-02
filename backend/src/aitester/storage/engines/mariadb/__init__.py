"""MariaDB 引擎：文档行泛型仓库 + 复用引擎无关迁移器。

DSN：``mariadb://user:password@host:port/database``（密码特殊字符 URL 编码）。
首次装配建表并幂等导入 JSON 存量（只填空行/空 key，绝不覆盖库内已有数据）。
"""

from __future__ import annotations

from pathlib import Path

from aitester.storage.engines import (
    PlatformStorage,
    StoragePaths,
    register_engine,
)
from aitester.storage.engines.mariadb.connection import MariadbConn, parse_dsn
from aitester.storage.engines.mariadb.repos import (
    MariadbConfigRepository,
    MariadbLogStore,
)
from aitester.storage.engines.migrate_json import migrate_json_store


def mariadb_engine(dsn: str, root: Path, paths: StoragePaths) -> PlatformStorage:
    conn = MariadbConn(parse_dsn(dsn))
    storage = PlatformStorage(
        engine="mariadb",
        model_config=MariadbConfigRepository(conn, "model_config"),
        capability_config=MariadbConfigRepository(conn, "capability_config"),
        projects=MariadbConfigRepository(conn, "projects"),
        devices=MariadbConfigRepository(conn, "devices"),
        test_projects=MariadbConfigRepository(conn, "test_projects"),
        memory_config=MariadbConfigRepository(conn, "memory_config"),
        knowledge_config=MariadbConfigRepository(conn, "knowledge_config"),
        deploy_records=MariadbConfigRepository(conn, "deploy_records"),
        deploy_logs=MariadbLogStore(conn, "deploy"),
        test_run_records=MariadbConfigRepository(conn, "test_run_records"),
        test_run_logs=MariadbLogStore(conn, "test_run"),
        close=conn.close,
    )
    migrate_json_store(root, paths, storage)   # 引擎无关迁移器：与 SQLite 共用一份
    return storage


register_engine("mariadb", mariadb_engine)