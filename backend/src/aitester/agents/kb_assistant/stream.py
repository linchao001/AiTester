"""知识库助手的事件折流：把 create_agent 图的分片翻译成信号，由内核折成同一套事件词表。

create_agent 不吃自定义 stream_writer，所以正文只能从 `messages` 模式的 chunk 里取，
节点名（model / tools）也是这张图的框架事实——这些差异全部止步于本文件的翻译器，
折流骨架与 react 那条流共用内核的同一个 `stream_events`。

`create_agent_orchestration` 把「拓扑构建器 + 折流」绑成一个 `Orchestration`——
这就是本智能体的编排层。
"""

from __future__ import annotations

from typing import Any, Iterable, Iterator

from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, ToolMessage

from aitester.adapters.llm import LlmProvider
from aitester.adapters.tools.base import AiTooler
from aitester.agents.kb_assistant.graph import make_create_agent_builder
from aitester.context import meter
from aitester.context.usage import ContextUsage
from aitester.kernel import (
    GraphBuilder,
    Orchestration,
    RunControl,
    Signal,
    bind,
    stream_events,
)


class _KbTranslator:
    """create_agent 图的分片翻译，兼本流的用量记账与取消判定。

    - `messages`：node=model 的 AIMessageChunk → delta，顺带抓 usage_metadata；
      工具轮 ToolMessage 也在这一层但不用它（updates 里的那条才带 status/artifact）；
    - `updates`：model 节点的 AIMessage（含已解析 tool_calls）→ call/turn；
      tools 节点的 ToolMessage → step/draft。

    取消只在这里判定：返回 `stopped` 信号即整条流停下。放在折流骨架里做检查会丢掉
    「已生成正文但尚未下发 turn」的那一段，把带部分正文的正常收尾打成空回复。
    """

    def __init__(self, usage: ContextUsage | None = None,
                 control: RunControl | None = None) -> None:
        self._usage = usage
        self._control = control
        # 调用 id → 声明它的那条调用（折流要拿 args 做 detail 摘要）
        self._calls: dict[str, dict[str, Any]] = {}
        self._in: int | None = None
        self._out: int | None = None

    def open(self, messages: list[BaseMessage]) -> None:
        if self._usage is None:
            return
        try:
            self._usage.note_request(meter.estimate_messages(messages))
        except Exception as exc:            # 尺自己坏了也只许「这一轮没读数」，不许把回合打死
            self._usage.note_request(0)
            self._usage.error = f"计量失败：{type(exc).__name__}"

    def close(self, stopped: bool) -> None:
        if self._usage is None:
            return
        # 跑完整条流才拿真值：断开/取消时用量尚未发生完，一律声明「这轮没有真值」
        if stopped:
            self._usage.note_response(None, None)
        else:
            self._usage.note_response(self._in, self._out)

    def __call__(self, mode: str, payload: Any) -> Iterable[Signal]:
        if self._control is not None and self._control.cancelled:
            return [("stopped", {})]
        if mode == "messages":
            msg, meta = payload
            if not isinstance(msg, AIMessageChunk) or meta.get("langgraph_node") != "model":
                return []
            um = getattr(msg, "usage_metadata", None)
            if um:
                self._in = um.get("input_tokens") or self._in
                self._out = um.get("output_tokens") or self._out
            piece = str(msg.content or "")
            return [("delta", {"text": piece})] if piece else []
        if not isinstance(payload, dict):
            return []
        model_upd = payload.get("model")
        if isinstance(model_upd, dict):
            return self._model_signals(model_upd)
        tools_upd = payload.get("tools")
        if isinstance(tools_upd, dict):
            return self._tool_signals(tools_upd)
        return []

    def _model_signals(self, update: dict[str, Any]) -> list[Signal]:
        out: list[Signal] = []
        for msg in update.get("messages") or []:
            if not isinstance(msg, AIMessage):
                continue
            if msg.tool_calls:
                for call in msg.tool_calls:
                    self._calls[str(call.get("id"))] = call
                out.append(("turn", {"text": "", "tool_calls": list(msg.tool_calls)}))
            elif str(msg.content or ""):
                # 无工具轮正文即候选回复：后写的覆盖前面的（与 react 同口径）
                out.append(("turn", {"text": str(msg.content), "tool_calls": []}))
        return out

    def _tool_signals(self, update: dict[str, Any]) -> list[Signal]:
        out: list[Signal] = []
        for msg in update.get("messages") or []:
            if not isinstance(msg, ToolMessage):
                continue
            call_id = str(msg.tool_call_id)
            out.append(("tool", {
                "tool_call_id": call_id,
                "tool": msg.name or "",
                "result": str(msg.content),
                "ok": str(getattr(msg, "status", "success")) != "error",
                "call": self._calls.get(call_id, {}),
                # 草案按 artifact 里的 kind 判别（save/delete/edit/frontmatter），
                # 与 prepare_* 工具解耦：只有 KB 草案工具产带 kind 的 dict artifact。
                "artifact": getattr(msg, "artifact", None),
            }))
        return out


def stream_create_agent_graph(
    build: GraphBuilder,
    provider: LlmProvider,
    tools: list[AiTooler],
    messages: list[BaseMessage],
    control: RunControl | None = None,
    thread_id: str = "",
    resume: Any = None,
    gate: Any = None,
    usage: ContextUsage | None = None,
) -> Iterator[dict[str, Any]]:
    """create_agent 图的实时事件折流：产出与 react 流同一套词表（delta/call/step/draft/finish）。

    轮次与 react 同口径：round = 1 + 已落地 ToolMessage 数。reply 取最后一个无 tool_calls 的
    model 轮正文（与 react「后写非工具轮 content 覆盖」同语义）。计量由翻译器在 open/close
    两个时机补：开流 note_request(估算)，收尾从块 usage_metadata 取真值；未跑完（停止）则声明无真值。
    kb_assistant 无 gate、不从中断续跑：这两个形参接住但不消费（与 react 流签名对齐好分流）。
    """
    return stream_events(
        build, provider, tools, messages,
        stream_mode=["messages", "updates"],
        translator=_KbTranslator(usage=usage, control=control),
        control=control, thread_id=thread_id, gate=gate, resume=resume,
    )


def create_agent_orchestration(build: GraphBuilder) -> Orchestration:
    """把一个 create_agent 拓扑绑成编排层；形参与 react 流对齐，services 一处调用。"""
    return bind(
        build,
        stream_mode=["messages", "updates"],
        make_translator=lambda *, control=None, usage=None:
            _KbTranslator(usage=usage, control=control),
    )


# 本智能体的编排层：拓扑由工厂产出，与折流成对
KB_ASSISTANT_ORCHESTRATION = create_agent_orchestration(make_create_agent_builder())
