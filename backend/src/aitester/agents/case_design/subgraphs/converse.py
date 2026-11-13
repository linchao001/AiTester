"""通用对话子图：agent → gate → tools → agent 的 react 主路径。

这是干活的主路径：与用户对话、调用工具完成任务。授权闸门由 `plan_items` 注入，
与其他子图同档，不因「通用」而放松。

它没有额外规程——通用路径的规矩由智能体主提示词给出，本模块只负责装配拓扑。
本模块是通用子图的单一住处：子图名与构建函数都在这里；派不派它由监督者决定。
"""

from __future__ import annotations

from langgraph.graph.state import CompiledStateGraph

from aitester.adapters.llm import LlmProvider
from aitester.adapters.tools.base import AiTooler
from aitester.agents.case_design.gate import plan_items
from aitester.kernel import build_react_graph

# 子图名：登记表与监督者都按它指认本子图。
CONVERSE = "converse"


def build_converse_graph(
    provider: LlmProvider, tools: list[AiTooler]
) -> CompiledStateGraph:
    """通用子图 = 标准 react 循环 + 授权闸门（无额外规程）。"""
    return build_react_graph(provider, tools, gate_planner=plan_items)
