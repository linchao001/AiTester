"""L2 多子图宿主：把「若干条能力」拼成一张可被动态调度的父图。

这里只提供**扩展位**，不预设任何具体子图：
- 子图登记表 `StageRegistry`（增删子图只改登记，不动内核）；
- 调度器 `planner`（父状态 → 下一个子图名，空表示收尾），默认实现读 `next_hint`；
- 父状态 `StageState` 留两个协商位：`next_hint`（调度器写、子图读）与
  `reply`（子图交回的正文出口）。

**一条子图时退化成直连**：父图不参与、namespace 为空、事件形状与单图路径逐字相同——
所以「今天只有一个子图」不会被宿主这层结构污染，「明天多出第三个」也不需要改调用方。

调度器可以随时换成基于模型的选择（监督式）：它只拿父状态、只返回子图名，
子图数量与内部逻辑怎么改都与它无关，改的只是登记表和一个函数。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from aitester.adapters.llm import LlmProvider
from aitester.adapters.tools.base import AiTooler
from aitester.kernel.orchestration import PLAN_NODE, GraphBuilder
from aitester.kernel.runtime import get_checkpointer
from aitester.kernel.state import StageState

# 调度器：父状态 → 下一个子图名；空串/None = 本轮结束。
StagePlanner = Callable[[StageState], str | None]
# 中枢节点名（识别宿主形状用）住在编排层：那边要先认出形状才能开 subgraphs 流。


@dataclass(frozen=True)
class ContextPolicy:
    """一条子图声明的上下文装配策略。

    目前只表达「本子图自己的规程」：react 子图用它生成每次模型调用的 system 视图，
    自定义工作流子图（如 clarify）把它交给自己的模型调用。历史裁剪这类策略要加时
    也加在这里，不要另起一层平行结构。
    """

    system: str = ""


@dataclass(frozen=True)
class StageSpec:
    """一条子图的登记项。

    `description` 不参与拓扑，也不参与默认调度——它是留给「模型选下一步」那类调度器的
    可见信息，让换成监督式时不必再回来改登记表。
    `context` 是这条子图的上下文契约：谁想知道「这条子图的提示词是什么」只读这里，
    不必去翻它的 build 实现。
    """

    name: str
    build: GraphBuilder
    description: str = ""
    context: ContextPolicy = field(default_factory=ContextPolicy)


class StageRegistry:
    """子图登记表：名字唯一，顺序即默认优先级。"""

    def __init__(self) -> None:
        self._stages: dict[str, StageSpec] = {}

    def add(self, spec: StageSpec) -> StageSpec:
        if spec.name in self._stages:
            raise ValueError(f"子图名重复：「{spec.name}」")
        self._stages[spec.name] = spec
        return spec

    def get(self, name: str) -> StageSpec | None:
        return self._stages.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._stages)

    @property
    def first(self) -> StageSpec:
        return next(iter(self._stages.values()))

    def __len__(self) -> int:
        return len(self._stages)

    def __iter__(self):
        return iter(self._stages.values())


def hint_planner(registry: StageRegistry) -> StagePlanner:
    """默认调度：首次跑登记表第一条，之后完全听子图在 `next_hint` 里给的指示。

    这样「子图数量和子图逻辑随时会改」落在两条子图的对话上，内核只做转发：
    新增一条子图 = 登记 + 让某条子图把 `next_hint` 写成它。
    """

    def plan(state: StageState) -> str | None:
        hint = str(state.get("next_hint") or "").strip()
        if not state.get("stage_started"):
            return hint or registry.first.name
        return hint                                   # 空 = 结束

    return plan


def build_stage_graph(
    provider: LlmProvider,
    tools: list[AiTooler],
    registry: StageRegistry,
    *,
    planner: StagePlanner | None = None,
) -> CompiledStateGraph:
    """把登记表拼成父图：START → plan →（子图 → plan）* → END。"""
    if not len(registry):
        raise ValueError("子图登记表为空，无法构建父图")
    if len(registry) == 1:
        # 单子图直连：不引入宿主层，事件形状与 namespace 都跟单图路径完全一致。
        return registry.first.build(provider, tools)

    plan = planner or hint_planner(registry)

    def plan_node(state: StageState) -> dict[str, Any]:
        messages = list(state.get("messages") or [])
        updates: dict[str, Any] = {"next_hint": "", "stage_started": True}
        # 刚跑完一条子图：它交回的正文转成公共区的一条 assistant 消息。
        # 即使为空也要转——尾条类型是监督者判断「新回合还是接力」的依据。
        if state.get("stage_target"):
            messages = [*messages, AIMessage(content=str(state.get("reply") or ""))]
            updates["messages"] = [messages[-1]]
            updates["reply"] = ""
        if messages and isinstance(messages[-1], HumanMessage):
            # 新回合入口：把用户这句话投给需要纯文本输入的子图。
            updates["request"] = str(messages[-1].content or "")
        # 传给调度器的是「处理后的消息视图」，但不能提前清掉 next_hint / stage_target：
        # 它们是子图刚写下的接力信息，清早了就会被误判成「没给下一跳」。
        view = {**state, "messages": messages}
        if "request" in updates:
            view["request"] = updates["request"]
        target = plan(view) or ""
        if target and registry.get(target) is None:
            # 静默回退会让「子图改名忘了同步 next_hint」变成默默少跑一步，这里必须响亮。
            raise ValueError(f"未知子图「{target}」，可选：{'/'.join(registry.names)}")
        updates["stage_target"] = target
        return updates

    def route(state: StageState) -> str:
        return str(state.get("stage_target") or END)

    graph = StateGraph(StageState)
    graph.add_node(PLAN_NODE, plan_node)
    # 真子图节点（而不是把子图包进一个自写 wrapper 里 invoke）：只有真子图，
    # 子图内部的 custom 事件才会在 subgraphs=True 时透出来。
    for name in registry.names:
        graph.add_node(name, registry.get(name).build(provider, tools))
        graph.add_edge(name, PLAN_NODE)
    graph.add_edge(START, PLAN_NODE)
    graph.add_conditional_edges(
        PLAN_NODE, route, {**{n: n for n in registry.names}, END: END}
    )
    return graph.compile(checkpointer=get_checkpointer())
