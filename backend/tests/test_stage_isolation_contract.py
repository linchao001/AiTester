from aitester.kernel import ContextPolicy, StageSpec


def test_crossing_keys_default_is_reply_only() -> None:
    assert StageSpec("x", lambda p, t: None).context.crossing_keys == ("reply",)


def test_custom_crossing_keys_are_declarable() -> None:
    spec = StageSpec("x", lambda p, t: None,
                     context=ContextPolicy(crossing_keys=("reply", "next_hint")))
    assert spec.context.crossing_keys == ("reply", "next_hint")


def test_host_crops_private_messages_without_subgraph_clearing_its_own() -> None:
    """边界裁剪由宿主声明，不再靠每个子图手写 RemoveMessage。

    子图这里故意不清空自己的流水：宿主必须替它挡住 ToolMessage 与中间话，
    下一个子图只能看到公共对话。这是本轮重构的核心验收。

    注意裁剪的边界：宿主无法「猜」哪条 assistant 正文是内部中间话、哪条是对外交回，
    所以契约是**子图只通过 `reply` 交回正文**，messages 里塞的 assistant 正文一律视为私有流水。
    本用例的 `_leaky` 子图正是违规写法，用来验证宿主能挡住它。
    """
    from functools import partial
    from typing import Annotated, Any, TypedDict

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langgraph.graph import END, START, StateGraph
    from langgraph.graph.message import add_messages

    from aitester.agents.case_design import react_orchestration
    from aitester.kernel import StageRegistry, build_stage_graph, build_react_graph
    from streaming_fakes import ScriptedProvider

    class _Private(TypedDict, total=False):
        messages: Annotated[list, add_messages]
        reply: str
        next_hint: str

    def _leaky(marker: str, next_hint: str = ""):
        def build(provider: Any, tools: list) -> Any:
            def node(state: _Private) -> dict[str, Any]:
                return {
                    "messages": [
                        AIMessage(content=f"{marker}:私有中间话"),
                        ToolMessage(content=f"{marker}:工具秘密",
                                    tool_call_id="c1", name="read"),
                    ],
                    "reply": f"{marker} 对外回复",
                    "next_hint": next_hint,
                }

            g = StateGraph(_Private)
            g.add_node(marker, node)
            g.add_edge(START, marker)
            g.add_edge(marker, END)
            return g.compile()

        return build

    registry = StageRegistry()
    registry.add(StageSpec("prepare", _leaky("A", next_hint="converse")))
    registry.add(StageSpec("converse", build_react_graph))
    orchestration = react_orchestration(
        partial(build_stage_graph, registry=registry), subgraphs=True)

    provider = ScriptedProvider([AIMessage(content="最终回复")])
    events = list(orchestration.stream(
        provider, [], [HumanMessage(content="开始")], thread_id="crop-1"))

    assert events[-1]["reply"] == "最终回复"
    seen = provider.calls[0]
    contents = [str(getattr(m, "content", "")) for m in seen]
    assert not any(isinstance(m, ToolMessage) for m in seen)     # 工具流水没泄漏
    assert not any("私有中间话" in c or "工具秘密" in c for c in contents)
    assert contents == ["开始", "A 对外回复"]                     # 只有公共对话
