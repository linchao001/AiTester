import type { ChatStep, JournalEvent, KbDraft, StreamEvent } from "../../api/client";

/** done 事件的类型别名：finalize 只吃终态，签名写死比 Extract 更好读。 */
export type DoneEvent = Extract<StreamEvent, { type: "done" }>;

/** 一轮 agent 输出的 live 累积。toolCalled 由该轮的 call 事件置真，
 *  它是「这一轮不是最终答复」的唯一判据（中间轮文本靠它折进过程块）。 */
export interface LiveRound { round: number; text: string; toolCalled: boolean }

/** 已宣告但结果未回的调用：过程块里的 ⏳ 行。 */
export interface PendingCall { key: string; tool: string; round: number; detail: string }

/** 一条投过等待卡（授权 / 问答）的挂起：live 气泡只靠它判「挂起」，
 *  卡片正文由 pending 表那份渲染（R12）——两处各存一份就是两套真相。 */
export interface WaitCard { callId: string; kind: "auth" | "ask" }

/** 无子图的单图路径归到空串组：行为与加 stage 之前逐字一致。 */
export const NO_STAGE = "";

export interface StreamingState {
  runId: string;
  sessionId: string;
  title: string;
  rounds: LiveRound[];
  pending: PendingCall[];
  steps: ChatStep[];
  drafts: KbDraft[];
  waits: WaitCard[];
  stopped: boolean;
  terminal: boolean;     // done/error 已收到：之后的事件一律忽略（终态恒为一条）
  done: DoneEvent | null; // 终态事件本身随状态走——页面不得另设闭包局部变量接终态（TS 对闭包内赋值的收窄不可靠）
  fail: string;          // error 事件的 detail；HTTP 层失败由调用方自己写进界面，不进这里
  /** 出现过的子图，按首次出现顺序；单图路径只有一个 NO_STAGE 或空。 */
  stages: string[];
}

export function newStreamState(): StreamingState {
  return { runId: "", sessionId: "", title: "", rounds: [], pending: [], steps: [],
    drafts: [], waits: [], stopped: false, terminal: false, done: null, fail: "",
    stages: [] };
}

const callKey = (round: number, tool: string) => `${round}::${tool}`;

/** 记一次子图出现；空串不记账，单图路径的 stages 因此恒为空。 */
function withStage(stages: string[], stage: string | undefined): string[] {
  if (!stage || stages.includes(stage)) return stages;
  return [...stages, stage];
}

/** 逐事件折叠，返回新对象（React state 直用；同 key 重复调用按 FIFO 摘第一个，
 *  ToolNode 回 ToolMessage 的顺序与 tool_calls 一致，故同名同轮也不会错配）。 */
export function applyEvent(state: StreamingState, ev: StreamEvent): StreamingState {
  if (state.terminal) return state;
  switch (ev.type) {
    case "start":
      return { ...state, runId: ev.run_id, sessionId: ev.session_id || state.sessionId };
    case "delta": {
      const at = state.rounds.findIndex((r) => r.round === ev.round);
      const rounds = at < 0
        ? [...state.rounds, { round: ev.round, text: ev.text, toolCalled: false }]
        : state.rounds.map((r, i) => (i === at ? { ...r, text: r.text + ev.text } : r));
      return { ...state, rounds, stages: withStage(state.stages, ev.stage) };
    }
    case "call": {
      const key = callKey(ev.round, ev.tool);
      return {
        ...state,
        rounds: state.rounds.map((r) => (r.round === ev.round ? { ...r, toolCalled: true } : r)),
        pending: [...state.pending, { key, tool: ev.tool, round: ev.round, detail: ev.detail }],
        stages: withStage(state.stages, ev.stage),
      };
    }
    case "step": {
      const key = callKey(ev.round, ev.tool);
      const at = state.pending.findIndex((p) => p.key === key);
      return {
        ...state,
        pending: at < 0 ? state.pending : state.pending.filter((_, i) => i !== at),
        steps: [...state.steps, { tool: ev.tool, ok: ev.ok, round: ev.round,
                                  detail: ev.detail, ...(ev.stage ? { stage: ev.stage } : {}) }],
        stages: withStage(state.stages, ev.stage),
      };
    }
    case "draft":
      return { ...state, drafts: [...state.drafts, ev.draft],
        stages: withStage(state.stages, ev.stage) };
    case "wait": {
      // 幂等（spec 测试 7）：同一 call_id 的 wait 重发不得复制卡片，也不得把已投的挪位
      if (state.waits.some((w) => w.callId === ev.call_id)) return state;
      // 两种形状只记判别位：卡片内容归 pending 表，这里多存一份只会与它跑偏
      return { ...state, waits: [...state.waits, { callId: ev.call_id, kind: ev.kind ?? "auth" }],
        stages: withStage(state.stages, ev.stage) };
    }
    case "done":
      return { ...state, terminal: true, done: ev, stopped: ev.stopped,
        sessionId: ev.session_id || state.sessionId, title: ev.title || state.title };
    case "error":
      return { ...state, terminal: true, fail: ev.detail };   // detail 随状态回给调用方，界面按失败撤气泡
  }
}

/** 把一个子图分组内的事件还原成 StreamEvent 再喂同一个 reducer。
 *
 *  历史回放与实时流共用这份折叠：日志行就是事件体，`seq` 由后端保证单调，
 *  所以回放不需要第二套语义，也不需要重算轮次。
 */
export function applyJournal(events: JournalEvent[], sessionId = ""): StreamingState {
  let state: StreamingState = { ...newStreamState(), sessionId };
  for (const row of [...events].sort((a, b) => a.seq - b.seq)) {
    const payload = { ...row.payload } as Record<string, unknown>;
    if (row.stage && payload.stage === undefined) payload.stage = row.stage;
    state = applyEvent(state, { ...payload, type: row.type } as StreamEvent);
  }
  return state;
}

/** 按子图分组的过程行：单图路径唯一一组（NO_STAGE），UI 不必分支。 */
export function groupStepsByStage(state: StreamingState): Array<{ stage: string; steps: ChatStep[] }> {
  const order = state.stages.length ? state.stages : [NO_STAGE];
  return order.map((stage) => ({
    stage,
    steps: state.steps.filter((s) => (s.stage ?? NO_STAGE) === stage),
  }));
}

/** 过程行排序：先按子图出现顺序，组内按 round。
 *
 *  `stages` 为空（单图路径）时，rank 恒为 0，排序退化成纯 round——与加 stage 之前一致。
 *  这是必需的：round 由各子图独立计数，跨子图会撞号（clarify 与 converse 都从 1 开始）。
 */
function byStageThenRound(stages: string[]) {
  const rank = (stage: string | undefined) => {
    const at = stages.indexOf(stage ?? NO_STAGE);
    return at < 0 ? stages.length : at;
  };
  return (a: ChatStep, b: ChatStep) =>
    rank(a.stage) - rank(b.stage) || a.round - b.round;
}

export interface FinalizedTurn {
  content: string;
  steps: ChatStep[];
  drafts: KbDraft[];
  sessionId: string;
  title: string;
  stopped: boolean;
}

/** 终态折叠：正文只认服务端 done.reply（与落盘逐字相同），live 文本一律不作为 content。 */
export function finalize(state: StreamingState, done: DoneEvent): FinalizedTurn {
  // 中间轮正文只在界面上活一次：折成 📝 行进过程块。不折进 content——进了就污染复制件，
  // 也会被喂进下一轮 prompt（spec 裁定 4）；落盘行里始终只有 done.reply。
  const notes: ChatStep[] = state.rounds
    .filter((r) => r.toolCalled && r.text)
    .map((r) => ({ tool: "📝", ok: true, round: r.round, detail: r.text }));
  // done.steps 的前缀是前段携带（续跑不重发那些 step 帧），本段的帧才在 state.steps 里。
  // 本段一帧不漏时 carried 就是前段全集；坏帧容错丢过一帧只会让归属错位一格，行数不变。
  // 排序口径：先按子图出现顺序（stages），组内仍按 round。
  // 跨子图时 round 是各子图独立计数的（clarify 与 converse 会撞号），单靠 round 排序会串组；
  // 单图路径 stages 为空，排序退化成「只按 round」，与加 stage 之前逐字一致。
  const carried = done.steps.slice(0, Math.max(0, done.steps.length - state.steps.length));
  const merged = [...carried, ...[...state.steps, ...notes].sort(byStageThenRound(state.stages))];
  // 残留 pending 是「宣告了但没跑完」的调用：渲染成 ✓/✗ 都是假话，且 done.steps 才是落盘口径，
  // 故随 live 状态一起丢弃（重开会话看到的过程块与这里落库的那份一致）。
  return {
    content: done.reply,
    steps: merged,
    drafts: state.drafts,
    sessionId: done.session_id || state.sessionId,
    title: done.title || state.title,
    stopped: done.stopped,
  };
}

/** 当前该显示的正文：最后一个有文本的轮次。 */
export function liveText(state: StreamingState | null): string {
  if (!state) return "";
  for (let i = state.rounds.length - 1; i >= 0; i -= 1) {
    if (state.rounds[i].text) return state.rounds[i].text;
  }
  return "";
}

/** 三点占位的判据：连接活着、模型还没开口、也还没有任何过程行。 */
export function isWaiting(state: StreamingState | null): boolean {
  if (!state) return true;
  return !state.terminal && state.rounds.length === 0 && state.pending.length === 0
    && state.steps.length === 0 && state.waits.length === 0;
}

/** 挂起判据：流断了、没有终态、但投过等待卡（授权 / 问答）——这是「等你答」，不是「连接坏了」。
 *  后端挂起时不发 done（裁定 7），所以 terminal 恒假；决策真相反而在 pending 表那侧。 */
export function held(state: StreamingState): boolean {
  return !state.terminal && state.waits.length > 0;
}
