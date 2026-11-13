"""用例设计智能体的编排层：子图登记、监督者分诊、事件折流与工具授权判据都归本包。

`CASE_DESIGN_ORCHESTRATION` 就是这个智能体的编排对象——编排不独立成层，
由服务层通过它执行；包外只认这个对象，不直接摸图。
"""

from aitester.agents.case_design.graph import (
    STAGES,
    build_agent_graph,
)
from aitester.agents.case_design.stream import react_orchestration
from aitester.agents.case_design.subgraphs.clarify import (
    CLARIFY,
    CLARIFY_SYSTEM,
    wants_clarification,
)
from aitester.agents.case_design.subgraphs.converse import CONVERSE
from aitester.agents.case_design.supervisor import make_supervisor

# 本智能体的编排层：拓扑构建器 + 事件折流，成对出现。
# subgraphs 跟着登记表规模走：只有一条子图时宿主不参与，事件形状与单图路径完全一致。
CASE_DESIGN_ORCHESTRATION = react_orchestration(build_agent_graph, subgraphs=len(STAGES) > 1)

__all__ = [
    "CASE_DESIGN_ORCHESTRATION",
    "CLARIFY",
    "CLARIFY_SYSTEM",
    "CONVERSE",
    "STAGES",
    "build_agent_graph",
    "make_supervisor",
    "react_orchestration",
    "wants_clarification",
]
