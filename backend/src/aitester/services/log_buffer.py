"""流式日志缓冲：追加摊还 O(1)，按字符偏移只取增量。

为什么不是 ``text += line``：大输出下每追加一行都要复制已有内容（O(n²)），pytest 全量
输出几分钟就能把这个复制开销堆到秒级——它发生在持有服务锁的线程里，页面随之卡死。
分块存储把追加降到 O(1)；块数超过阈值时把前半合并成一块，既摊还掉合并成本，也不让
几十万个小字符串把内存撑起来。

``log_from`` 从尾部倒序取：轮询读的都是「末尾之后的新内容」，命中几个块就能返回，
与日志总量无关。
"""

from __future__ import annotations

# 块数上限：超过就把前半合并。稳态块数 ≤ 1.5 倍阈值，合并复制量恰好等于新增量，
# 摊还后每次追加仍是 O(1)。
COMPACT_THRESHOLD = 4096


class LogBuffer:
    def __init__(self) -> None:
        self._parts: list[str] = []
        self._len = 0

    def __len__(self) -> int:
        return self._len

    @property
    def text(self) -> str:
        """全文。仅供落盘/一次性导出用，不要在轮询路径上调用。"""
        return "".join(self._parts)

    def append(self, text: str) -> None:
        if not text:
            return
        self._parts.append(text)
        self._len += len(text)
        if len(self._parts) > COMPACT_THRESHOLD:
            half = len(self._parts) // 2
            self._parts = ["".join(self._parts[:half]), *self._parts[half:]]

    def from_offset(self, offset: int) -> str:
        """返回 ``offset`` 之后的增量；偏移越界收敛为空串。"""
        start = max(0, offset)
        if start <= 0:
            return "".join(self._parts)
        if start >= self._len:
            return ""
        chunks: list[str] = []
        pos = self._len
        for part in reversed(self._parts):
            if pos <= start:
                break
            begin = pos - len(part)
            chunks.append(part if begin >= start else part[start - begin:])
            pos = begin
        chunks.reverse()
        return "".join(chunks)
