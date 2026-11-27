"""记忆库落点：``~/.AiTester/mem``，与项目目录完全解耦。

hy-memory 的全部本地存储都由单一根派生（``MEMORY_DATA_DIR``，缺省
``~/.hy_memory``）：``data/vector_db``、``data/kuzu_db``、``data/cache.db``、
``data/history.db``、``data/coding_memory.db``。改根即可整体搬家，所以这里既给出
根，也给出逐项显式路径——服务层构造 client 时两者都要用（env 先设、from_dict 再钉一遍）。
"""

from __future__ import annotations

from pathlib import Path

from aitester import config as app_config

MEM_DIRNAME = "mem"

# 相对 data 目录的落点（键名只在本模块与服务层之间流转，不外泄给前端）
_DB_LAYOUT = {
    "vector_db": "vector_db",
    "kuzu_db": "kuzu_db",
    "cache": "cache.db",
    "history": "history.db",
    "coding_memory": "coding_memory.db",
}


def memory_root() -> Path:
    """记忆库根：``~/.AiTester/mem``（每次现取，测试改 ``config.APP_DATA_DIR`` 即改道）。"""
    return app_config.app_data_dir() / MEM_DIRNAME


def memory_data_dir() -> Path:
    """hy-memory 的数据目录：``~/.AiTester/mem/data``。"""
    return memory_root() / "data"


def memory_db_paths() -> dict[str, str]:
    """各后端落点的绝对路径（字符串，直接喂 hy-memory 的 config）。"""
    data = memory_data_dir()
    return {name: str(data / rel) for name, rel in _DB_LAYOUT.items()}
