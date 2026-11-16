"""L2 编排内核：一次图执行的骨架——装配 config、跑图、翻译分片、折成事件流。

骨架只有一份，差异只剩两处注入点：
- `build`：这次跑哪张图（单图直连，或多子图宿主）；
- `make_translator`：这张图的框架分片怎么翻译成信号。

services 只认 `Orchestration` 对象，不按智能体/stream_kind 分叉。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator, Protocol

from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from aitester.adapters.llm import LlmProvider
from aitester.adapters.tools.base import AiTooler
from aitester.kernel.fold import EventSink, FoldState, Signal
from aitester.kernel.gate import GATE_KEY
from aitester.kernel.runtime import RUN_CONTROL_KEY, RunControl, new_thread_id

# 拓扑构建器：(provider, tools) → 已编译的图。签名固定，运行期开关一律走 config.configurable。
GraphBuilder = Callable[[LlmProvider, list[AiTooler]], CompiledStateGraph]

# 多子图宿主的中枢节点名：单子图退化成直连时不存在这个节点。
PLAN_NODE = "plan"

# 事件流：各智能体的折流实现共用这套形参，services 才不必按智能体分叉。
StreamFn = Callable[..., Iterator[dict[str, Any]]]


class Translator(Protocol):
    """把某张图的分片翻译成信号；框架差异（节点名、chunk 类型）只允许出现在实现里。"""

    def open(self, messages: list[Any]) -> None: ...

    def __call__(self, mode: str, payload: Any) -> Iterable[Signal]: ...

    def close(self, stopped: bool) -> None: ...


@dataclass(frozen=True)
class Orchestration:
    """某个智能体的编排层：构建它的图，并把一次执行实时折成事件流。

    `subgraphs` 说明这次构建的是「多子图宿主」：宿主会把子图的执行包一层再透出，
    因此必须开 `subgraphs=True` 才能拿到子层的真实分片，并按 namespace 丢掉父层包裹。
    它不是唯一来源：`stream_events` 还会用 `hosts_stages` 认一遍图的形状（见下）。
    """

    build: GraphBuilder
    stream: StreamFn
    subgraphs: bool = False


def hosts_stages(graph: Any) -> bool:
    """这张图是不是多子图宿主。

    用途只有一个：调用方（服务层、历史入口、测试）不必先知道拓扑形状，就能决定 stream
    时开不开 `subgraphs=True`——宿主是内核自己装配的，形状就由内核自己认。认错这一位
    不会报错，只会让子图的 custom 事件整段丢失（静默变哑），所以判据取「有没有中枢节点」。

    读不到拓扑的实现（只实现 stream 的测试替身、自定义包装）一律按单图处理：这种情况
    没有可丢的子层分片，维持传 `subgraphs=False` 的老行为就是对的。
    """
    describe = getattr(graph, "get_graph", None)
    if describe is None:
        return False
    return PLAN_NODE in describe().nodes


def _slice(raw: Any) -> tuple[str, str, Any]:
    """归一化分片：单图是 (mode, payload)，`subgraphs=True` 时是 (namespace, mode, payload)。"""
    if len(raw) == 3:
        return raw[0], raw[1], raw[2]
    return "", raw[0], raw[1]


def stage_of(namespace: tuple[str, ...]) -> str:
    """从 `subgraphs=True` 的 namespace 取子图名。

    实测形状是 `('stage_a:83fb5c77-76d9-…',)`：`节点名:checkpoint_id`。
    只取第一段、剥掉第一个冒号后的部分——嵌套子图的内层 namespace 不是「哪个子图在干活」，
    而父层那种空 namespace 已经在上游被丢掉了。
    """
    if not namespace:
        return ""
    return str(namespace[0]).split(":", 1)[0]


def _with_stage(signal: Signal, stage: str) -> Signal:
    """把子图名并进信号载荷：折流之后每个事件都带着「谁干的」，日志与前端都靠它分组。

    单图路径 stage 恒为空，信号原样返回——那条路的键集不能因为这次改动多出一个键。
    """
    if not stage:
        return signal
    kind, payload = signal
    return kind, {**payload, "stage": stage}


def stream_events(
    build: GraphBuilder,
    provider: LlmProvider,
    tools: list[AiTooler],
    messages: list[Any],
    *,
    stream_mode: list[str],
    translator: Translator,
    control: RunControl | None = None,
    thread_id: str = "",
    gate: Any = None,
    resume: Any = None,
    subgraphs: bool = False,
    on_event: EventSink | None = None,
) -> Iterator[dict[str, Any]]:
    """按指定拓扑执行一轮，把执行过程实时折成事件流。

    带 checkpointer 后 stream() 必须给 thread_id（缺键直接 ValueError，实测），所以这里一律
    给值：SSE 路由给 run_id（pending→resume 复用同一个），历史入口给空串自造。
    resume 非 None 表示「从中断处续跑」，此时不再投新输入——投了就变成新回合语义。

    `on_event` 是记录态出口：给了它就逐事件写运行日志，不给就是纯实时流。
    日志不参与任何 prompt 装配，所以隔离语义不受影响。
    """
    graph = build(provider, tools)
    # 拓扑从单图换成宿主时，所有既有调用点的默认参数都不该跟着改：这里认一遍形状，
    # 是宿主就自己开 `subgraphs=True`，否则子图的 delta/turn 会被父层包裹吞掉。
    nested = subgraphs or hosts_stages(graph)
    configurable: dict[str, Any] = {"thread_id": thread_id or new_thread_id()}
    if control is not None:
        configurable[RUN_CONTROL_KEY] = control
    if gate is not None:
        configurable[GATE_KEY] = gate
    kwargs: dict[str, Any] = {
        "config": {"configurable": configurable},
        "stream_mode": stream_mode,
    }
    # 只有宿主路径才传：单图构建器可能是极简实现（测试假图只吃三个形参），
    # 多传一个 kwarg 就是 TypeError。
    if nested:
        kwargs["subgraphs"] = True
    raw_stream = graph.stream(
        Command(resume=resume) if resume is not None else {"messages": messages},
        **kwargs,
    )

    translator.open(messages)
    state = FoldState(on_event=on_event)
    halted = False
    for raw in raw_stream:
        namespace, mode, payload = _slice(raw)
        # 子图的分片在父层还会被包一层（同样的 updates / interrupt 各出现一次），
        # 只收子层就不会重复计轨迹、重复挂起。
        if nested and not namespace:
            continue
        # namespace 正是「哪个子图在干活」，不能和父层包裹一起丢掉
        stage = stage_of(namespace)
        for signal in translator(mode, payload):
            yield from state.feed(_with_stage(signal, stage))
            if signal[0] == "stopped":
                halted = True
                break
        if halted:
            break
    translator.close(state.stopped)
    yield state.finish()


def bind(
    build: GraphBuilder,
    *,
    stream_mode: list[str],
    make_translator: Callable[..., Translator],
    subgraphs: bool = False,
) -> Orchestration:
    """把一个拓扑构建器与一个 translator 工厂绑成编排层。

    形参与两套流对齐，services 才能不分叉地调同一个入口。
    """

    def stream(
        provider: LlmProvider,
        tools: list[AiTooler],
        messages: list[Any],
        *,
        control: RunControl | None = None,
        thread_id: str = "",
        gate: Any = None,
        resume: Any = None,
        on_event: EventSink | None = None,
    ) -> Iterator[dict[str, Any]]:
        return stream_events(
            build, provider, tools, messages,
            stream_mode=stream_mode,
            translator=make_translator(control=control),
            control=control, thread_id=thread_id, gate=gate, resume=resume,
            subgraphs=subgraphs, on_event=on_event,
        )

    return Orchestration(build=build, stream=stream, subgraphs=subgraphs)
