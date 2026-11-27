"""KB 工具集：让智能体用 API Key 直接访问 WeKnora 知识库。

四个工具：kb_search / kb_list_kbs / kb_list_documents / kb_download。
"""

from aitester.adapters.tools.kb_tools.base import KbTool
from aitester.adapters.tools.kb_tools.tools import (
    KbDownloadTool,
    KbListDocumentsTool,
    KbListKbsTool,
    KbSearchTool,
)

KB_TOOLS = (KbSearchTool, KbListKbsTool, KbListDocumentsTool, KbDownloadTool)

__all__ = [
    "KB_TOOLS",
    "KbTool",
    "KbSearchTool",
    "KbListKbsTool",
    "KbListDocumentsTool",
    "KbDownloadTool",
]
