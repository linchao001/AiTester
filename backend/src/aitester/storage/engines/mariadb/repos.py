"""MariaDB 泛型仓库：与 SQLite 版（sqlite_platform）逐行同构，只有方言不同——
占位符 ``%s`` 与 upsert 语法 ``ON DUPLICATE KEY UPDATE``。

MariaDB 10.x 全系支持 ``ON DUPLICATE KEY UPDATE col = VALUES(col)``；
``VALUES()`` 在此保底写法，真库验证环境为 MariaDB。
"""

from __future__ import annotations

import json
from typing import Any

from aitester.storage.engines.mariadb.connection import MariadbConn
from aitester.storage.json_config_repo import ConfigStorageError


class MariadbConfigRepository:
    """整文档配置仓库：一行一 namespace；save = 单行 upsert；load 缺失 → None，损坏 → ConfigStorageError。"""

    def __init__(self, conn: MariadbConn, namespace: str) -> None:
        self._conn = conn
        self._ns = namespace

    def load(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT doc FROM app_config WHERE namespace = %s", (self._ns,)
        ).fetchone()
        if row is None:
            return None
        try:
            doc = json.loads(row[0])
        except ValueError as exc:
            raise ConfigStorageError(
                f"配置行已损坏：namespace={self._ns}（{exc}）"
            ) from exc
        if not isinstance(doc, dict):
            raise ConfigStorageError(
                f"配置行不是 JSON 对象：namespace={self._ns}"
            )
        return doc

    def save(self, config: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT INTO app_config(namespace, doc) VALUES(%s, %s)"
            " ON DUPLICATE KEY UPDATE doc = VALUES(doc)",
            (self._ns, json.dumps(config, ensure_ascii=False)),
        )


class MariadbLogStore:
    """日志行仓库：分块行——append = 纯 INSERT，read 按 chunk_id 拼接，delete 整组删。"""

    def __init__(self, conn: MariadbConn, scope: str) -> None:
        self._conn = conn
        self._scope = scope

    def append(self, key: str, text: str) -> None:
        self._conn.execute(
            "INSERT INTO logs(scope, log_key, content) VALUES(%s, %s, %s)",
            (self._scope, key, text),
        )

    def read(self, key: str) -> str:
        rows = self._conn.execute(
            "SELECT content FROM logs WHERE scope = %s AND log_key = %s"
            " ORDER BY chunk_id",
            (self._scope, key),
        ).fetchall()
        return "".join(row[0] for row in rows)

    def delete(self, key: str) -> None:
        self._conn.execute(
            "DELETE FROM logs WHERE scope = %s AND log_key = %s", (self._scope, key)
        )