"""KB 工具基类：把 WeKnoraClient 注入 LangChain 工具，并统一 sync/async 调度。

WeKnoraClient 的方法是 async，而 LangChain ``BaseTool._run`` 是 sync。本基类把
真正的实现放在 ``_arun``，``_run`` 用 ``asyncio.run`` 兜底，覆盖两种调用路径：
生产（LangGraph ToolNode 走 ainvoke）→ ``_arun``；测试直接 invoke → ``_run``。
"""

from __future__ import annotations

import asyncio
from typing import Any

from aitester.adapters.tools.base import AiTooler
from aitester.knowledge.client import KnowledgeError, WeKnoraClient

from .errors import raise_kb_failed


class KbTool(AiTooler):
    """KB 工具公共基类：子类只需实现 ``_arun``。"""

    client: WeKnoraClient

    def _run(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return asyncio.run(self._arun(*args, **kwargs))
        except KnowledgeError as exc:
            raise_kb_failed(exc)

    async def _arun(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError
