"""L2 react 拓扑内核：agent → gate → tools → agent → … → END 的标准循环。

拓扑只有一份，「要不要过闸门、过闸门时挂什么卡片」由调用方注入（`gate_planner`）；
不注入 planner 就是一条校验位也没有的裸循环。本文件不认识任何具体工具或权限档位。
"""

from __future__ import annotations

from typing import Any, Callable

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    SystemMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode

from aitester.adapters.llm import LlmProvider
from aitester.adapters.tools.base import AiTooler
from aitester.kernel.gate import GateItem, gate_of, make_gate_node
from aitester.kernel.runtime import RunControl, control_of, get_checkpointer
from aitester.kernel.state import (
    AgentState,
    ReactInput,
    ReactOutput,
    round_no,
    unanswered,
)

GatePlanner = Callable[[list[dict[str, Any]], Any], list[GateItem]]


def route_after_gate(state: AgentState) -> str:
    """gate 之后：还有批准的就执行，一条不剩的就回模型。

    显式边走全拒（P6 场景 3 实测 ToolNode 空跑不抛，但那是未承诺行为，不能当语义用）。
    """
    return "tools" if unanswered(state["messages"])[1] else "agent"


def stream_round(
    provider: Any, messages: list[BaseMessage], round_index: int, control: RunControl | None
) -> AIMessage:
    """逐 chunk 累加并实时下发 delta；取消即在下一个检查点停笔。

    公开给自定义子图复用：只要一轮模型调用的流式语义不变，就不该在子图里重写一份。
    注意它**总是发 turn**（正文全量），所以「只想补一句尾注」的节点不能借它发文。

    停笔时丢弃待派发的 tool_calls——否则「用户已经按了停止」的一轮还会继续开工具、写文件。
    返回普通 AIMessage（P8：本版本 AIMessageChunk 没有 .message，必须显式重建），
    这样折流端既有的 isinstance(msg, AIMessage) 判据不受子类型干扰。
    """
    writer = get_stream_writer()
    merged = AIMessageChunk(content="")
    text = ""
    stopped = False
    for chunk in provider.stream_messages(messages):
        if control is not None and control.cancelled:
            stopped = True
            break
        piece = str(chunk.content or "")
        if piece:
            text += piece
            writer({"type": "delta", "round": round_index, "text": piece})
        merged = merged + chunk
    calls = [] if stopped else list(merged.tool_calls)
    content = text if stopped else str(merged.content)
    writer({
        "type": "turn",
        "round": round_index,
        "text": content,
        "stopped": stopped,
        "tool_calls": [
            {"id": c.get("id"), "name": c["name"], "args": c["args"]} for c in calls
        ],
    })
    return AIMessage(
        content=content,
        tool_calls=calls,
        additional_kwargs=dict(merged.additional_kwargs),
    )


def tool_error_message(error: Exception) -> str:
    """把工具异常转为模型可见的错误结果文本。

    ToolNode 默认只捕获 ToolInvocationError，其余异常会中断整个 agent loop；
    这里统一接住，让校验失败/守卫拒绝以错误结果返回给模型自纠。
    """
    return str(error)


def build_react_graph(
    provider: LlmProvider,
    tools: list[AiTooler],
    *,
    gate_planner: GatePlanner | None = None,
    system_prompt: str = "",
) -> CompiledStateGraph:
    """构建 Agent 状态图：有工具走 agent↔tools 循环，无工具退化为单节点直答。

    `system_prompt` 是本子图的运行规程（例如「这一轮只做需求澄清」）：只拼进每次模型调用的
    入参，不落图状态——规程随子图走，不需要父图或内核知道它存在。
    """

    def view(messages: list[BaseMessage]) -> list[BaseMessage]:
        """模型视野 = 规程 + 图状态里的消息（每次调用现拼，落状态的只有业务对话）。"""
        if not system_prompt:
            return messages
        return [SystemMessage(content=system_prompt), *messages]

    def exit_node(state: AgentState) -> dict[str, list]:
        """退出前的收尾位。

        私有流水的清理由宿主在边界统一做（`build_stage_graph` 的 `_crop_removals`），
        子图不再各自 `RemoveMessage`——那样每加一条子图都要记得写一遍，漏写就泄漏。
        单图路径没有宿主，此时私有消息本来就只活在这一次执行里，留空即可。
        """
        return {"messages": []}

    if not tools:
        def answer_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
            message = stream_round(
                provider, view(state["messages"]), round_no(state["messages"]), control_of(config)
            )
            return {"messages": [message], "reply": str(message.content or "")}

        plain = StateGraph(AgentState, input_schema=ReactInput, output_schema=ReactOutput)
        plain.add_node("agent", answer_node)
        plain.add_node("exit", exit_node)
        plain.add_edge(START, "agent")
        plain.add_edge("agent", "exit")
        plain.add_edge("exit", END)
        return plain.compile(checkpointer=get_checkpointer())

    tool_node = ToolNode(tools, handle_tool_errors=tool_error_message)
    bound = provider.bind_tools(tools)

    def agent_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        message = stream_round(
            bound, view(state["messages"]), round_no(state["messages"]), control_of(config)
        )
        out: dict[str, Any] = {"messages": [message]}
        if not message.tool_calls:
            # 只有「无工具轮」才是对外正文：工具轮的中间话不进 reply（与折流同口径）。
            out["reply"] = str(message.content or "")
        return out

    def should_continue(state: AgentState) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            return "gate"
        return "exit"

    def tools_node(state: AgentState, config: RunnableConfig) -> Any:
        """只把没答过的调用交给 ToolNode——它自己会跑清单里的每一条（实测不过滤）。

        清单完整（被拒的也留在里面）是给 provider 看的形状，执行则必须逐条排除已有结果，
        否则一条「已拒绝」的写文件会在下一轮真的落盘。
        """
        messages = state["messages"]
        idx, calls = unanswered(messages)
        if not calls:
            return {"messages": []}
        trimmed = messages[idx].model_copy(update={"tool_calls": calls})
        return tool_node.invoke(
            {"messages": [*messages[:idx], trimmed, *messages[idx + 1:]]}, config)

    graph = StateGraph(AgentState, input_schema=ReactInput, output_schema=ReactOutput)
    graph.add_node("agent", agent_node)
    gate_node = make_gate_node(gate_of, gate_planner) if gate_planner else _passthrough_gate
    graph.add_node("gate", gate_node)
    graph.add_node("tools", tools_node)
    graph.add_node("exit", exit_node)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", should_continue, {"gate": "gate", "exit": "exit"})
    graph.add_edge("exit", END)
    graph.add_conditional_edges("gate", route_after_gate, {"tools": "tools", "agent": "agent"})
    graph.add_edge("tools", "agent")
    return graph.compile(checkpointer=get_checkpointer())


def _passthrough_gate(state: AgentState, config: RunnableConfig) -> dict[str, list]:
    """没注入 planner 的裸循环：不挂起，全部放行。"""
    return {"messages": []}
