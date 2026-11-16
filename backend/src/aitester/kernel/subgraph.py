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

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from aitester.adapters.llm import LlmProvider
from aitester.adapters.tools.base import AiTooler
from aitester.kernel.orchestration import PLAN_NODE, GraphBuilder
from aitester.kernel.runtime import get_checkpointer
from aitester.kernel.state import StageState

# 调度器：父状态 → 下一个子图名；空串/None = 本轮结束。
StagePlanner = Callable[[StageState], str | None]
# 宿主转交子图正文时打的标记：只有带这个标记的 assistant 消息才算公共区内容。
# 子图内部塞进 messages 的 assistant 正文一律视为私有流水——宿主无法「猜」它是不是
# 内部中间话，所以判据必须是「谁放的」而不是「长什么样」。
HANDOFF_KEY = "aitester_stage_handoff"


def _is_handoff(message: Any) -> bool:
    return bool((getattr(message, "additional_kwargs", None) or {}).get(HANDOFF_KEY))


@dataclass(frozen=True)
class ContextPolicy:
    """一条子图声明的上下文装配策略。

    `system` 表达「本子图自己的规程」：react 子图用它生成每次模型调用的 system 视图，
    自定义工作流子图（如 clarify）把它交给自己的模型调用。

    `crossing_keys` 是本子图**允许跨边界进父状态**的键，默认只放 `reply`。
    子图内部的消息流水（含 ToolMessage 与中间话）一律由宿主在边界裁掉——
    隔离因此是声明出来的契约，而不是每个新子图都要记得手写 `RemoveMessage`。
    """

    system: str = ""
    crossing_keys: tuple[str, ...] = ("reply",)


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

    def _crop_removals(messages: list[Any], stage_name: str) -> list[Any]:
        """算出该子图带进来的「必须删掉」的消息，返回 RemoveMessage 列表。

        子图内部的消息流水（ToolMessage、中间话、空占位）一律不进公共区——这是隔离的
        **唯一**落点。放在宿主而不是各子图里，是因为「每个新子图都记得清空」是不可靠的
        约定：漏写一次就把内部流水泄漏给下一个子图，而这种 bug 不报错，只悄悄污染上下文。

        保留口径（判据是「谁放的」，不是「长什么样」）：
        - 用户消息（HumanMessage）永远保留——它是公共区的输入；
        - assistant 消息只保留宿主自己转交过的那条（带 `HANDOFF_KEY` 标记）。
          子图往 messages 里塞的正文一律算私有流水，哪怕它看起来像正文。
        """
        removals: list[Any] = []
        for message in messages:
            if isinstance(message, HumanMessage) or _is_handoff(message):
                continue
            if getattr(message, "id", None):
                removals.append(RemoveMessage(id=message.id))
        return removals

    def plan_node(state: StageState) -> dict[str, Any]:
        messages = list(state.get("messages") or [])
        updates: dict[str, Any] = {"next_hint": "", "stage_started": True}
        # 刚跑完一条子图：先按契约裁掉它的私有流水，再把交回的正文转成公共区的一条消息。
        # 即使正文为空也要转——尾条类型是监督者判断「新回合还是接力」的依据。
        if state.get("stage_target"):
            removals = _crop_removals(messages, str(state.get("stage_target") or ""))
            handed_back = AIMessage(
                content=str(state.get("reply") or ""),
                additional_kwargs={HANDOFF_KEY: True},
            )
            updates["messages"] = [*removals, handed_back]
            messages = [m for m in messages
                        if not any(getattr(r, "id", None) == getattr(m, "id", None)
                                   for r in removals)]
            messages = [*messages, handed_back]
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
