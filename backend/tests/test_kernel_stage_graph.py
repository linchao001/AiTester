"""内核多子图扩展位：子图数量与子图逻辑随时改，内核/编排层/服务层都不动。

case_design 现在已经登记两条子图（`converse` / `clarify`），宿主正式上岗；本文件用临时
登记表把「子图数量随便变」这条路径逐段跑一遍：登记 → 动态调度（next_hint 接力 / 监督式
裁剪）→ 子层 custom 透出 → 父层重复包裹被丢 → 未知 hint 响亮失败。
"""

from __future__ import annotations

from functools import partial
from typing import Annotated, Any, TypedDict

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from aitester.agents.case_design import (
    CASE_DESIGN_ORCHESTRATION,
    STAGES,
    react_orchestration,
)
from aitester.kernel import (
    FINISH_KEYS,
    PLAN_NODE,
    StageRegistry,
    StageSpec,
    StageState,
    build_react_graph,
    build_stage_graph,
    hosts_stages,
    new_thread_id,
)
from streaming_fakes import ScriptedProvider


def _stage(marker: str, *, next_hint: str = ""):
    """一条最小子图：按 react 的形状写 custom（delta → turn），并把下一跳写进 next_hint。"""

    def build(provider: Any, tools: list) -> Any:
        def node(state: StageState) -> dict[str, Any]:
            writer = get_stream_writer()
            writer({"type": "delta", "round": 1, "text": f"{marker}:逐字"})
            writer({
                "type": "turn", "round": 1, "text": "", "stopped": False,
                "tool_calls": [{"id": f"{marker}-c1", "name": "knowledge_search",
                                "args": {"query": marker}}],
            })
            writer({"type": "turn", "round": 2, "text": f"[{marker}] 收尾",
                    "stopped": False, "tool_calls": []})
            return {"next_hint": next_hint}

        graph = StateGraph(StageState)
        graph.add_node("converse", node)
        graph.add_edge(START, "converse")
        graph.add_edge("converse", END)
        # 子图故意不带 checkpointer：宿主的检查点由父图统一持有（LangGraph 的嵌套约定）
        return graph.compile()

    return build


def _run(orchestration, provider: Any = None, messages: list | None = None):
    provider = provider if provider is not None else ScriptedProvider([])
    messages = messages if messages is not None else [HumanMessage(content="开始")]
    # 检查点是进程单例：每条用例一个新线程，免得继承上一条的 stage_started / messages
    return list(orchestration.stream(provider, [], messages, thread_id=new_thread_id()))


def test_private_messages_do_not_leak_to_the_next_stage() -> None:
    """子图工作间隔离：上一条子图产生的工具流水，下一条子图看不到。"""

    class _PrivateState(TypedDict):
        messages: Annotated[list, add_messages]
        reply: str
        next_hint: str

    class _PrivateIn(TypedDict, total=False):
        pass

    class _PrivateOut(TypedDict, total=False):
        reply: str
        next_hint: str

    def build_private(provider: Any, tools: list) -> Any:
        def node(state: _PrivateState) -> dict[str, Any]:
            return {
                "messages": [
                    HumanMessage(content="私有起点"),
                    AIMessage(content="私有中间话"),
                    ToolMessage(content="工具秘密", tool_call_id="c1", name="read"),
                ],
                "reply": "A 的对外回复",
                "next_hint": "converse",
            }

        graph = StateGraph(_PrivateState, input_schema=_PrivateIn, output_schema=_PrivateOut)
        graph.add_node("work", node)
        graph.add_edge(START, "work")
        graph.add_edge("work", END)
        return graph.compile()

    registry = StageRegistry()
    registry.add(StageSpec("prepare", build_private))
    registry.add(StageSpec("converse", build_react_graph))
    orchestration = react_orchestration(
        partial(build_stage_graph, registry=registry), subgraphs=True,
    )
    provider = ScriptedProvider([AIMessage(content="B 的最终回复")])
    events = _run(orchestration, provider=provider)

    assert events[-1]["reply"] == "B 的最终回复"
    seen = provider.calls[0]                          # 第二条子图真正看到的上下文
    assert not any(isinstance(m, ToolMessage) for m in seen)
    assert [m.content for m in seen] == ["开始", "A 的对外回复"]   # 只有公共对话


def test_case_design_has_two_stages_and_a_supervisor() -> None:
    """双子图的契约：登记表两条、编排层开 subgraphs、宿主里真的有中枢节点。"""
    assert STAGES.names == ("converse", "clarify")
    assert CASE_DESIGN_ORCHESTRATION.subgraphs is True

    graph = CASE_DESIGN_ORCHESTRATION.build(ScriptedProvider([]), [])
    assert hosts_stages(graph) is True                 # 内核自己认得出宿主形状
    assert PLAN_NODE in graph.get_graph().nodes


def test_single_stage_degenerates_to_child_graph() -> None:
    """一条子图不引入宿主层：没有 plan 节点，跑出来就是那条子图本身的事件。"""
    registry = StageRegistry()
    registry.add(StageSpec("only", _stage("x")))

    graph = build_stage_graph(ScriptedProvider([]), [], registry)
    assert PLAN_NODE not in graph.get_graph().nodes
    assert hosts_stages(graph) is False                # 直连不是宿主，不开 subgraphs 流
    assert "converse" in graph.get_graph().nodes

    events = _run(react_orchestration(lambda provider, tools: graph))
    assert [e["type"] for e in events] == ["delta", "call", "finish"]
    assert events[-1]["reply"] == "[x] 收尾"


def test_empty_registry_refuses_to_build() -> None:
    with pytest.raises(ValueError, match="登记表为空"):
        build_stage_graph(ScriptedProvider([]), [], StageRegistry())


def test_duplicate_stage_name_is_rejected() -> None:
    registry = StageRegistry()
    registry.add(StageSpec("converse", _stage("a")))
    with pytest.raises(ValueError, match="子图名重复"):
        registry.add(StageSpec("converse", _stage("b")))


def test_two_stages_chain_by_next_hint_and_stream_child_custom() -> None:
    """子图按 next_hint 接力：子层 custom 透出、父层重复包裹被丢、终帧键集不变。"""
    registry = StageRegistry()
    registry.add(StageSpec("prepare", _stage("a", next_hint="converse"),
                           description="准备资料"))
    registry.add(StageSpec("converse", _stage("b"), description="与用户对话"))
    orchestration = react_orchestration(
        partial(build_stage_graph, registry=registry), subgraphs=True
    )

    events = _run(orchestration)

    # 两条子图各发 delta + 带 tool_calls 的 turn：父层那层包裹不能变成第二份
    assert [e["type"] for e in events] == ["delta", "call", "delta", "call", "finish"]
    assert [e["text"] for e in events if e["type"] == "delta"] == ["a:逐字", "b:逐字"]
    finish = events[-1]
    assert finish["reply"] == "[b] 收尾"            # 后写的非工具轮正文覆盖
    assert finish["tool_traces"] == []              # 只声明了调用、没有工具落地
    # 宿主路径多一个 stage 键（终帧归到最后干活的子图）；其余键集与单图逐字相同
    assert set(finish) == set(FINISH_KEYS) | {"type", "stage"}
    assert finish["stage"] == "converse"


def test_supervisor_planner_can_override_child_hint() -> None:
    """监督式调度：调度器只拿父状态子图名，子图给的 next_hint 可以被裁掉。"""
    registry = StageRegistry()
    registry.add(StageSpec("prepare", _stage("a", next_hint="explore")))
    registry.add(StageSpec("explore", _stage("e")))
    seen: list[dict] = []

    def plan(state: StageState) -> str | None:
        seen.append(dict(state))
        return "" if state.get("stage_started") else "prepare"

    orchestration = react_orchestration(
        partial(build_stage_graph, registry=registry, planner=plan), subgraphs=True
    )
    events = _run(orchestration)

    assert [e["text"] for e in events if e["type"] == "delta"] == ["a:逐字"]
    assert events[-1]["reply"] == "[a] 收尾"
    assert len(seen) == 2                            # 首次选路 + 跑完后的第二跳裁决


def test_unknown_hint_fails_loudly() -> None:
    """子图改名忘了同步 next_hint 必须响亮失败，不能静默少跑一步。"""
    registry = StageRegistry()
    registry.add(StageSpec("prepare", _stage("a", next_hint="ghost")))
    registry.add(StageSpec("converse", _stage("b")))
    orchestration = react_orchestration(
        partial(build_stage_graph, registry=registry), subgraphs=True
    )

    with pytest.raises(ValueError, match="ghost"):
        _run(orchestration)


def test_real_react_stage_nests_inside_host() -> None:
    """宿主里可以挂真实 react 子图：provider 与 messages 都原样传进去，事件照常透出。"""
    provider = ScriptedProvider([AIMessage(content="甲阶段回复")])
    registry = StageRegistry()
    registry.add(StageSpec("prepare", _stage("a", next_hint="converse")))
    registry.add(StageSpec("converse", build_react_graph))
    orchestration = react_orchestration(
        partial(build_stage_graph, registry=registry), subgraphs=True
    )

    events = _run(orchestration, provider=provider)

    finish = events[-1]
    assert finish["reply"] == "甲阶段回复"
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "a:逐字甲阶段回复"
    assert len(provider.calls) == 1                  # 真实子图只被喂了父图那一份 messages
