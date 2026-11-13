"""一个智能体的静态定义：数据缝的最小单元。

这里只有纯数据，不含编排：某个智能体的图与事件流住在 ``agents/<id>/`` 自己的包里。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentSpec:
    id: str
    icon: str
    name: str
    desc: str
    prompt: str
    default_tool_ids: tuple[str, ...]
