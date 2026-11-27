"""智能体实例装配：每请求现装现弃，实例不持有状态。

装配器本身是常驻的（无状态服务）：它只做「读数据 → 拼一个一次性实例」。会话历史住在
services/session_store（项目空间的 ``.AiTester/session_history``），所以切智能体、切会话、
切项目都不需要维护实例生命周期，也没有跨请求可变状态可竞争。
"""

from dataclasses import dataclass
from typing import Any

from aitester.agents import find_agent
from aitester.adapters.llm import LlmProvider
from aitester.adapters.tools import build_default_registry
from aitester.adapters.tools.base import AiTooler
from aitester.adapters.tools.file_tools import FileObservationStore
from aitester.agents.case_design import CASE_DESIGN_ORCHESTRATION
from aitester.kernel import Orchestration
from aitester.knowledge.client import WeKnoraClient
from aitester.services.capability_config import CapabilityConfigService
from aitester.services.model_config import ConfigNotFoundError, ModelConfigService

# 智能体 → 它的编排层。编排随智能体走：每个智能体必须自带一个，这里只做认领。
_ORCHESTRATIONS: dict[str, Orchestration] = {
    "case_design": CASE_DESIGN_ORCHESTRATION,
}


def orchestration_for(agent_id: str) -> Orchestration:
    """取该智能体的编排层；未绑定即装配缺口，响亮失败（不退回任何默认图）。"""
    orchestration = _ORCHESTRATIONS.get(agent_id)
    if orchestration is None:
        raise ValueError(f"智能体「{agent_id}」未绑定编排")
    return orchestration


@dataclass(frozen=True)
class AgentInstance:
    agent_id: str
    system_prompt: str
    provider: LlmProvider
    tools: list[AiTooler]
    # 本智能体的编排层（拓扑 + 事件流）：实例只持引用，不在这里分叉
    orchestration: Orchestration


class AgentRuntime:
    """装配器（组合根）：产出一次性 AgentInstance。"""

    def __init__(
        self,
        capability: CapabilityConfigService,
        model_config: ModelConfigService,
        observations: FileObservationStore | None = None,
        kb_client: WeKnoraClient | None = None,
    ) -> None:
        self._capability = capability
        self._model_config = model_config
        self._observations = observations if observations is not None else FileObservationStore()
        self._kb_client = kb_client

    def build(
        self,
        agent_id: str,
        session_id: str,
        provider_override: LlmProvider | None = None,
        cwd: str = ".",
        project_id: str = "",
        session_store: Any | None = None,
    ) -> AgentInstance:
        spec = find_agent(agent_id)
        if spec is None:
            raise ConfigNotFoundError(f"未知智能体「{agent_id}」")

        provider: LlmProvider
        if provider_override is not None:
            provider = provider_override      # 注入即短路，不解析模型（测试缝与内部调用同一入口）
        else:
            provider = self._model_config.build_provider(
                self._capability.effective_uid(agent_id)
            )

        state: dict[str, Any] = self._capability.agent_state(agent_id)
        tools: list[AiTooler] = []
        if state["tool_ids"]:
            # 会话键与 session_store 的 scoped 键保持一致：会话按智能体隔离，
            # 「改前必读」守卫记录也必须按智能体隔离，否则 A 读过即可解锁 B 会话的写。
            registry = build_default_registry(
                cwd=cwd,
                session_id=f"{agent_id}:{session_id}",
                observed=self._observations,
                kb_client=self._kb_client,
            )
            tools = registry.get_many(state["tool_ids"])

        return AgentInstance(
            agent_id=spec.id,
            system_prompt=spec.prompt,
            provider=provider,
            tools=tools,
            orchestration=orchestration_for(spec.id),
        )
