"""L2 授权闸门的机制层：逐条判定 → 逐条 interrupt → 补齐被拒调用的结果。

这里只认「一条调用要不要挂起」的抽象形状，不认识工具名、不认识权限档位：
判定规则（哪些算危险操作、记住表怎么分组）由调用方以 `lookup` + `planner` 注入。

节点体会被 langgraph 在每次 resume 时从头重跑，已答过的 interrupt 直接返回缓存值，
所以除了往 `remembered` 集合加键之外，这里不得有任何副作用。
"""

from __future__ import annotations

from typing import Any, Callable, Protocol

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

# 进 config.configurable 的键：与 RUN_CONTROL_KEY 同一条注入通道（GraphBuilder 签名不许多带参数）
GATE_KEY = "aitester_gate"

APPROVE = "approve"
REJECT = "reject"
# interrupt 的第二种人类输入：自由作答（问答卡），与批准/拒绝并列存放
ANSWER = "answer"
REJECT_PREFIX = "用户拒绝了此操作："


class GateAuthError(ValueError):
    """决策值非法 = 装配 bug：不外泄原文，路由按固定中文处理。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class GateItem(Protocol):
    """闸门对「一条待批调用」的全部要求，领域侧实现它即可。

    `plan` 是领域自己的判据产物，机制层只读它的 `remember_key`（记住表的分组键）。
    """

    call_id: str
    payload: dict[str, Any]
    plan: Any

    def rejected_message(self) -> ToolMessage: ...


def gate_of(config: RunnableConfig | None) -> Any | None:
    """从注入的 RunnableConfig 取执法上下文；没注入 = 不执法（echo、单测直调、free 档）。"""
    if not config:
        return None
    return (config.get("configurable") or {}).get(GATE_KEY)


def decision_from(value: Any) -> dict[str, Any]:
    """`interrupt()` 的返回值 → 决策。只认两个字面值，其余一律响亮失败。"""
    if not isinstance(value, dict):
        raise GateAuthError("授权决策格式不正确")
    decision = str(value.get("decision") or "")
    if decision not in (APPROVE, REJECT):
        raise GateAuthError("授权决策格式不正确")
    return {"decision": decision, "remember": bool(value.get("remember"))}


def answers_from(value: Any) -> dict[str, str]:
    """问答卡的续跑值 → {问题 id: 作答}。空作答与错的形状一样响亮失败，不静默补空。"""
    if not isinstance(value, dict) or str(value.get("decision") or "") != ANSWER:
        raise GateAuthError("作答格式不正确")
    answers = value.get("answers")
    if not isinstance(answers, dict) or not answers:
        raise GateAuthError("作答格式不正确")
    return {str(k): str(v) for k, v in answers.items()}


def make_gate_node(
    lookup: Callable[[RunnableConfig | None], Any | None],
    planner: Callable[[list[dict[str, Any]], Any], list[GateItem]],
):
    """返回 gate 节点体：逐条判定 → 逐条 interrupt。

    `planner(calls, ctx)` 只回答「这一批里哪些要过闸门」，顺序即挂起顺序。
    """

    def gate_node(state: dict, config: RunnableConfig) -> dict[str, list]:
        messages = state.get("messages") or []
        if not messages:
            # 没有待批的消息（例如空需求直接收尾）：闸门无事可做，不是错误。
            return {"messages": []}
        last = messages[-1]
        if not isinstance(last, AIMessage) or not last.tool_calls:
            return {"messages": []}
        ctx = lookup(config)
        if ctx is None:
            return {"messages": []}                      # 空 list，绝不返回 {}
        items = planner(list(last.tool_calls), ctx)
        if not items:
            return {"messages": []}
        rejected_ids: set[str] = set()
        remembered_keys: list[str] = []
        for item in items:
            decision = decision_from(interrupt(item.payload))
            if decision["decision"] == APPROVE:
                if decision["remember"]:
                    remembered_keys.append(item.plan.remember_key)
            else:
                rejected_ids.add(item.call_id)
        # 唯一允许的副作用（同键同值覆盖幂等），但必须等整条循环跑完才落表：
        # langgraph 的续跑值按「第几次挂起」位置匹配（实测 scratchpad.resume[idx]），
        # 中途改 remembered 会让下一次重跑的 planner 变短，后面的调用继承前一条的决策。
        ctx.remembered.update(remembered_keys)
        # 原样保留那条 AIMessage 的 tool_calls，只补被拒调用的结果：provider 的硬约束是
        # 「声明了的每个 tool_call_id 都要有对应 tool 消息」，把被拒的剔出清单反而失衡
        # （真机 400，见 test_chat_auth.check_tool_protocol）。不执行由 tools 节点负责。
        return {"messages": [i.rejected_message()
                             for i in items if i.call_id in rejected_ids]}

    return gate_node
