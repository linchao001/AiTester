import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from aitester.adapters.llm import LlmProvider, MockProvider, ProviderConfigError
from aitester.adapters.tools.base import AiTooler
from aitester.agents import is_platform_agent
from aitester.authorization import DEFAULT_PERM_MODE, GateContext, build_gate_context, validate_perm_mode
from aitester.context import ContextBuilder, PassthroughContextBuilder
from aitester.kernel import (
    Orchestration, RunControl, bind_saver, drop_thread, new_thread_id, unbind_saver,
)
from aitester.kernel.events import (
    ASK as _ASK,
    ASK_KEYS as _ASK_KEYS,
    STEP_KEYS as _STEP_KEYS,
    WAIT_KEYS as _WAIT_KEYS,
    is_ask as _is_ask,
    public_steps as _public_steps,
    steps_for_disk as _steps_for_disk,
)
from aitester.memory import InMemoryMemoryStore, MemoryStore
from aitester.services.agent_runtime import AgentRuntime
from aitester.services.pending import (
    PENDING_GONE_DETAIL,
    PendingEntry,
    PendingGoneError,
    PendingRegistry,
)
from aitester.services.project_config import (
    ProjectConfigError,
    ProjectService,
    dir_exists,
)
from aitester.services.session_locator import SessionLocator
from aitester.services.session_store import (
    MISSING_SESSION_DETAIL,
    SessionStoreError,
    _now_ms,
    is_session_id,
)
from aitester.storage import InMemoryRepository, Repository

SYSTEM_PROMPT = "你是 AiTester 测试智能体（骨架占位）。"

# 主聊天：只截 prompt，磁盘保留全量（spec 裁定 6），与 frontend HISTORY_MAX 同一常数。
# 知识库助手不再截窗：默认不把历史注入 prompt，改由 recall_session_history 工具按需召回。
HISTORY_MAX = 40
KB_ASSISTANT_ID = "kb_assistant"

logger = logging.getLogger(__name__)

# 过程块的字段与两个折返壳住在内核事件词表里：严格取键的消费口径全仓只有一份。


@dataclass(frozen=True)
class PreparedRun:
    """守门已过、装配已完成的回合：路由拿到它才允许开始推流。

    字段一次给齐（含已拼好的 messages），流开始后不再有任何 4xx 判据。
    """

    key: str                      # 记忆键 f"{agent_id}:{session_id}"
    session_id: str
    message: str
    provider: LlmProvider
    system_prompt: str
    # 本智能体自己的编排层（拓扑 + 事件流）：服务层拿着它执行，不认智能体名字、不分叉
    orchestration: Orchestration
    tools: list[AiTooler]
    memory: MemoryStore
    messages: list[BaseMessage]
    perm_mode: str = DEFAULT_PERM_MODE
    agent_id: str = ""
    project_id: str = ""
    project_dir: str = ""         # expanduser 再 resolve：判定与续跑守卫都认它
    gate: GateContext | None = None


class ChatService:
    """业务门面：装配四层并把一次回合拆成「守门 → 事件流 → 终态落盘」。"""

    def __init__(
        self,
        provider: LlmProvider | None = None,
        memory: MemoryStore | None = None,
        context: ContextBuilder | None = None,
        repo: Repository | None = None,
        agent_runtime: AgentRuntime | None = None,
        sessions: SessionLocator | None = None,
        projects: ProjectService | None = None,
        pending: PendingRegistry | None = None,
        personal: Any | None = None,
        journals: Any | None = None,
    ) -> None:
        self.provider = provider
        self.agent_runtime = agent_runtime
        self.memory = memory or InMemoryMemoryStore()
        self.context = context or PassthroughContextBuilder()
        self.repo = repo or InMemoryRepository()
        self.sessions = sessions
        self.projects = projects
        # 待批表：装配位注入（与 run_registry 同处 app.state），单测直调时自持一份
        self.pending = pending if pending is not None else PendingRegistry()
        # Reme 个人记忆（可选）；None=不挂钩子（存量单测 / 未启用）
        self.personal = personal
        # 运行日志（可选）：None=不记账（存量单测直调、echo 路径）
        self.journals = journals

    def _saver_for(self, project_id: str):
        """本项目的检查点 saver；没装日志（存量单测直调）就退回进程内实现。"""
        if self.journals is None or not project_id:
            return None
        try:
            return self.journals.saver_for(project_id)
        except Exception:
            logger.warning("检查点库不可用，本轮退回进程内：project=%s",
                           project_id, exc_info=True)
            return None

    def _journal_sink(self, project_id: str, run_id: str):
        """本轮的记录态出口：每条事件追加一行日志。

        日志失败绝不打断回合——记账是旁路，用户正在看的答案比日志完整更重要。
        但失败要留话：静默吞掉会让「日志怎么少了半轮」永远查不出来。
        """
        if self.journals is None or not project_id or not run_id:
            return None
        try:
            journal = self.journals.journal_for(project_id)
        except Exception:
            logger.warning("运行日志不可用，本轮不记账：project=%s", project_id, exc_info=True)
            return None

        def sink(type_: str, event: dict[str, Any]) -> None:
            try:
                journal.append(run_id, str(event.get("stage") or ""), type_, event)
            except Exception:
                logger.warning("写入运行日志失败：run=%s type=%s", run_id, type_, exc_info=True)

        return sink

    def _complete(
        self,
        key: str,
        message: str,
        provider: LlmProvider,
        system_prompt: str,
    ) -> dict[str, Any]:
        """echo 专用的一次性回合：七层 trace 是它的验收物，故与 send 路径分开留。"""
        trace: list[str] = ["services", "context", "agents", "adapters"]
        history = self.memory.recall(key)[-HISTORY_MAX:]
        messages = self.context.build(system_prompt, history, message)
        reply = provider.complete(messages)

        self.memory.save(key, "user", message)
        self.memory.save(key, "assistant", reply)
        trace.append("memory")
        self.repo.put(f"session:{key}", {"session_id": key, "last_reply": reply})
        trace.append("storage")
        return {"reply": reply, "trace": trace, "model": provider.model_ref}

    def echo(self, session_id: str, message: str) -> dict[str, Any]:
        """七层 trace 回归链路：永远走 mock，与真实 provider 配置无关。"""
        result = self._complete(session_id, message, MockProvider(), SYSTEM_PROMPT)
        return {"reply": result["reply"], "trace": result["trace"]}

    def _guard_project(self, project_id: str) -> dict[str, Any]:
        """守门只有一段：prepare 与 resume_stream 复用同一函数、同一条 detail（第 2 片教训）。

        复用项目页读侧同一只探测（裁定 3）：展开 ~、绝不 mkdir、吞 (OSError, ValueError)，
        畸形 dir（NUL 走 ValueError）在此同样答「不可达」→ 中文 400，绝不外泄成 500。
        """
        pid = (project_id or "").strip()
        if not pid:
            raise ProjectConfigError("请先选择项目，再发送消息")
        if self.projects is None:
            raise ProjectConfigError("服务未装配项目配置，请通过 create_app 启动后端")
        project = self.projects.get(pid)          # 未知项目 → ConfigNotFoundError → 路由 404
        if not dir_exists(project["dir"]):
            raise ProjectConfigError(
                f"项目「{project['name']}」的目录 {project['dir']} 不存在或不可访问，"
                "请到项目页确认路径"
            )
        return project

    def prepare(
        self, session_id: str, message: str, agent_id: str, project_id: str = "",
        perm_mode: str = DEFAULT_PERM_MODE,
    ) -> PreparedRun:
        """守门 + 装配 + 记忆选择 + 上下文拼装：全部会以 4xx 结束的段落只在这里存在一份。

        项目维度：所有智能体（含 kb_assistant）都必须绑定项目；落点取项目 dir，
        Reme 走 ``{dir}/.AiTester``。平台智能体仍不落 session_history / 个人记忆钩子，
        只保留进程内短窗多轮。
        """
        if self.agent_runtime is None:
            raise ProviderConfigError(
                "服务未装配智能体运行时，请通过 create_app 启动后端"
            )
        mode = validate_perm_mode(perm_mode)      # 第一句：非法档位在任何副作用之前 400
        platform = is_platform_agent(agent_id)
        project = self._guard_project(project_id)
        pid = (project_id or "").strip()
        sid = (session_id or "").strip()
        store = None
        # 会话落盘对所有智能体一视同仁（含 kb_assistant）：平台助手不再只走进程内短窗，
        # 历史逐回合落 session_history/<agent>/，供列表与 recall_session_history 工具读回。
        if self.sessions is not None and pid:
            store = self.sessions.for_agent(pid, agent_id)
        if not sid:
            if store is None:
                raise ProviderConfigError("请指定会话 id 或通过 create_app 装配会话存储")
            sid = store.new_id()
        elif store is not None and is_session_id(sid):
            existing = store.get(sid)
            if existing is None:
                raise SessionStoreError(MISSING_SESSION_DETAIL)
            # 会话归属校验：sess_* 续写前先判等 agent_id，否则任何 agent_id 都能往别人的会话里写；
            # 项目维度不进键（第 2 片裁定 2），归属就靠这两维判等，detail 经路由 SessionStoreError→404 落到用户
            if existing.agent_id != agent_id:
                raise SessionStoreError("会话不属于该智能体")
            # 第二维（第 2 片）：项目归属同判据；平台智能体不落的会话不参与比对
            if existing.project_id != pid:
                raise SessionStoreError("会话不属于该项目")

        # 装配落点：项目 dir（产出物 / 相对路径归位）；平台智能体 Reme 同绑该项目 .AiTester
        instance = self.agent_runtime.build(
            agent_id,
            sid,
            provider_override=self.provider,
            # 验真与落点必须认同一个展开结果，否则 `~` 项目会被 `mkdir` 建成字面 `~` 目录树
            # （dir_exists 先 expanduser 才答「可达」，fs_tool._resolve 却从不展 `~`）：只在这里展开，
            # 落盘数据与 UI 仍是用户输入的原始形态，无迁移
            cwd=str(Path(project["dir"]).expanduser()),
            project_id=pid,
            session_store=store,
        )

        use_file = store is not None and is_session_id(sid)
        memory: MemoryStore
        if use_file:
            # 延迟导入：避免顶层 memory.session.file_memory → services → chat 成环
            from aitester.memory.session.file_memory import FileMemoryStore

            memory = FileMemoryStore(store, pid)
        else:
            memory = self.memory

        # 判定与落点认同一个展开：dir 配成 ~/x 时两侧都看到家目录（第 2 片教训的对称面）
        project_dir = str(Path(project["dir"]).expanduser().resolve())
        key = f"{instance.agent_id}:{sid}"
        # 上下文机制分层：平台助手（kb_assistant）默认零历史注入——既往对话只落盘，
        # 需要时由智能体调 recall_session_history 按需召回填充；主聊天仍截最近 HISTORY_MAX。
        if platform:
            history: list[dict[str, str]] = []
        else:
            history = memory.recall(key)[-HISTORY_MAX:]
        messages = _to_langchain_messages(
            self.context.build(instance.system_prompt, history, message)
        )
        if self.personal is not None and not platform and pid:
            hit = self.personal.auto_search_for_turn(
                project_id=pid, agent_id=instance.agent_id, query=message,
            )
            if hit:
                # 插在 system 之后：只影响当回合 LLM 上下文，不落 SessionStore
                insert_at = 1 if messages and isinstance(messages[0], SystemMessage) else 0
                messages.insert(
                    insert_at,
                    SystemMessage(content=f"[aitester_personal_memory]\n{hit}"),
                )
        # 平台智能体：有项目落点但仍不走文件写授权闸（工具面只读检索 + 确认卡写）
        gate = None if platform else build_gate_context(
            mode, project_dir, key, self.pending.remembered_for(key),
        )
        return PreparedRun(
            key=key,
            session_id=sid,
            message=message,
            provider=instance.provider,
            system_prompt=instance.system_prompt,
            orchestration=instance.orchestration,
            tools=instance.tools,
            memory=memory,
            messages=messages,
            perm_mode=mode,
            agent_id=instance.agent_id,
            project_id=pid,
            project_dir=project_dir,
            gate=gate,
        )

    def _persist(
        self, prepared: PreparedRun, reply: str, steps: list[dict[str, Any]], stopped: bool,
        run_id: str = "",
    ) -> None:
        """终态落盘：用户句 + assistant 句（带 steps/stopped）+ 仓储快照，顺序与迁移前一致。

        `run_id` 挂在 assistant 行上：前端凭它回放这次 run 的完整过程
        （finish.reply 只留最后一个子图的正文，多子图的中间结论只在运行日志里）。
        """
        prepared.memory.save(prepared.key, "user", prepared.message)
        # run_id 只挂 assistant 行：用户那句不产出过程，挂上去会让回放多出一次空 run
        prepared.memory.save(prepared.key, "assistant", reply,
                             steps=steps, stopped=stopped, run_id=run_id)
        self.repo.put(f"session:{prepared.key}",
                      {"session_id": prepared.key, "last_reply": reply})
        # 平台智能体（kb_assistant）即使已绑项目也不写 Reme 个人记忆
        if (self.personal is not None
                and prepared.project_id
                and prepared.agent_id
                and not is_platform_agent(prepared.agent_id)):
            # 按用户回合累计；默认每 5 轮后台 flush（对齐 QwenPaw auto_memory_interval）
            self.personal.note_user_turn(
                project_id=prepared.project_id,
                agent_id=prepared.agent_id,
                session_id=prepared.session_id,
                messages=[
                    {"role": "user", "content": prepared.message},
                    {"role": "assistant", "content": reply},
                ],
            )

    def stream_turn(
        self, prepared: PreparedRun, control: RunControl | None = None, run_id: str = ""
    ) -> Iterator[dict[str, Any]]:
        """事件流 + 终态落盘：done 之前一条也不写盘（失败不留痕，与迁移前同口径）。

        消费者断开（GeneratorExit，等价于关页/刷新）是唯一「无人消费也要落盘」的情形：
        置取消位后把内层图排干到停笔点拿 finish（后续轮与工具派发也停在这里），
        落盘的 assistant 行取已交付给用户的 delta 前缀并标 stopped——
        用户重开会话看到的正是他被打断的那一版。

        control 为 None 时自持一个：断开收尾靠的就是「置位后图能停在检查点」，
        没有取消对象就没有停笔点，截断落盘无从谈起（brief Step 3 原码漏了这步，
        Step 1 的断开用例钉的就是自持语义）。

        落盘正文取「已交付给消费者的 delta 前缀」而非 finish 的 reply：langgraph 同步流
        在一个 next() 里跑完整个节点，GeneratorExit 送达时图侧早已产完——用户看到的只有
        已经推出去的那半截，钉死的断开用例（"[moc"）锁的就是交付前缀口径。

        run_id 非空时它就是图线程 id（P4：pending→resume 复用同一个），空串则自造。
        """
        control = control or RunControl()
        thread_id = run_id or new_thread_id()
        # 开卷先于跑图：日志里「有开卷无收卷」正是重启时要找的可续 run
        sink = self._journal_sink(prepared.project_id, thread_id)
        if sink is not None:
            try:
                self.journals.journal_for(prepared.project_id).open_run(
                    thread_id, prepared.session_id, prepared.agent_id,
                    prepared.project_id, "", _now_ms(), request=prepared.message,
                )
            except Exception:
                logger.warning("开卷失败，本轮不记账：run=%s", thread_id, exc_info=True)
                sink = None
        # 编排随智能体走：走它自己包里那套编排层，这里不再按智能体分叉
        events = prepared.orchestration.stream(
            prepared.provider, prepared.tools, prepared.messages,
            control=control, thread_id=thread_id, gate=prepared.gate,
            on_event=sink,
        )
        return self._fold_turn(events, prepared, control, thread_id,
                               saver=self._saver_for(prepared.project_id))

    def _fold_turn(
        self, events: Iterator[dict[str, Any]], prepared: PreparedRun,
        control: RunControl, thread_id: str, entry: PendingEntry | None = None,
        saver: Any | None = None,
    ) -> Iterator[dict[str, Any]]:
        """首回合与续跑共用的一条折叠：collect → 挂起入表 / 终态落盘 → 线程收摊。

        挂起分支 return 在 persist 之前（裁定 8：不落盘），且不发 done——流就在 wait 之后断掉
        （裁定 7）。R8：finish.pending 同时 control.cancelled 时停止优先，落 stopped 截断行。

        `saver` 非空时在本生成器体内部绑定：真正的图装配与执行发生在消费方那个线程
        （SSE 泵线程），把 bind 放在调用方就会在多项目并发时串库。
        """
        if saver is not None:
            bind_saver(saver)
        try:
            yield from self._fold_inner(events, prepared, control, thread_id, entry)
        finally:
            if saver is not None:
                unbind_saver()

    def _fold_inner(
        self, events: Iterator[dict[str, Any]], prepared: PreparedRun,
        control: RunControl, thread_id: str, entry: PendingEntry | None = None,
    ) -> Iterator[dict[str, Any]]:
        # 续跑折叠不是新回合：前一段的过程行与已投递正文要接着算，用户看到的是一条连续回答
        steps: list[dict[str, Any]] = list(entry.steps) if entry is not None else []
        base_prefix = entry.prefix_text if entry is not None else ""
        visible: dict[int, str] = {}
        waiting: list[dict[str, Any]] = []
        outcome: dict[str, Any] | None = None
        try:
            for event in events:
                kind = event["type"]
                if kind == "finish":
                    outcome = event
                    continue
                if kind == "wait":
                    # 授权卡是六键，问答卡是 kind + 三键：形状位跟着一起存，回显时才能分派卡片。
                    # 判别只看载荷自身（与折流同一个 is_ask），服务层不认哪条链路发的。
                    if _is_ask(event):
                        waiting.append({"kind": _ASK, **{k: event[k] for k in _ASK_KEYS}})
                    else:
                        waiting.append({k: event[k] for k in _WAIT_KEYS})
                elif kind == "step":
                    # 归属跟着过程行走：磁盘行与 API 都靠它分栏，_STEP_KEYS 之外只多这个可选键
                    step = {k: event[k] for k in _STEP_KEYS}
                    if event.get("stage"):
                        step["stage"] = str(event["stage"])
                    steps.append(step)
                elif kind == "delta":
                    r = int(event["round"])
                    visible[r] = visible.get(r, "") + str(event["text"])
                yield event
            if outcome is not None and outcome["pending"] and not control.cancelled:
                self._hold(prepared, thread_id, entry, visible, steps, waiting)
                self._close_run(prepared, thread_id, "pending")
                return
            # stream_graph 保证终帧 finish：走到这里 outcome 必非空，无需兜底
            # R8：待批途中按停止——工具轮的 finish.reply 恒为空串（正文只在无工具轮才写），
            # 落它等于把用户已看到的半句抹成一条「已完成的空回答」：改用已投递前缀并标 stopped。
            hung = bool(outcome["pending"])
            reply = (base_prefix + (visible[max(visible)] if visible else "")
                     if hung else str(outcome["reply"]))
            stopped = True if hung else bool(outcome["stopped"])
            disk_steps = _steps_for_disk(outcome, steps)
            self._persist(prepared, reply, disk_steps, stopped, run_id=thread_id)
            self._close_run(prepared, thread_id, "stopped" if stopped else "done")
            # 对外始终无 result：有 traces 时从 disk 剥离；否则沿用收集期的 public steps
            public = (
                _public_steps(disk_steps)
                if any("result" in s for s in disk_steps)
                else steps
            )
            outcome = None               # 已落盘：done 帧后再被 close() 不得二次落盘
            self._release(thread_id, entry, prepared.project_id)
            stored = None
            if (
                self.sessions is not None
                and prepared.project_id
                and prepared.agent_id
                and is_session_id(prepared.session_id)
            ):
                stored = self.sessions.for_agent(
                    prepared.project_id, prepared.agent_id
                ).get(prepared.session_id)
            yield {
                "type": "done",
                "reply": reply,
                "steps": public,
                "session_id": prepared.session_id,
                "title": stored.title if stored is not None else "",
                "stopped": stopped,
            }
        except GeneratorExit:
            control.cancel()
            try:
                for event in events:      # 无人消费也要跑到停笔点，只为拿到 finish
                    if event["type"] == "step":
                        steps.append({k: event[k] for k in _STEP_KEYS})
                    elif event["type"] == "finish":
                        outcome = event
            except Exception:             # 收尾路径的失败绝不能盖掉原始断开
                logger.warning("断开收尾时图未跑完，本次不落截断盘", exc_info=True)
            if outcome is not None:
                # 断开这一路没有 done 帧可带：快照落进磁盘那一行就到此为止（返回值弃掉
                # 是有意的，不是漏接——用户不在，读数只能等他重开会话时从磁盘读）
                self._persist(
                    prepared,
                    base_prefix + (visible[max(visible)] if visible else ""),
                    _steps_for_disk(outcome, steps),
                    stopped=True,
                    run_id=thread_id,
                )
            # 断开 == 停止（第 4 片同语义）：留下的条目一律作废，线程也不再等批准
            self._release(thread_id, entry, prepared.project_id)
            self._close_run(prepared, thread_id, "stopped")
            raise
        except Exception:
            # 图跑挂（provider 故障、事件缺键）：条目和检查点线程都不留。
            # 挂起过的 run 若留着条目，里面那把决策已进 consumed，用户再点续跑就是永久 400。
            self._release(thread_id, entry, prepared.project_id)
            self._close_run(prepared, thread_id, "failed")
            raise

    def _close_run(self, prepared: PreparedRun, run_id: str, status: str) -> None:
        """收卷：把这条 run 标记成终态（done/stopped/pending/failed）。

        收卷失败只留日志：run 停在 running 只会让启动时多试一次续跑，
        而续跑拿到不存在的检查点会直接判 abandoned，不会产生错的用户可见结果。
        """
        if self.journals is None or not prepared.project_id or not run_id:
            return
        try:
            self.journals.journal_for(prepared.project_id).close_run(
                run_id, status, _now_ms())
        except Exception:
            logger.warning("运行日志收卷失败：run=%s status=%s", run_id, status, exc_info=True)

    def _hold(self, prepared: PreparedRun, thread_id: str,
              entry: PendingEntry | None, visible: dict[int, str],
              steps: list[dict[str, Any]], waiting: list[dict[str, Any]]) -> None:
        """挂起入表：首挂开条目，续跑又撞卡就原地更新（队列按 call_id 去重）。"""
        # 续跑又撞卡：前缀 = 上一段已投递 + 本段新投递（上一段那份就在条目里）
        prefix = ((entry.prefix_text if entry is not None else "")
                  + (visible[max(visible)] if visible else ""))
        if entry is not None:
            self.pending.update_hold(entry, prefix=prefix, steps=steps, waiting=waiting)
            return
        self.pending.open(PendingEntry(
            run_id=thread_id, thread_id=thread_id, prepared=prepared,
            perm_mode=prepared.perm_mode, project_id=prepared.project_id,
            project_dir=prepared.project_dir, session_key=prepared.key,
            session_id=prepared.session_id, agent_id=prepared.agent_id,
            prefix_text=prefix, steps=list(steps), queue=list(waiting)))

    def _release(self, thread_id: str, entry: PendingEntry | None,
                 project_id: str = "") -> None:
        """终态收摊：条目摘除 + 检查点线程删除。带 checkpointer 后不删就是每轮泄漏一条线程。

        删检查点要打在**该项目的库**上：`drop_thread` 认线程局部绑定，而收摊可能发生在
        绑定之外（停止、删会话级联），所以这里显式传 saver。
        """
        if entry is not None:
            self.pending.take(entry.run_id)
        saver = self._saver_for(project_id or (entry.project_id if entry else ""))
        if saver is not None:
            saver.delete_thread(thread_id)
        else:
            drop_thread(thread_id)

    def resume_stream(self, run_id: str,
                      control: RunControl | None = None) -> tuple[str, Iterator[dict[str, Any]]]:
        """从 gate 的中断处续跑一条已登记的待批。

        守门全部留在 HTTP 空间（第 4 片「守门同步跑」同口径）：PendingGoneError /
        ProjectConfigError / ResumeNotReadyError 都在返回迭代器之前抛出，路由据此回 404/400。
        判定按条目创建时那一档（prepared.gate 是锁档的对象），不读请求当下的字段值。
        messages 在这里只是占位：resume 投的是 Command，图从检查点续，不再吃新输入。
        """
        entry = self.pending.peek(run_id)
        if entry is None:
            raise PendingGoneError(PENDING_GONE_DETAIL)
        self._guard_project(entry.project_id)        # 同函数、同 detail：挂起期间目录可能被删
        self.pending.peek_resume(run_id)   # 只守卫：无决策可喂 → ResumeNotReadyError（R6），不烧决策
        prepared = entry.prepared
        control = control or RunControl()

        def events() -> Iterator[dict[str, Any]]:
            # 决策要在续跑真开跑时才落 consumed：请求死在首帧之前的话，提前烧掉会让下一条
            # 决策喂进上一条的中断位——langgraph 的续跑值按位置匹配（实测），错一位就串味。
            taken = self.pending.take_resume(run_id)
            # 续跑段接着写同一条 run 的日志：seq 在同一 run 内继续递增，前端回放是一条连续的
            sink = self._journal_sink(prepared.project_id, entry.thread_id)
            yield from prepared.orchestration.stream(
                prepared.provider, prepared.tools, prepared.messages,
                control=control, thread_id=entry.thread_id, gate=prepared.gate,
                # answers 只对问答卡有用；授权路径拿着它无影响（gate 只读 decision/remember）
                resume={"decision": taken["decision"], "remember": taken["remember"],
                        "answers": taken.get("answers") or {}},
                on_event=sink,
            )

        return prepared.session_id, self._fold_turn(
            events(), prepared, control, entry.thread_id, entry,
            saver=self._saver_for(prepared.project_id))

    def approve(self, run_id: str, call_id: str, decision: str, remember: bool) -> None:
        """只登记决策：续跑由 resume_stream 触发（批准与续跑分开，双弹层与重复提交才好收敛）。"""
        self.pending.answer(run_id, call_id, decision, remember)

    def answer(self, run_id: str, call_id: str, answers: dict[str, str]) -> None:
        """问答卡的作答：与 approve 同路——只登记，续跑仍由 resume_stream 触发。"""
        self.pending.answer_text(run_id, call_id, answers)

    def rebuild_pending(self, run_id: str, prepared: PreparedRun, prefix: str,
                        waiting: list[dict[str, Any]] | None = None) -> bool:
        """启动重建：把一个仍挂在检查点里的人批 run 补回待批表。

        条目形状与挂起时 `_hold` 造的一致（run_id 与 thread_id 同值），所以续跑走的还是
        同一条 `resume_stream`，不需要第二套恢复路径。已存在则跳过，不覆盖进程内新条目。

        `waiting` 必须从检查点的中断载荷恢复：队列空则 `resume_stream` 判成
        「无决策可喂」，那张卡永远答不了。形状与 `_fold_turn` 收集时同款——问答卡带
        `kind`，授权卡是六键。
        """
        if self.pending.peek(run_id) is not None:
            return False
        queue: list[dict[str, Any]] = []
        for payload in waiting or []:
            if _is_ask(payload):
                queue.append({"kind": _ASK, **{k: payload[k] for k in _ASK_KEYS}})
            else:
                queue.append({k: payload[k] for k in _WAIT_KEYS})
        return bool(self.pending.rebuild([PendingEntry(
            run_id=run_id, thread_id=run_id, prepared=prepared,
            perm_mode=prepared.perm_mode, project_id=prepared.project_id,
            project_dir=prepared.project_dir, session_key=prepared.key,
            session_id=prepared.session_id, agent_id=prepared.agent_id,
            prefix_text=prefix, steps=[], queue=queue,
        )]))

    def cancel_pending(self, run_id: str) -> bool:
        """待批期间的停止（裁定 10 第二条）：原子摘除 → 以已投递前缀落 stopped 行 → 线程收摊。

        这是本片唯一一次在收尾之前落盘，与第 4 片的断开落盘同语义；摘除后 resume 必 404。
        """
        entry = self.pending.take(run_id)
        if entry is None:
            return False
        # 同断开分支：这条路径没有 done 帧，快照只进磁盘那一行（返回值弃掉是有意的）
        self._persist(entry.prepared, entry.prefix_text, entry.steps, True,
                      run_id=entry.thread_id)
        self._release(entry.thread_id, None, entry.project_id)
        self._close_run(entry.prepared, entry.thread_id, "stopped")
        return True

    def pending_view_for(self, agent_id: str, project_id: str) -> list[PendingEntry]:
        # UI 只按「智能体 × 项目」取数（R14）：挂起会话没落盘，按会话查在刷新后必然查空
        return self.pending.view_for(agent_id, project_id)

    def drop_session(self, session_id: str) -> None:
        """删会话级联：先 flush 未处理 auto_memory，再清 pending / 检查点线程。"""
        if self.personal is not None:
            try:
                self.personal.flush_session(session_id)
            except Exception:
                logger.exception(
                    "auto_memory flush on drop_session failed; soft-skip",
                )
        for entry in self.pending.drop_session(session_id):
            self._release(entry.thread_id, None, entry.project_id)

    def send(
        self, session_id: str, message: str, agent_id: str, project_id: str = "",
        perm_mode: str = DEFAULT_PERM_MODE,
    ) -> dict[str, Any]:
        """一次性折返壳：prepare + 事件流折回迁移前的响应形状。

        留着它的两个理由：既有 22 处 `svc.send(` 用例是真实链路的回归锁；`trace`/`model`
        两字段只在服务层存活（SSE 协议不带它们，spec 偏离登记 3）。
        """
        prepared = self.prepare(session_id, message, agent_id, project_id, perm_mode)
        reply = ""
        sid = prepared.session_id
        title = ""
        steps: list[dict[str, Any]] = []
        drafts: list[dict[str, Any]] = []
        for event in self.stream_turn(prepared):
            kind = event["type"]
            if kind == "step":
                steps.append({k: event[k] for k in _STEP_KEYS})
            elif kind == "draft":
                drafts.append(event["draft"])
            elif kind == "done":
                reply = event["reply"]
                sid = event["session_id"]
                title = event["title"]
        # trace 与迁移前逐字同序：services/context/agents/adapters → tool:* → memory → storage
        # 第三项随层改名：编排已归属各自的智能体，不再是与智能体并列的一层
        trace = ["services", "context", "agents", "adapters"]
        trace += [f"tool:{s['tool']}" for s in steps]
        trace += ["memory", "storage"]
        return {
            "reply": reply,
            "trace": trace,
            "model": prepared.provider.model_ref,
            "drafts": drafts,
            "steps": steps,
            "session_id": sid,
            "title": title,
        }


def _to_langchain_messages(messages: list[dict[str, str]]) -> list:
    result = []
    for m in messages:
        role = m.get("role", "")
        content = m.get("content", "")
        if role == "system":
            result.append(SystemMessage(content=content))
        elif role == "user":
            result.append(HumanMessage(content=content))
        elif role == "assistant":
            result.append(AIMessage(content=content))
    return result
