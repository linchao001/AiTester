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
from langgraph.checkpoint.base import BaseCheckpointSaver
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


_FALLBACK: BaseCheckpointSaver = InMemorySaver()
# 按线程绑定的 saver：一次 run 的装配（build）与执行（stream_events）在同一线程
_LOCAL = threading.local()


def bind_saver(saver: BaseCheckpointSaver) -> None:
    """把 saver 绑到**当前线程**，供紧接着的图装配期读取。

    为什么是线程局部而不是「按项目查」：图只认 `compile(checkpointer=…)` 那一个对象，
    而 `config.configurable["__checkpointer"]` 实测被接受但不生效（仍写编译期绑定的那个）。
    一次 run 的装配与执行都在同一线程，所以 build 之前绑定即等价于「按 run 指定 saver」。

    单进程多项目并发时（FastAPI 线程池 + SSE 泵线程），线程局部保证互不串——
    进程级全局变量在这里是错的：A 项目的检查点会被写进 B 项目的库。

    调用方必须在生成器体内部 `try/finally` 里配对 unbind：`stream_turn` 返回的是生成器，
    实际执行发生在 SSE 泵线程，把 bind 放在路由层就会在并发下串项目。
    """
    _LOCAL.saver = saver


def unbind_saver() -> None:
    _LOCAL.saver = None


def get_checkpointer() -> BaseCheckpointSaver:
    """进程级 checkpointer：装配期每次构图都新建图，但同一个 run 的 pending→resume 是两个请求，
    所以 saver 必须跨请求活着，绝不能 per-build——否则续跑拿到空线程，中断状态直接蒸发。

    未绑定线程局部时退回进程内实现：单测、echo、历史折返这些不碰持久化的路径零改动。

    **不是业务 durable owner。** 检查点只服务「同一次 run 内」的图挂起；
    跨回合的业务进度要持久就落项目目录的文件（会话行 + 运行日志）。
    run 终态必须 ``drop_thread``——检查点按设计不跨回合存活。
    """
    return getattr(_LOCAL, "saver", None) or _FALLBACK


def new_thread_id() -> str:
    return uuid.uuid4().hex


def drop_thread(thread_id: str) -> None:
    """终态（落全行或截断）后释放该 run 的检查点：不删就是每轮泄漏一条线程。

    打在**当前线程绑定**的 saver 上：删错库会让检查点永久泄漏，
    下次启动又被当成可续 run 捡回来。
    """
    get_checkpointer().delete_thread(thread_id)


DETAIL_MAX = 80


def detail_of(call: dict[str, Any]) -> str:
    """过程块的参数摘要：JSON 序列化后截 DETAIL_MAX（command 字段不走这里，走全文）。"""
    try:
        return json.dumps(call.get("args") or {}, ensure_ascii=False)[:DETAIL_MAX]
    except (TypeError, ValueError):
        return str(call.get("args"))[:DETAIL_MAX]   # 非常规 args 不退化成报错，UI 只截一行
