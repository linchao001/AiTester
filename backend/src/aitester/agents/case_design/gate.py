"""授权 gate 的领域判据：哪些调用要过闸门、卡片上写什么。

挂起机制（逐条 interrupt、被拒调用补结果、记住表回填）住在内核 `aitester.kernel.gate`，
权限档位与闸门上下文的形状住在 `aitester.authorization`；
本文件只回答该智能体的领域问题——「这一条算不算危险操作」与「卡片上给用户看什么」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langchain_core.messages import ToolMessage

from aitester.agents.case_design.auth_rules import AuthTarget, needs_approval, plan_target
from aitester.authorization import GateContext
from aitester.kernel.gate import REJECT_PREFIX

__all__ = ["AuthItem", "plan_items"]


@dataclass
class AuthItem:
    call: dict[str, Any]
    plan: AuthTarget
    call_id: str

    @property
    def tool_id(self) -> str:
        return str(self.call.get("name") or "")

    @property
    def payload(self) -> dict[str, Any]:
        """`wait` 事件载荷 = 卡片所需全部（R11：命令全文，不适用 DETAIL_MAX）。"""
        return {"type": "wait", "call_id": self.call_id, "tool": self.tool_id,
                "action": self.plan.action, "target": self.plan.target,
                "command": self.plan.command, "cwd": self.plan.cwd}

    def rejected_message(self) -> ToolMessage:
        shown = self.plan.target or self.plan.command
        return ToolMessage(
            content=f"{REJECT_PREFIX}{self.plan.action} {shown}".strip(),
            tool_call_id=self.call_id, name=self.tool_id, status="error")


def build_gate_context(perm_mode: str, project_dir: str, session_key: str,
                       remembered: set[str]) -> GateContext | None:
    """free 档或空项目落点 → None：节点整段直通。平台智能体由 chat 层不传 gate。"""
    if perm_mode == "free" or not project_dir:
        return None
    return GateContext(perm_mode=perm_mode, project_dir=project_dir,
                       session_key=session_key, remembered=remembered)


def plan_items(calls: list[dict[str, Any]], ctx: GateContext) -> list[AuthItem]:
    """纯判定：这一批调用里哪些要过闸门（保持数组顺序 = interrupt 的逐个挂起顺序）。"""
    out: list[AuthItem] = []
    for call in calls:
        tool_id = str(call.get("name") or "")
        args = call.get("args") or {}
        plan = plan_target(tool_id, args, ctx.project_dir)
        if plan is None:
            continue
        if not needs_approval(tool_id, args, ctx.perm_mode,
                              ctx.project_dir, ctx.remembered):
            continue
        out.append(AuthItem(call=call, plan=plan,
                            call_id=str(call.get("id") or "")))
    return out
