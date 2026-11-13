"""智能体实例装配：每请求现装现弃，实例不持有状态。

装配器本身是常驻的（无状态服务）：它只做「读数据 → 拼一个一次性实例」。会话历史与
持久记录住在 memory / storage 层并按键隔离，所以切智能体、切会话、切项目都不需要
维护实例生命周期，也没有跨请求可变状态可竞争。
"""

from dataclasses import dataclass
from logging import getLogger
from typing import Any

from aitester.agents import find_agent, is_platform_agent
from aitester.adapters.llm import LlmProvider
from aitester.adapters.llm.metered import MeteredProvider
from aitester.adapters.tools import build_default_registry
from aitester.adapters.tools.base import AiTooler
from aitester.adapters.tools.file_tools import FileObservationStore
from aitester.agents.case_design import CASE_DESIGN_ORCHESTRATION
from aitester.agents.kb_assistant import KB_ASSISTANT_ORCHESTRATION
from aitester.context.usage import ContextUsage
from aitester.kernel import Orchestration
from aitester.services.capability_config import CapabilityConfigService
from aitester.services.model_config import ConfigNotFoundError, ModelConfigService
from aitester.services.session_store import is_session_id

logger = getLogger(__name__)

# 智能体 → 它的编排层。编排随智能体走：每个智能体必须自带一个，这里只做认领。
_ORCHESTRATIONS: dict[str, Orchestration] = {
    "case_design": CASE_DESIGN_ORCHESTRATION,
    "kb_assistant": KB_ASSISTANT_ORCHESTRATION,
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
    # 本回合的上下文累加件：provider 侧的计量与工具侧的闸门共用它（CM-6）
    usage: ContextUsage | None = None


class AgentRuntime:
    """装配器（组合根）：产出一次性 AgentInstance。"""

    def __init__(
        self,
        capability: CapabilityConfigService,
        model_config: ModelConfigService,
        observations: FileObservationStore | None = None,
        kb=None,
    ) -> None:
        self._capability = capability
        self._model_config = model_config
        self._observations = observations if observations is not None else FileObservationStore()
        self._kb = kb

    def _metered_pair(self, provider: LlmProvider,
                      uid: str) -> tuple[LlmProvider, ContextUsage]:
        """新回合开局：窗口在这里读一次、账在这里造一本、缝在这里包一层。别无第二处。"""
        usage = ContextUsage(self._model_config.window_for(uid))
        return MeteredProvider(provider, usage), usage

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

        # 平台功能智能体短路：必须在任何能力配置读取之前（spec 裁定②）——
        # kb_assistant 不在 DEFAULT_AGENT_STATE，走 _agent_state 会误抛 ConfigNotFoundError。
        if is_platform_agent(spec.id):
            return self._build_platform_agent(
                spec, session_id, provider_override, cwd=cwd, project_id=project_id,
                session_store=session_store,
            )

        provider: LlmProvider
        uid: str
        if provider_override is not None:
            provider, uid = provider_override, ""      # 注入即短路，不解析模型（测试缝与内部调用同一入口）
            # uid 留空串：window_for("") == 0 ⇒ 离线挂具的窗口天然是「未知」，前端显示「—」。
            # 短路语义（注入替身绝不去读能力/模型配置）一个字都没改。
        else:
            uid = self._capability.effective_uid(agent_id)
            provider = self._model_config.build_provider(uid)
        provider, usage = self._metered_pair(provider, uid)

        pid = (project_id or "").strip()
        state: dict[str, Any] = self._capability.agent_state(agent_id)
        tools: list[AiTooler] = []
        if state["tool_ids"]:
            # 会话键与 memory/storage 的 scoped 键保持一致：会话按智能体隔离，
            # 「改前必读」守卫记录也必须按智能体隔离，否则 A 读过即可解锁 B 会话的写。
            registry = build_default_registry(
                cwd=cwd,
                session_id=f"{agent_id}:{session_id}",
                observed=self._observations,
                kb=self._kb,
                agent_id=agent_id,
                project_id=pid,
                usage=usage,
            )
            tools = registry.get_many(state["tool_ids"])

        return AgentInstance(
            agent_id=spec.id,
            system_prompt=spec.prompt,
            provider=provider,
            tools=tools,
            orchestration=orchestration_for(spec.id),
            usage=usage,
        )

    def _build_platform_agent(
        self,
        spec,
        session_id: str,
        provider_override: LlmProvider | None,
        *,
        cwd: str = ".",
        project_id: str = "",
        session_store: Any | None = None,
    ) -> AgentInstance:
        """平台功能智能体：强制绑定 spec.default_tool_ids，不读能力配置勾选状态。

        工具面天然按「清单 ∩ 实际可注册集合」收敛（spec 裁定②）：kb 关闭/未注入时
        knowledge_search / prepare_kb_write 不在注册表，get_many 得空面。
        必须绑定项目：cwd=项目根，Reme 池键=``{dir}/.AiTester``。
        会话仍走进程内短窗记忆（不落 session_history）；knowledge junction 由装配期
        best-effort 预热首启实例挂载（冷 workspace 修复，失败不阻断装配）。
        """
        pid = (project_id or "").strip()
        if not pid:
            raise ConfigNotFoundError("知识库助手必须先选择项目")
        provider: LlmProvider
        uid: str
        if provider_override is not None:
            provider, uid = provider_override, ""      # 注入即短路，不解析模型（同 build 口径）
        else:
            uid = self._model_config.default_uid
            provider = self._model_config.build_provider(uid)
        provider, usage = self._metered_pair(provider, uid)
        if self._kb is not None:
            # 热挂载：knowledge junction 由 reme 实例首启创建；此处 best-effort 跑一次
            # status 把首启提前到装配期，令首轮 knowledge_search 实例就绪。
            # 失败绝不影响 build：实例坏时后续 knowledge_search 自会按 503/错误文案收敛。
            try:
                self._kb.run_job_sync("status", project_id=pid, agent_id=spec.id)
            except Exception:  # 预热仅尽力而为，任何异常记录后继续装配
                logger.warning("kb_assistant 实例预热失败（不影响装配）", exc_info=True)
        registry = build_default_registry(
            cwd=cwd,
            session_id=f"{spec.id}:{session_id}",
            observed=self._observations,
            kb=self._kb,
            agent_id=spec.id,
            project_id=pid,
            usage=usage,
        )
        tools: list[AiTooler] = registry.get_many(list(spec.default_tool_ids))
        # 按需召回历史工具：只有拿到真实会话存储且 sid 为 sess_ 形态时才挂上——
        # 它读的就是本项目本会话的 jsonl，临时键/无存储情形无从读盘，不注册（面自然收敛）。
        if session_store is not None and is_session_id(session_id):
            from aitester.adapters.tools.kb_tools import RecallSessionHistoryTool

            tools.append(RecallSessionHistoryTool(
                store=session_store, session_id=session_id, usage=usage,
            ))
        return AgentInstance(
            agent_id=spec.id,
            system_prompt=spec.prompt,
            provider=provider,
            tools=tools,
            # 知识库助手把自己的 create_agent 编排层带进来（含计量折流），组合根不分支。
            orchestration=orchestration_for(spec.id),
            usage=usage,
        )
