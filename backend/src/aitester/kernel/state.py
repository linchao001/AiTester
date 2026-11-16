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
    """子图私有状态：`messages` 只在本子图内累积，`reply` 是唯一交给父图的正文。"""

    messages: Annotated[list[BaseMessage], add_messages]
    reply: str


class ReactInput(TypedDict, total=False):
    """react 子图的输入端口：父图只投喂对话，不共享内部工具流水。"""

    messages: list[BaseMessage]


class ReactOutput(TypedDict, total=False):
    """react 子图的输出端口。

    `messages` 必须保留在输出端口里：langgraph 在 `subgraphs=True` 时按输出 schema 过滤
    节点更新，剔掉它会把 tool 更新整段过滤成 None（step/draft 全部丢失）。子图在退出节点
    里删除全部私有消息，所以最终合并回父图的 `messages` 是空列表，不会泄漏。
    """

    messages: list[BaseMessage]
    reply: str


class StageState(TypedDict):
    """多子图宿主的父状态（公共区）。

    `messages` 只放对外对话：本轮用户输入 + 各子图交回的最终回复；
    `request` 是本轮用户这句话（给需要纯文本输入的子图）；
    `reply` 是子图交回的正文出口，由宿主在回到中枢时转成一条 AIMessage。
    `next_hint` 由调度器写入、由子图之后读；`stage_target` 是上一次真正跑了哪个子图
    （调度器据此实现「监督式」动态选择）。
    """

    messages: Annotated[list[BaseMessage], add_messages]
    request: str
    reply: str
    next_hint: str
    stage_started: bool
    stage_target: str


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
