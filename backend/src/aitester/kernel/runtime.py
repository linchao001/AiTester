"""L2 运行时原语：与拓扑无关的几件小工具（取消位、检查点、字段摘要）。

这里不出现任何业务词汇：不认识工具名、不认识授权档位、不认识子图。
智能体的编排层与内核的图构建器都只是取用它们，谁都不拥有它们。
"""

from __future__ import annotations

import json
import threading
import uuid
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver

# 进 LangGraph config.configurable 的键：值是整个 RunControl 对象（活对象可读）
RUN_CONTROL_KEY = "aitester_run_control"


class RunControl:
    """只有一格开关的取消位。置位幂等，读侧每 chunk 一次。

    带已生成的产物收尾是正常终态，所以这里没有 TurnCancelled 这类异常类型。
    """

    def __init__(self) -> None:
        self._cancelled = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self) -> None:
        self._cancelled.set()


def control_of(config: RunnableConfig | None) -> RunControl | None:
    """从注入的 RunnableConfig 取取消对象；没注入就是 None（echo、单测直调、无 stop 的路径）。"""
    if not config:
        return None
    return (config.get("configurable") or {}).get(RUN_CONTROL_KEY)


_SAVER = InMemorySaver()


def get_checkpointer() -> InMemorySaver:
    """进程级 checkpointer 单例：实例每请求现装现弃，挂起状态必须跨请求活着。

    装配期每次构图都新建图，但同一个 run 的 pending→resume 是两个请求，
    所以 checkpointer 绝不能 per-build——否则续跑拿到空线程，中断状态直接蒸发。
    清理口是 `drop_thread`（langgraph-checkpoint 4.2.0 实测：未知 id 不报错）。

    **不是业务 durable owner。** 本对象只服务「同一次 SSE run 内」的图挂起
    （工具权限 gate / 子图 interrupt → ``/chat/resume/stream``）。跨回合、跨人审、进程重启后
    的业务进度不在检查点里，要持久就落项目目录的文件。
    run 终态必须 ``drop_thread``——检查点按设计不跨回合存活。
    """
    return _SAVER


def new_thread_id() -> str:
    return uuid.uuid4().hex


def drop_thread(thread_id: str) -> None:
    """终态（落全行或截断）后释放该 run 的检查点：不删就是每轮泄漏一条线程。"""
    _SAVER.delete_thread(thread_id)


DETAIL_MAX = 80


def detail_of(call: dict[str, Any]) -> str:
    """过程块的参数摘要：JSON 序列化后截 DETAIL_MAX（command 字段不走这里，走全文）。"""
    try:
        return json.dumps(call.get("args") or {}, ensure_ascii=False)[:DETAIL_MAX]
    except (TypeError, ValueError):
        return str(call.get("args"))[:DETAIL_MAX]   # 非常规 args 不退化成报错，UI 只截一行
