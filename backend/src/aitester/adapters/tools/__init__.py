"""接入层-外部工具适配：工具抽象、注册表与内置工具实现。"""

from aitester.adapters.tools.base import AiTooler
from aitester.adapters.tools.command_tools import COMMAND_TOOLS, BashTool, PwshTool
from aitester.adapters.tools.file_tools import (
    SEARCH_TOOLS,
    EditTool,
    FileObservationStore,
    ReadTool,
    WriteTool,
)
from aitester.adapters.tools.html_tools import HTML_TOOLS, ReadHtmlTool
from aitester.adapters.tools.kb_tools import (
    KB_TOOLS,
    KbDownloadTool,
    KbListDocumentsTool,
    KbListKbsTool,
    KbSearchTool,
)
from aitester.adapters.tools.ocr_tools import OCR_TOOLS, OcrTool
from aitester.adapters.tools.registry import ToolRegistry
from aitester.adapters.tools.web_tools import WebSearchTool
from aitester.knowledge.client import WeKnoraClient


def build_default_registry(
    cwd: str = ".",
    session_id: str = "default",
    observed: FileObservationStore | None = None,
    kb_client: WeKnoraClient | None = None,
) -> ToolRegistry:
    """构建预装全部内置工具的注册表。

    `observed` 为跨请求共享的会话级观察记录，用于「改前必读」守卫；
    不传则新建一个仅在本注册表生命周期内有效的记录。

    `kb_client` 由组合根（main.create_app）装配时注入；缺省时 KB 工具不注册，
    智能体配置里即便勾选也会被 ToolRegistry.get_many 静默跳过。
    """
    store = observed if observed is not None else FileObservationStore()
    registry = ToolRegistry()
    for cls in (ReadTool, WriteTool, EditTool):
        registry.register(cls(cwd=cwd, session_id=session_id, observed=store))
    for cls in SEARCH_TOOLS:
        registry.register(cls(cwd=cwd))
    for cls in COMMAND_TOOLS:
        registry.register(cls(cwd=cwd))
    for cls in OCR_TOOLS:
        registry.register(cls(cwd=cwd))
    for cls in HTML_TOOLS:
        registry.register(cls(cwd=cwd, session_id=session_id, observed=store))
    registry.register(WebSearchTool())
    if kb_client is not None:
        for cls in KB_TOOLS:
            # KbDownloadTool 需要 cwd 才能落盘；其他 KB 工具cwd 字段保持默认。
            if cls is KbDownloadTool:
                registry.register(cls(client=kb_client, cwd=cwd))
            else:
                registry.register(cls(client=kb_client))
    return registry


__all__ = [
    "COMMAND_TOOLS",
    "HTML_TOOLS",
    "KB_TOOLS",
    "OCR_TOOLS",
    "AiTooler",
    "BashTool",
    "EditTool",
    "FileObservationStore",
    "GlobSearchTool",
    "GrepSearchTool",
    "KbDownloadTool",
    "KbListDocumentsTool",
    "KbListKbsTool",
    "KbSearchTool",
    "OcrTool",
    "PwshTool",
    "ReadTool",
    "ReadHtmlTool",
    "ToolRegistry",
    "WebSearchTool",
    "WriteTool",
    "build_default_registry",
]
