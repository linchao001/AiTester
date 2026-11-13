"""监督者：每轮开跑前看用户这一句话，决定这一轮派哪条子图。

这不是模型判断，是**确定性分诊**：用户没提澄清诉求（常态）就走通用 react 子图，
只有明确说了「先把需求问清楚」才进澄清子图。两条理由：

- 常态路径不该为「猜一下」多付一次模型调用，也不该让一句话的分流带上随机性；
- 判不准时保守走通用子图——代价只是多问一轮，而不是把一次正常任务拦进澄清流程。

监督者只做「派哪条」的决定：两个子图名各自住在 `subgraphs/` 下的模块里，
澄清的诉求词与分诊判据也归 `subgraphs/clarify.py`，这里不持有任何子图细节；
将来要换成模型判定，替换那边的 `wants_clarification` 即可，
`make_supervisor` 与登记表都不用动。
"""

from __future__ import annotations

from langchain_core.messages import HumanMessage

from aitester.agents.case_design.subgraphs.clarify import CLARIFY, wants_clarification
from aitester.agents.case_design.subgraphs.converse import CONVERSE
from aitester.kernel import StagePlanner, StageState


def make_supervisor() -> StagePlanner:
    """分诊 + 接力合一：新一轮看用户说了什么，子图跑完看它给的下一跳。

    回合边界取「尾条消息是不是用户刚说的那句」：子图之间接力与收尾都发生在同一回合内
    （尾条是子图产出的消息），而跨回合的 `stage_started` 会随检查点留到下一轮——只看它
    会把「同一会话的第二轮」判成「首轮已跑完」，整轮直接空跑。
    """

    def plan(state: StageState) -> str | None:
        messages = list(state.get("messages") or [])
        if messages and isinstance(messages[-1], HumanMessage):
            # 新一轮入口：这句话就是分诊依据
            return CLARIFY if wants_clarification(messages) else CONVERSE
        hint = str(state.get("next_hint") or "").strip()
        if hint:
            return hint                       # 子图给的下一跳（接力）
        # 没收到用户消息也要能开跑（默认本就是通用子图）；已经跑过一轮就是收尾。
        return None if state.get("stage_started") else CONVERSE

    return plan
