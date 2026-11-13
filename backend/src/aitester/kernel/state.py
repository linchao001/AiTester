"""L2 状态契约：图状态里「什么算一轮」「哪些调用还没落地」的口径。

两套状态：
- `AgentState`：单图 / 子图共用的最小状态，只有消息流；
- `StageState`：多子图宿主的父状态，在消息流之外多出「下一步去哪、这一步产出什么」。

新增一个子图不需要改这里——它只是父状态上的一个节点，消息流照旧合并。
"""

from __future__ import annotations

from typing import Annotated, Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]


class StageState(TypedDict):
    """多子图宿主的父状态。

    `next_hint` 由调度器写入、由子图之后读；`stage_target` 是上一次真正跑了哪个子图
    （调度器据此实现「监督式」动态选择）；`stage_output` 留给子图写总结，供下一步决策。
    """

    messages: Annotated[list[BaseMessage], add_messages]
    next_hint: str
    stage_started: bool
    stage_target: str
    stage_output: str


def round_no(messages: list[BaseMessage]) -> int:
    """轮次 = 已落地的 ToolMessage 条数 + 1。"""
    return 1 + sum(1 for m in messages if isinstance(m, ToolMessage))


def unanswered(messages: list[BaseMessage]) -> tuple[int, list[Any]]:
    """(最后一条带 tool_calls 的 AIMessage 下标, 它里面还没有结果可配对的调用)。

    口径与 ToolNode 自己取消息一致（实测它反向扫到第一条 AIMessage 就开跑），
    判据却是「有没有对应的 ToolMessage」而不是「在不在 tool_calls 里」——被拒的调用
    由 gate 合成了 error 结果，所以它不再执行，但必须留在清单里给 provider 看。
    """
    answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if isinstance(msg, AIMessage):
            return idx, [c for c in msg.tool_calls if str(c.get("id")) not in answered]
    return -1, []
