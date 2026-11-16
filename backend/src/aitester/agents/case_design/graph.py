"""用例设计智能体的拓扑：由内核的多子图宿主装配，本包只登记子图并派一个监督者。

两条子图：
- `converse`：通用 react 子图（agent → gate → tools → agent），干活的主路径；
- `clarify`：需求澄清子图，自定义工作流：读需求原文 → 召回业务知识 → 拆需求要素
  （结构化需求清单）→ 按维度全域扫模糊点并分级 → 知识库裁决不了的报给用户裁决 →
  落一份 `澄清后需求prd.md`（产物目录跟着需求文档名走）。

派哪一条由 `make_supervisor()` 按用户这一句话分诊：没提澄清诉求就走 `converse`，
明确要「先把需求问清楚」才进 `clarify`。两条子图的实现分别在 `subgraphs/converse.py`
与 `subgraphs/clarify.py`。宿主是内核装配的，本文件不写拓扑细节；
新子图 = 多登记一条 + 让监督者认识它，内核与编排层都不用改。
"""

from __future__ import annotations

from langgraph.graph.state import CompiledStateGraph

from aitester.adapters.llm import LlmProvider
from aitester.adapters.tools.base import AiTooler
from aitester.agents.case_design.subgraphs.clarify import (
    CLARIFY,
    CLARIFY_SYSTEM,
    build_clarify_graph,
)
from aitester.agents.case_design.subgraphs.converse import (
    CONVERSE,
    build_converse_graph,
)
from aitester.agents.case_design.supervisor import make_supervisor
from aitester.kernel import ContextPolicy, StageRegistry, StageSpec, build_stage_graph

__all__ = ["STAGES", "build_agent_graph"]

# 子图登记表：增删子图只改这里。内核不认识任何具体子图，也不预设子图数量。
# 上下文规程随子图声明：通用子图没有额外规程（规矩在智能体主提示词里），
# 澄清子图自带一份「本轮职责」。
_CONVERSE_CONTEXT = ContextPolicy()
_CLARIFY_CONTEXT = ContextPolicy(system=CLARIFY_SYSTEM)

STAGES = StageRegistry()
STAGES.add(StageSpec(
    name=CONVERSE,
    build=build_converse_graph,
    description="与用户对话、调用工具完成任务（含授权闸门）",
    context=_CONVERSE_CONTEXT,
))
STAGES.add(StageSpec(
    name=CLARIFY,
    # 拓扑只认 (provider, tools)；规程在这里从一个声明源注入，不另留第二份常量。
    build=lambda provider, tools: build_clarify_graph(
        provider, tools, system=_CLARIFY_CONTEXT.system,
    ),
    description=(
        "需求澄清：读需求原文与知识库，拆成结构化需求清单并全域扫出分级模糊点，"
        "查不实的报给用户裁决，最终落一份澄清后的需求文档"
    ),
    context=_CLARIFY_CONTEXT,
))


def build_agent_graph(provider: LlmProvider, tools: list[AiTooler]) -> CompiledStateGraph:
    """构建用例设计智能体的图：两条子图由监督者按用户这一句话动态调度。"""
    return build_stage_graph(provider, tools, STAGES, planner=make_supervisor())
