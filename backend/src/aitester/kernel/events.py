"""L1 事件词表：跨智能体统一的过程块契约。

内核只认这六个词，服务层与前端也只认这六个词：
`delta`（逐字正文）/ `call`（模型要调工具）/ `wait`（挂起等人批）/
`step`（工具已落地）/ `draft`（草案待确认）/ `finish`（回合终帧）。

**键集是契约，不是建议**：字段由这里构造，消费侧严格取键、缺字段即 KeyError，
不兜默认值——兜默认会把「编排层漏发字段」这种真 bug 静默成假绿。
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


def delta_event(round_no: int, text: str) -> dict[str, Any]:
    return {"type": DELTA, "round": round_no, "text": text}


def call_event(call: dict[str, Any], round_no: int, detail: str) -> dict[str, Any]:
    return {"type": CALL, "tool": call["name"], "round": round_no, "detail": detail}


def wait_event(payload: dict[str, Any]) -> dict[str, Any]:
    """挂起载荷由授权层备齐；这里严格取键，缺字段就响亮 KeyError（不静默补空）。"""
    return {"type": WAIT, **{k: payload[k] for k in WAIT_KEYS}}


def ask_event(payload: dict[str, Any]) -> dict[str, Any]:
    """问答卡的挂起载荷：`kind` 是形状判别位，`questions` 一组问题一次挂完。"""
    return {"type": WAIT, "kind": ASK, **{k: payload[k] for k in ASK_KEYS}}


def step_event(trace: dict[str, Any]) -> dict[str, Any]:
    """过程块事件：只取四个公开键，result 刻意不外泄。"""
    return {"type": STEP, **{k: trace[k] for k in STEP_KEYS}}


def draft_event(draft: dict[str, Any]) -> dict[str, Any]:
    return {"type": DRAFT, "draft": draft}


def trace_of(tool: str, result: str, ok: bool, round_no: int, detail: str) -> dict[str, Any]:
    return {"tool": tool, "result": result, "ok": ok, "round": round_no, "detail": detail}


def finish_event(
    reply: str,
    tool_traces: list[dict[str, Any]],
    drafts: list[dict[str, Any]],
    stopped: bool,
    pending: bool,
    stage_output: Any = None,
) -> dict[str, Any]:
    """终帧。`stage_output` 只在非空时才加键：单图路径的 finish 键集必须逐字不变。"""
    event: dict[str, Any] = {
        "type": FINISH,
        "reply": reply,
        "tool_traces": tool_traces,
        "drafts": drafts,
        "stopped": stopped,
        "pending": pending,
    }
    if stage_output:
        event["stage_output"] = stage_output
    return event


def is_draft(artifact: Any) -> bool:
    """草案判别只看 artifact 结构，不与工具名耦合：带 kind 的 dict 才是草案。"""
    return isinstance(artifact, dict) and artifact.get("kind") in DRAFT_KINDS


def is_ask(payload: Any) -> bool:
    """问答卡判别与 `is_draft` 同族：只看形状位，不认哪条链路发的。"""
    return isinstance(payload, dict) and payload.get("kind") == ASK


def public_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """磁盘行 → 对外步骤：剥掉 result，只留 UI 认的四个键。"""
    return [{k: s[k] for k in STEP_KEYS} for s in steps]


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
            out[base + i] = {
                "tool": t["tool"],
                "ok": t["ok"],
                "round": t["round"],
                "detail": t["detail"],
                "result": str(t.get("result", "")),
            }
        return out
    return [
        {
            "tool": t["tool"],
            "ok": t["ok"],
            "round": t["round"],
            "detail": t["detail"],
            "result": str(t.get("result", "")),
        }
        for t in traces
    ]
