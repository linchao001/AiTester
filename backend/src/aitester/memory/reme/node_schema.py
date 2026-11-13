"""三层业务节点（链路 / 故事 / 测试点）在 KB 里的桶名、类型前缀与 id 形状。

这是**存储形态**的单点定义，不属于任何编排逻辑：`config.py` 按它登记 watch 目录、
`manager.py` 按它建桶、`steps.py` 按它校验节点 id 与类型。写在 memory/reme 包内是因为
唯一消费者都在这里，且 storage 形状必须与磁盘上存量文件逐字一致。
"""

from __future__ import annotations

import re

CHAIN, STORY, POINT = "chain", "story", "point"
LAYERS: tuple[str, ...] = (CHAIN, STORY, POINT)
TYPE_PREFIX: dict[str, str] = {CHAIN: "ch", STORY: "st", POINT: "pt"}

# 三层节点桶：KV 的桶名与类型标记一一对应，不散写进各处
LAYER_BUCKET: dict[str, str] = {
    CHAIN: "business/chains",
    STORY: "business/stories",
    POINT: "business/test_points",
}
NODE_BUCKETS: tuple[str, ...] = tuple(LAYER_BUCKET.values())
LAYER_OF_BUCKET: dict[str, str] = {v: k for k, v in LAYER_BUCKET.items()}

ID_RE = re.compile(r"^(ch|st|pt)-\d{4}$")
