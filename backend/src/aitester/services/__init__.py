"""服务层：业务门面。

ChatService 延迟导出，避免 ``services.chat → session_store / pending`` 在包初始化期回指 services。
"""

from aitester.services.capability_config import CapabilityConfigService
from aitester.services.model_config import ModelConfigService

__all__ = ["CapabilityConfigService", "ChatService", "ModelConfigService"]


def __getattr__(name: str):
    if name == "ChatService":
        from aitester.services.chat import ChatService
        return ChatService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
