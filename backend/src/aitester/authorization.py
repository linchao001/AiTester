"""授权策略的通用契约：三档权限口径与闸门上下文。

这里只放「跨层共用、且与具体智能体无关」的东西：合法的权限档位、非法档位的中文说明、
以及闸门上下文的形状与「什么情况下根本不执法」。**判定哪些工具危险**属于具体智能体的
领域判据（`agents/<id>/auth_rules.py`），不在这层；开发平台层（services / interaction）
因此不必 import 任何一个具体智能体。

依赖方向：本模块只依赖标准库与共享内核，services / interaction / agents 都向下取用它。
"""

from __future__ import annotations

from dataclasses import dataclass, field

PERM_MODES: tuple[str, str, str] = ("free", "boundary", "strict")
DEFAULT_PERM_MODE = "free"

# 逐字取自 spec「错误处理」表：改一个字，单测与走查会同时对不上
PERM_MODE_DETAIL = "无效的权限模式，请选择自由权限、只批界外或严格权限"


class PermModeError(ValueError):
    """权限模式非法。路由按 400 落 `.detail`（`_GUARD_MAP` 认这个属性）。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def validate_perm_mode(perm_mode: str) -> str:
    """空串按默认档：`/kb` 与旧客户端根本不发这个字段（裁定 9）。"""
    mode = (perm_mode or DEFAULT_PERM_MODE).strip()
    if mode not in PERM_MODES:
        raise PermModeError(PERM_MODE_DETAIL)
    return mode


@dataclass
class GateContext:
    perm_mode: str
    project_dir: str          # 已 expanduser 再 resolve 的字符串（与工具 cwd 认同同一个展开）
    session_key: str          # f"{agent_id}:{session_id}"：记住表的分组键（R5）
    remembered: set[str] = field(default_factory=set)


def build_gate_context(perm_mode: str, project_dir: str, session_key: str,
                       remembered: set[str]) -> GateContext | None:
    """free 档或空项目落点 → None：节点整段直通。平台智能体由 chat 层不传 gate。"""
    if perm_mode == "free" or not project_dir:
        return None
    return GateContext(perm_mode=perm_mode, project_dir=project_dir,
                       session_key=session_key, remembered=remembered)
