"""L2 折流内核：把「编排层翻译出来的信号」折成 L1 的六词事件流。

分工是死的：translator 只负责把某个图框架的分片翻译成信号（认识节点名、认识 chunk 类型），
这里只负责信号的合并语义（轮次、回复覆盖、轨迹累积、草案识别）——两套图（自定义 react /
create_agent）的差异全部止步于 translator，折流骨架只有一份。

**取消不在这里做**：分片之间做取消检查会丢掉「已生成正文但尚未下发 turn」的那一段，
把带部分正文的正常收尾打成空回复。取消由 translator 自己判定并返回 `("stopped", {})`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator

from aitester.kernel.events import (
    ask_event,
    call_event,
    delta_event,
    draft_event,
    finish_event,
    is_ask,
    is_draft,
    step_event,
    trace_of,
    wait_event,
)
from aitester.kernel.runtime import detail_of

# 信号 = (kind, payload)。kind 是 translator 与折流之间的私有词表，不是对外事件。
Signal = tuple[str, dict[str, Any]]


@dataclass
class FoldState:
    """一次图执行的可变累积态；`feed` 每收一条信号增量吐事件。"""

    reply: str = ""
    stopped: bool = False
    pending: bool = False
    tool_traces: list[dict[str, Any]] = field(default_factory=list)
    drafts: list[dict[str, Any]] = field(default_factory=list)
    stage_output: Any = None
    # 调用 id → 它在第几轮被声明。同一批里多条 ToolMessage 必须共享这一轮的 round，
    # 所以 step 的轮次取声明时的记录值，而不是「已落地条数 + 1」。
    _calls: dict[str, int] = field(default_factory=dict)

    def _round(self) -> int:
        return 1 + len(self.tool_traces)

    def feed(self, signal: Signal) -> Iterator[dict[str, Any]]:
        kind, payload = signal
        if kind == "delta":
            round_no = int(payload.get("round") or self._round())
            yield delta_event(round_no, str(payload.get("text") or ""))
        elif kind == "turn":
            self.stopped = self.stopped or bool(payload.get("stopped"))
            round_no = max(self._round(), int(payload.get("round") or 0))
            calls = payload.get("tool_calls") or []
            if calls:
                for call in calls:
                    self._calls[str(call.get("id"))] = round_no
                    yield call_event(call, round_no, detail_of(call))
            elif payload.get("text"):
                # 同口径：后写的非工具轮正文覆盖前面的（中间轮文本因此不落盘）
                self.reply = str(payload["text"])
        elif kind == "tool":
            fallback = self._round()          # 必须在 append 之前取：append 后它已是下一轮
            call_id = str(payload.get("tool_call_id") or "")
            trace = trace_of(
                str(payload.get("tool") or ""),
                str(payload.get("result", "")),
                bool(payload.get("ok", True)),
                self._calls.get(call_id, fallback),
                detail_of(payload.get("call") or {}),
            )
            self.tool_traces.append(trace)
            yield step_event(trace)
            artifact = payload.get("artifact")
            if is_draft(artifact):
                self.drafts.append(artifact)
                yield draft_event(artifact)
        elif kind == "interrupts":
            # 挂起载荷有两种形状：问答卡带 `kind`，授权卡是六键。判别只看载荷自身，
            # 折流不认识哪条链路发的——同一条 interrupt 通道能承载两类人类输入。
            for hit in payload["hits"]:
                yield ask_event(hit.value) if is_ask(hit.value) else wait_event(hit.value)
            self.pending = True
        elif kind == "stage":
            self.stage_output = payload.get("stage_output")
        elif kind == "stopped":
            self.stopped = True
        else:
            raise ValueError(f"未知的折流信号：{kind}")

    def finish(self) -> dict[str, Any]:
        return finish_event(self.reply, self.tool_traces, self.drafts,
                            self.stopped, self.pending, self.stage_output)


def fold(signals: Iterable[Signal]) -> dict[str, Any]:
    """一次性折返壳：把信号流折回 {reply, tool_traces, drafts}（历史入口与单测的形状）。"""
    state = FoldState()
    for signal in signals:
        for _ in state.feed(signal):
            pass
    return {"reply": state.reply, "tool_traces": state.tool_traces, "drafts": state.drafts}
