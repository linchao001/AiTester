"""L1 事件词表：跨智能体统一的过程块契约。

内核只认这六个词，服务层与前端也只认这六个词：
`delta`（逐字正文）/ `call`（模型要调工具）/ `wait`（挂起等人批）/
`step`（工具已落地）/ `draft`（草案待确认）/ `finish`（回合终帧）。

**键集是契约，不是建议**：字段由这里构造，消费侧严格取键、缺字段即 KeyError，
不兜默认值——兜默认会把「编排层漏发字段」这种真 bug 静默成假绿。

`stage` 是唯一的可选键：单图路径没有子图概念，键集必须逐字不变；
宿主路径下它标出「这一步是哪个子图干的」，前端按它归组、日志按它分栏。
"""

from __future__ import annotations

from typing import Any

DELTA = "delta"
CALL = "call"
WAIT = "wait"
STEP = "step"
DRAFT = "draft"
FINISH = "finish"

# step / wait：喂给 UI 过程块的字段（严格取键，缺字段即 KeyError）
STEP_KEYS = ("tool", "ok", "round", "detail")
# 磁盘多 result（全量工具输出）；对外 API/SSE 仍只暴露 STEP_KEYS
DISK_STEP_KEYS = ("tool", "ok", "round", "detail", "result")
# 日志落库时的稳定键：`type` 决定折回哪种事件，`stage` 决定归到哪条子图
JOURNAL_KEYS = ("type", "stage")
# wait 事件喂给 pending 队列的字段（与 STEP_KEYS 同口径）
WAIT_KEYS = ("call_id", "tool", "action", "target", "command", "cwd")
# wait 的第二种形状：整组澄清问答卡。不新增第七个事件词——前端按 `kind` 分派卡片，
# 六键授权卡不带 `kind` 仍按授权处理，既有消费侧零改动。
ASK = "ask"
ASK_KEYS = ("call_id", "title", "questions")
# 落盘用的一条工具轨迹；result 只进 finish，不外泄到 step
TRACE_KEYS = ("tool", "result", "ok", "round", "detail")
FINISH_KEYS = ("reply", "tool_traces", "drafts", "stopped", "pending")
# 知识库草案的 artifact.kind 取值：只有这四类走 draft 通道，其余 artifact 是模型可见数据
DRAFT_KINDS = ("save", "delete", "edit", "frontmatter")


def _staged(event: dict[str, Any], stage: str) -> dict[str, Any]:
    """只在有子图时加 `stage` 键：单图路径的事件键集必须逐字不变。"""
    if stage:
        event["stage"] = stage
    return event


def delta_event(round_no: int, text: str, stage: str = "") -> dict[str, Any]:
    return _staged({"type": DELTA, "round": round_no, "text": text}, stage)


def call_event(call: dict[str, Any], round_no: int, detail: str,
               stage: str = "") -> dict[str, Any]:
    return _staged({"type": CALL, "tool": call["name"], "round": round_no,
                    "detail": detail}, stage)


def wait_event(payload: dict[str, Any], stage: str = "") -> dict[str, Any]:
    """挂起载荷由授权层备齐；这里严格取键，缺字段就响亮 KeyError（不静默补空）。"""
    return _staged({"type": WAIT, **{k: payload[k] for k in WAIT_KEYS}}, stage)


def ask_event(payload: dict[str, Any], stage: str = "") -> dict[str, Any]:
    """问答卡的挂起载荷：`kind` 是形状判别位，`questions` 一组问题一次挂完。"""
    return _staged({"type": WAIT, "kind": ASK, **{k: payload[k] for k in ASK_KEYS}}, stage)


def step_event(trace: dict[str, Any], stage: str = "") -> dict[str, Any]:
    """过程块事件：只取四个公开键，result 刻意不外泄。"""
    return _staged({"type": STEP, **{k: trace[k] for k in STEP_KEYS}}, stage)


def draft_event(draft: dict[str, Any], stage: str = "") -> dict[str, Any]:
    return _staged({"type": DRAFT, "draft": draft}, stage)


def trace_of(tool: str, result: str, ok: bool, round_no: int, detail: str) -> dict[str, Any]:
    return {"tool": tool, "result": result, "ok": ok, "round": round_no, "detail": detail}


def finish_event(
    reply: str,
    tool_traces: list[dict[str, Any]],
    drafts: list[dict[str, Any]],
    stopped: bool,
    pending: bool,
    stage: str = "",
) -> dict[str, Any]:
    """终帧。`stage` 取最后一个非空值：终帧归到「最后干活的子图」。"""
    return _staged({
        "type": FINISH,
        "reply": reply,
        "tool_traces": tool_traces,
        "drafts": drafts,
        "stopped": stopped,
        "pending": pending,
    }, stage)


def is_draft(artifact: Any) -> bool:
    """草案判别只看 artifact 结构，不与工具名耦合：带 kind 的 dict 才是草案。"""
    return isinstance(artifact, dict) and artifact.get("kind") in DRAFT_KINDS


def is_ask(payload: Any) -> bool:
    """问答卡判别与 `is_draft` 同族：只看形状位，不认哪条链路发的。"""
    return isinstance(payload, dict) and payload.get("kind") == ASK


def public_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """磁盘行 → 对外步骤：剥掉 result，只留 UI 认的四个键（+ 可选的 stage）。"""
    return [
        {**{k: s[k] for k in STEP_KEYS},
         **({"stage": str(s["stage"])} if s.get("stage") else {})}
        for s in steps
    ]


def _disk_step(trace: dict[str, Any]) -> dict[str, Any]:
    """一条轨迹 → 磁盘步骤行。`stage` 只在有子图时加键，单图路径行形状逐字不变。"""
    step = {
        "tool": trace["tool"],
        "ok": trace["ok"],
        "round": trace["round"],
        "detail": trace["detail"],
        "result": str(trace.get("result", "")),
    }
    if trace.get("stage"):
        step["stage"] = str(trace["stage"])
    return step


def steps_for_disk(
    outcome: dict[str, Any] | None, public: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """用 finish.tool_traces 给本段 steps 补 result；续跑时 public 含前段，traces 只覆盖尾部。"""
    traces = (outcome or {}).get("tool_traces")
    if not isinstance(traces, list) or not traces:
        return list(public)
    out = [dict(s) for s in public]
    if len(out) >= len(traces):
        base = len(out) - len(traces)
        for i, t in enumerate(traces):
            out[base + i] = _disk_step(t)
        return out
    return [_disk_step(t) for t in traces]
