"""知识库助手的 LangGraph 拓扑：langchain create_agent 图（model / tools 两节点）。"""

from __future__ import annotations

from langgraph.graph.state import CompiledStateGraph

from aitester.adapters.llm import LlmProvider
from aitester.adapters.tools.base import AiTooler
from aitester.kernel import GraphBuilder, get_checkpointer


def make_create_agent_builder() -> GraphBuilder:
    """langchain create_agent 图工厂：返回 (provider, tools) → CompiledStateGraph 的闭包。

    system_prompt 不在此烤入——会话原料已在 ChatService.prepare 里拼成含 SystemMessage
    的 messages 并整体喂给图，create_agent 不再自加 system，避免双 system。
    模型取 provider.base_chat_model（真 BaseChatModel）；工具由 create_agent 自己 bind。
    """
    def build(provider: LlmProvider, tools: list[AiTooler]) -> CompiledStateGraph:
        from langchain.agents import create_agent

        model = getattr(provider, "base_chat_model", None)
        if model is None:
            raise ValueError("provider 未暴露 base_chat_model，无法用 create_agent 装配")
        return create_agent(model=model, tools=list(tools), checkpointer=get_checkpointer())

    return build
