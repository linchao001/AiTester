"""KB 工具集的错误抛出：复用 knowledge.client 的异常家族，转面向模型的可读文案。"""

from __future__ import annotations

from aitester.knowledge.client import (
    KnowledgeError,
    KnowledgeNotConfigured,
    KnowledgeRateLimited,
    KnowledgeRejected,
    KnowledgeTimeout,
    KnowledgeUnavailable,
)


def raise_kb_failed(exc: KnowledgeError) -> None:
    """把 knowledge.client 的异常映射成模型能看懂的 ToolError。"""
    from langchain_core.tools import ToolException

    if isinstance(exc, KnowledgeNotConfigured):
        message = (
            "Knowledge base is not configured: set the service URL and a scoped API key "
            "in Settings → Knowledge before calling kb_* tools."
        )
    elif isinstance(exc, KnowledgeTimeout):
        message = "Knowledge base request timed out. Retry later or narrow the query."
    elif isinstance(exc, KnowledgeUnavailable):
        message = (
            "Cannot reach the knowledge base service. Check that WeKnora is running and "
            "the configured base URL is reachable from this host."
        )
    elif isinstance(exc, KnowledgeRateLimited):
        message = "Knowledge base rate limited the request. Slow down before retrying."
    elif isinstance(exc, KnowledgeRejected):
        message = (
            "Knowledge base rejected the request or returned an unexpected payload. "
            "Check kb_id / file_id and API key permissions."
        )
    else:
        message = f"Knowledge base call failed: {exc!r}"
    raise ToolException(message) from exc
