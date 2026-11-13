"""L2 react 拓扑的事件流：分片翻译、按拓扑跑一轮、一次性折返。

翻译器认识的是 `build_react_graph` 产出的拓扑形状（`custom` 事件 + `tools` 节点名），
与任何具体智能体无关，所以和拓扑本体同住内核；智能体侧只把它绑成 `Orchestration`。
"""

from __future__ import annotations

from typing import Any, Iterable, Iterator

from langchain_core.messages import BaseMessage, ToolMessage

from aitester.adapters.llm import LlmProvider
from aitester.adapters.tools.base import AiTooler
from aitester.kernel.orchestration import GraphBuilder, Signal, stream_events


class ReactTranslator:
    """react 图的分片翻译。

    - `custom`：图内 writer 直发的 delta/turn，轮次自带，原样透传；
    - `updates`：只有 `__interrupt__`（挂起）与 `tools`（工具已落地）两处有用。

    轮次不在这一层算：ToolMessage 的轮次由折流按「这条调用在第几轮被声明」回填，
    同一批里的多条 ToolMessage 才会共享同一轮。
    """

    def __init__(self) -> None:
        # 调用 id → 声明它的那条调用（折流要拿 args 做 detail 摘要）
        self._calls: dict[str, dict[str, Any]] = {}

    def open(self, messages: list[BaseMessage]) -> None:
        pass

    def close(self, stopped: bool) -> None:
        pass

    def __call__(self, mode: str, payload: Any) -> Iterable[Signal]:
        if mode == "custom":
            kind = payload.get("type")
            if kind == "delta":
                return [("delta", {"round": payload["round"], "text": payload["text"]})]
            if kind == "turn":
                calls = payload.get("tool_calls") or []
                for call in calls:
                    self._calls[str(call.get("id"))] = call
                return [("turn", {
                    "round": payload["round"],
                    "text": payload.get("text") or "",
                    "stopped": bool(payload["stopped"]),
                    "tool_calls": calls,
                })]
            return []

        if not isinstance(payload, dict):
            return []
        # P1：挂起以 updates 分片多一个 __interrupt__ 键出现，流干净结束、不抛异常。
        # 载荷由 gate 备齐，翻译层不校验：缺字段要到折流取键时才响亮失败。
        hits = payload.get("__interrupt__")
        if hits:
            return [("interrupts", {"hits": hits})]

        produced = payload.get("tools") or {}
        out: list[Signal] = []
        for msg in produced.get("messages") or []:
            if not isinstance(msg, ToolMessage):
                continue
            call_id = str(msg.tool_call_id)
            out.append(("tool", {
                "tool_call_id": call_id,
                "tool": msg.name or "",
                "result": str(msg.content),
                "ok": str(getattr(msg, "status", "success")) != "error",
                "call": self._calls.get(call_id, {}),
                # 草案走 artifact 通道（模型不可见），只发给 UI 确认；判别由折流按 kind 做
                "artifact": getattr(msg, "artifact", None),
            }))
        return out


def stream_graph(
    build: GraphBuilder,
    provider: LlmProvider,
    tools: list[AiTooler],
    messages: list[BaseMessage],
    control: Any = None,
    thread_id: str = "",
    resume: Any = None,
    gate: Any = None,
    *,
    subgraphs: bool = False,
) -> Iterator[dict[str, Any]]:
    """按 react 拓扑执行一轮，把执行过程实时折成事件流。

    带 checkpointer 后 stream() 必须给 thread_id（缺键直接 ValueError，实测），所以这里一律
    给值：SSE 路由给 run_id（P4：pending→resume 复用同一个），折返壳给空串自造。
    resume 非 None 表示「从 gate 的中断处续跑」，此时不再投新输入——投了就变成新回合语义。
    挂起时 finish.pending=True，且它前面一定有至少一条 wait 事件。
    `subgraphs=True` 只在装配多子图宿主时需要：否则拿到的是父层包裹，事件会重复一份。
    """
    return stream_events(
        build, provider, tools, messages,
        stream_mode=["custom", "updates"],
        translator=ReactTranslator(),
        control=control, thread_id=thread_id, gate=gate, resume=resume,
        subgraphs=subgraphs,
    )


def run_graph(
    build: GraphBuilder,
    provider: LlmProvider,
    tools: list[AiTooler],
    messages: list[BaseMessage],
) -> dict[str, Any]:
    """一次性折返壳：把事件流折回 {reply, tool_traces, drafts}。

    `tool_traces` 每项 {tool, result, ok, round, detail}，消费方按严格取键使用，
    缺字段即 KeyError，不兜默认防假绿——一份实现，两种消费（流式与折返）。
    """
    out: dict[str, Any] = {"reply": "", "tool_traces": [], "drafts": []}
    for event in stream_graph(build, provider, tools, messages):
        if event["type"] == "finish":
            out = {
                "reply": event["reply"],
                "tool_traces": event["tool_traces"],
                "drafts": event["drafts"],
            }
    return out
