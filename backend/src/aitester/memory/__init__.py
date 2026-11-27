"""记忆层：Hy Memory（hy-memory 2.0）的唯一封装点。

存储与项目空间无关：全部落 ``~/.AiTester/mem``，跨项目共享一份记忆库。
智能体层通过 ``MemoryService`` 显式调用召回与写入，不挂模型侧工具。
"""

from aitester.memory.paths import (
    MEM_DIRNAME,
    memory_data_dir,
    memory_db_paths,
    memory_root,
)

__all__ = [
    "MEM_DIRNAME",
    "memory_data_dir",
    "memory_db_paths",
    "memory_root",
]
