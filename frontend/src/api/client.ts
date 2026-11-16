export interface HealthResponse {
  ok: boolean;
  service: string;
  llm_provider: string;
}

export interface ModelInfo {
  id: string;
  enabled: boolean;
  max_output: number;
  context: number;
  name?: string;
  caps?: string[];
  note?: string;
  recommended?: boolean;
}

export interface ProviderUrlOption {
  label: string;
  value: string;
}

export interface ProviderInfo {
  id: string;
  name: string;
  base_url: string;
  has_key: boolean;
  key_masked: string;
  models: ModelInfo[];
  proto?: string;
  key_prefix?: string;
  freeze_url?: boolean;
  base_options?: ProviderUrlOption[];
}

export interface ModelsResponse {
  default_uid: string;
  providers: ProviderInfo[];
}

export interface ProviderTestResponse {
  ok: boolean;
  latency_ms?: number | null;
  reason?: string | null;
}

export interface ToolInfo {
  id: string;
  group: string;
  icon: string;
  label: string;
  os: string;
  desc: string;
  enabled: boolean;
  available: boolean;
  unavailable_reason: string | null;
  carried_by: string[];
}

export interface AgentInfo {
  id: string;
  icon: string;
  name: string;
  desc: string;
  prompt: string;
  default_uid: string;
  effective_uid: string;
  tool_ids: string[];
}

export interface CapabilityResponse {
  tools: ToolInfo[];
  agents: AgentInfo[];
}

/** 带 HTTP 状态码与解析后响应体的 API 错误（Error 子类，旧 catch 路径兼容）。 */
export class ApiError extends Error {
  status: number;
  data: unknown;
  constructor(message: string, status: number, data: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
  }
}

async function apiFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, init);
  if (!resp.ok) {
    let detail = `请求失败: HTTP ${resp.status}`;
    let body: unknown = null;
    try {
      const parsed = (await resp.json()) as { detail?: unknown };
      body = parsed;
      if (typeof parsed.detail === "string") detail = parsed.detail;
    } catch {
      // 响应体不是 JSON 时保留默认错误文案，body 为 null
    }
    throw new ApiError(detail, resp.status, body);
  }
  // 204 无响应体（DELETE /api/projects/{id}）：先短路，否则 resp.json() 抛「Unexpected end of JSON input」
  if (resp.status === 204) return null as T;
  return (await resp.json()) as T;
}

const JSON_HEADERS = { "Content-Type": "application/json" };

export function getHealth(): Promise<HealthResponse> {
  return apiFetch<HealthResponse>("/api/health");
}

export function getModels(): Promise<ModelsResponse> {
  return apiFetch<ModelsResponse>("/api/models");
}

export function putApiKey(providerId: string, apiKey: string): Promise<ModelsResponse> {
  return apiFetch<ModelsResponse>(`/api/models/providers/${providerId}/key`, {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify({ api_key: apiKey }),
  });
}

export function testProvider(providerId: string, apiKeyDraft: string): Promise<ProviderTestResponse> {
  return apiFetch<ProviderTestResponse>(`/api/models/providers/${providerId}/test`, {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ api_key: apiKeyDraft }),
  });
}

export function putModelEnabled(
  providerId: string,
  modelId: string,
  enabled: boolean,
): Promise<ModelsResponse> {
  return apiFetch<ModelsResponse>(
    `/api/models/providers/${providerId}/models/${modelId}/enabled`,
    {
      method: "PUT",
      headers: JSON_HEADERS,
      body: JSON.stringify({ enabled }),
    },
  );
}

export function putDefault(uid: string): Promise<ModelsResponse> {
  return apiFetch<ModelsResponse>("/api/models/default", {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify({ uid }),
  });
}

export function getCapabilities(): Promise<CapabilityResponse> {
  return apiFetch<CapabilityResponse>("/api/capabilities");
}

export function putAgentDefaultModel(
  agentId: string,
  uid: string,
): Promise<CapabilityResponse> {
  return apiFetch<CapabilityResponse>(`/api/capabilities/agents/${agentId}/default-model`, {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify({ uid }),
  });
}

export function putAgentTools(
  agentId: string,
  toolIds: string[],
): Promise<CapabilityResponse> {
  return apiFetch<CapabilityResponse>(`/api/capabilities/agents/${agentId}/tools`, {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify({ tool_ids: toolIds }),
  });
}

export function putToolEnabled(
  toolId: string,
  enabled: boolean,
): Promise<CapabilityResponse> {
  return apiFetch<CapabilityResponse>(`/api/capabilities/tools/${toolId}/enabled`, {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify({ enabled }),
  });
}

/** /api/kb/* 统一响应壳（后端 KbResponse：answer 多为文本，metadata 形状随 job 而定）。 */
export interface KbResponse {
  success: boolean;
  answer: unknown;
  metadata: Record<string, unknown>;
}

export function getKbStatus(): Promise<KbResponse> {
  return apiFetch<KbResponse>("/api/kb/status");
}

export function getKbBases(): Promise<KbResponse> {
  return apiFetch<KbResponse>("/api/kb/bases");
}

export function kbSearch(query: string, limit: number, bucket: string): Promise<KbResponse> {
  return apiFetch<KbResponse>("/api/kb/search", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ query, limit, bucket }),
  });
}

export function kbSave(title: string, content: string, bucket: string, projectId: string): Promise<KbResponse> {
  return apiFetch<KbResponse>("/api/kb/save", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ title, content, bucket, project_id: projectId }),
  });
}

/** 草案确认后真正落盘：硬删/正文替换/删元数据字段（后端护栏复验，path 可带 knowledge/ 或 .AiTester/knowledge/）。 */
export function kbDeleteFile(path: string, projectId: string): Promise<KbResponse> {
  return apiFetch<KbResponse>("/api/kb/delete", {
    method: "POST", headers: JSON_HEADERS,
    body: JSON.stringify({ path, project_id: projectId }),
  });
}
export function kbEditFile(
  path: string, old: string, newVal: string, projectId: string,
): Promise<KbResponse> {
  return apiFetch<KbResponse>("/api/kb/edit", {
    method: "POST", headers: JSON_HEADERS,
    body: JSON.stringify({ path, old, new: newVal, project_id: projectId }),
  });
}
export function kbFrontmatterDelete(
  path: string, keys: string[], projectId: string,
): Promise<KbResponse> {
  return apiFetch<KbResponse>("/api/kb/frontmatter_delete", {
    method: "POST", headers: JSON_HEADERS,
    body: JSON.stringify({ path, keys, project_id: projectId }),
  });
}

/** 索引同步 / 全量重建：只动派生检索索引，不动知识库正文。 */
export interface KbIndexCounts {
  added: number;
  modified: number;
  deleted: number;
}
export interface KbIndexResult {
  project_id: string;
  counts: KbIndexCounts;
  elapsed_ms: number;
  success: boolean;
  cleared?: boolean;
  error?: string | null;
}
export interface KbIndexResponse {
  success: boolean;
  results: KbIndexResult[];
  total_elapsed_ms: number;
}

export function kbIndexSync(projectId: string): Promise<KbIndexResponse> {
  const q = new URLSearchParams({ project_id: projectId });
  return apiFetch<KbIndexResponse>(`/api/kb/index/sync?${q}`, { method: "POST" });
}

export function kbIndexRebuild(projectId: string): Promise<KbIndexResponse> {
  const q = new URLSearchParams({ project_id: projectId });
  return apiFetch<KbIndexResponse>(`/api/kb/index/rebuild?${q}`, { method: "POST" });
}

export interface KbBrowseItem { name: string; rel: string; dir: boolean; size: number; mtime: number }
export interface KbTreeResponse { root: string; rel: string; items: KbBrowseItem[] }
export interface KbFileResponse { rel: string; name: string; ext: string; content: string; size: number; mtime: number; editable: boolean }
export interface KbSearchHit { name: string; rel: string; dir: boolean; size: number; mtime: number }
export interface KbSearchResponse { root: string; total: number; truncated: boolean; hits: KbSearchHit[] }
export interface KbScanDoc { rel: string; name: string; size: number; mtime: number; fm: Record<string, string> | null }
export interface KbScanResponse { root: string; scanned: number; truncated: boolean; docs: KbScanDoc[] }
export interface KbWriteResponse { rel: string; size: number; mtime: number }

/** 知识库浏览：根随项目走（{project.dir}/.AiTester/knowledge），必须带 project_id。 */
const browseApi = (sub: string, params: Record<string, string | number>) =>
  `/api/kb/browse/${sub}?${new URLSearchParams(
    Object.entries(params).map(([k, v]) => [k, String(v)])).toString()}`;

export function kbTree(projectId: string, path: string): Promise<KbTreeResponse> {
  return apiFetch<KbTreeResponse>(browseApi("tree", { project_id: projectId, path }));
}
export function kbReadFile(projectId: string, path: string): Promise<KbFileResponse> {
  return apiFetch<KbFileResponse>(browseApi("file", { project_id: projectId, path }));
}
export function kbSearchFiles(projectId: string, q: string, limit = 120): Promise<KbSearchResponse> {
  return apiFetch<KbSearchResponse>(browseApi("search", { project_id: projectId, q, limit }));
}
export function kbScanFiles(
  projectId: string, path: string, limit = 800, md = true,
): Promise<KbScanResponse> {
  return apiFetch<KbScanResponse>(browseApi("scan", {
    project_id: projectId, path, limit, md: md ? "1" : "0",
  }));
}
export function kbPutFile(
  projectId: string, path: string, content: string, mtime: number,
): Promise<KbWriteResponse> {
  return apiFetch<KbWriteResponse>(browseApi("file", { project_id: projectId, path, mtime }), {
    method: "PUT", headers: JSON_HEADERS, body: JSON.stringify({ content }) });
}
export function kbPostFile(
  projectId: string, path: string, content: string,
): Promise<KbWriteResponse> {
  return apiFetch<KbWriteResponse>(browseApi("file", { project_id: projectId, path }), {
    method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ content }) });
}

export interface WsItem { name: string; rel: string; dir: boolean; size: number; mtime: number }
export interface WsTreeResponse { rel: string; items: WsItem[] }
export interface WsFileResponse { rel: string; name: string; ext: string; content: string; size: number; mtime: number; editable: boolean }
export interface WsWriteResponse { rel: string; size: number; mtime: number }

/** 项目工作区接口：形状与 KB browse 同款不同源——不复用 Kb* 类型，将来各自漂移不互累。 */
const wsApi = (pid: string, sub: string, params: Record<string, string | number>) =>
  `/api/projects/${pid}/browse/${sub}?${new URLSearchParams(
    Object.entries(params).map(([k, v]) => [k, String(v)])).toString()}`;

export function wsTree(pid: string, path: string): Promise<WsTreeResponse> {
  return apiFetch<WsTreeResponse>(wsApi(pid, "tree", { path }));
}
export function wsReadFile(pid: string, path: string): Promise<WsFileResponse> {
  return apiFetch<WsFileResponse>(wsApi(pid, "file", { path }));
}
export function wsPutFile(pid: string, path: string, content: string, mtime: number): Promise<WsWriteResponse> {
  return apiFetch<WsWriteResponse>(wsApi(pid, "file", { path, mtime }), {
    method: "PUT", headers: JSON_HEADERS, body: JSON.stringify({ content }) });
}

/** 助手草案（写入/维护统一卡片）：kind 判别确认后走哪个端点。
 *  save → /api/kb/save；delete → /api/kb/delete；edit → /api/kb/edit；frontmatter → /api/kb/frontmatter_delete。 */
export interface KbDraft {
  kind: "save" | "delete" | "edit" | "frontmatter";
  title: string;
  content: string;
  bucket: string;
  summary: string;
  op: "create" | "modify";
  /** save：展示用预期相对路径；delete/edit/frontmatter：目标文件相对路径（knowledge/... 或 .AiTester/knowledge/...）。 */
  path: string;
  abs_display: string;
  base: string | null;
  mtime: number;
  /** frontmatter：待删字段；edit：old/new 预览。其余为空。 */
  keys: string[];
  old: string;
  new: string;
}

export interface ChatStep {
  tool: string;
  ok: boolean;
  round: number;
  detail: string;
  /** 哪个子图干的；单图路径没有这个键（后端只在宿主路径才加） */
  stage?: string;
}

/** 一次 run 的元信息：会话里每次回答一行。 */
export interface RunInfo {
  run_id: string;
  agent_id: string;
  stage: string;
  status: string;
  started_at: number;
  ended_at: number | null;
}

/** 运行日志里的一行：实时 SSE 与历史回放吃同一套事件词，前端只写一个 reducer。 */
export interface JournalEvent {
  seq: number;
  stage: string;
  type: string;
  payload: Record<string, unknown>;
}

/** 三档权限（第 5 片）：id 与后端 auth_rules 的三个常量逐字同值，前端不做第二套命名。 */
export type PermMode = "free" | "boundary" | "strict";
export type AuthDecision = "approve" | "reject";

/** 问答卡里的一道题：`id` 是作答键，`default` 是用户跳过时直接写进正文的表述。 */
export interface AskQuestion {
  id: string;
  question: string;
  default: string;
}

/** 一条 SSE 帧的落地形态：`event:` 名进 type，`data:` 的单行 JSON 摊平进来（与 router `_frame` 一一对应）。 */
type Frame<T extends string, P> = { type: T } & P;
export type StreamEvent =
  | Frame<"start", { run_id: string; session_id: string }>
  | Frame<"delta", { round: number; text: string; stage?: string }>
  | Frame<"call", { tool: string; round: number; detail: string; stage?: string }>
  | Frame<"step", { tool: string; ok: boolean; round: number; detail: string; stage?: string }>
  | Frame<"draft", { draft: KbDraft; stage?: string }>
  // wait 两种形状共用一条通道与一条续跑路径，前端按 kind 分派卡片：
  // 六键授权卡不带 kind（既有消费侧零改动），问答卡带 kind="ask" 与整组问题。
  | Frame<"wait", { kind?: undefined; call_id: string; tool: string; action: string;
                    target: string; command: string; cwd: string; run_id: string;
                    stage?: string }>
  | Frame<"wait", { kind: "ask"; call_id: string; title: string;
                    questions: AskQuestion[]; run_id: string; stage?: string }>
  | Frame<"done", { reply: string; steps: ChatStep[]; session_id: string; title: string; stopped: boolean }>
  | Frame<"error", { detail: string }>;

export interface StreamBody {
  session_id: string;
  message: string;
  agent_id: string;
  project_id: string;
  /** 缺省即 `free`：/kb 助手与旧客户端不发这个字段，后端也不报错（默认档零行为是红线）。 */
  perm_mode?: PermMode;
}

const STREAM_EVENTS = new Set(["start", "delta", "call", "step", "draft", "wait", "done", "error"]);

/** POST + 流解析：EventSource 不能带 JSON body，WebSocket 又是多余的语义，故 fetch + getReader 手解。
 *  守门未过时后端回普通 JSON（400/404/502），照 apiFetch 口径抛 ApiError；守门过后才有事件。
 *  send 与 resume 共用这一段：两条流的帧格式、坏帧容错与断开语义完全同形，抄两份必漂。 */
async function postSse(url: string, body: object, onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal): Promise<void> {
  const resp = await fetch(url, {
    method: "POST", headers: JSON_HEADERS, body: JSON.stringify(body), signal });
  if (!resp.ok) {
    let detail = `请求失败: HTTP ${resp.status}`;
    let data: unknown = null;
    try {
      const parsed = (await resp.json()) as { detail?: unknown };
      data = parsed;
      if (typeof parsed.detail === "string") detail = parsed.detail;
    } catch {
      // 响应体不是 JSON 时保留默认错误文案
    }
    throw new ApiError(detail, resp.status, data);
  }
  if (!resp.body) throw new ApiError("浏览器未提供响应流，无法接收流式回复", resp.status, null);

  const feed = (frame: string) => {
    let name = "";
    let data = "";
    for (const line of frame.split("\n")) {
      if (line.startsWith("event:")) name = line.slice(6).trim();
      else if (line.startsWith("data:")) data = line.slice(5).trim();
    }
    if (!STREAM_EVENTS.has(name)) return;   // 未知事件静默忽略（spec 事件表：前端只认这 9 类）
    let payload: object;
    try {
      payload = JSON.parse(data) as object;
    } catch {
      return;                               // 坏帧丢一条，不砸整条流（与后端草案逐条容错同口径）
    }
    onEvent({ ...payload, type: name } as StreamEvent);
  };

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let sep = buf.indexOf("\n\n");
    while (sep >= 0) {
      feed(buf.slice(0, sep));
      buf = buf.slice(sep + 2);
      sep = buf.indexOf("\n\n");
    }
  }
  buf += decoder.decode();          // 尾包 flush：最后一帧可能不带终止空行
  if (buf.trim()) feed(buf);
}

export function chatSendStream(
  body: StreamBody,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return postSse("/api/chat/send/stream", body, onEvent, signal);
}

/** 批准后的续跑：帧序与首回合同形（start / delta / call / step / wait / done / error），
 *  run_id 沿用挂起那一条，所以停止钮打的也是同一个 id（P4）。 */
export function chatResumeStream(
  runId: string,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return postSse("/api/chat/resume/stream", { run_id: runId }, onEvent, signal);
}

/** 服务端真停：置取消位。404「这条回答已经结束」是正常竞态，调用方按竞态处理。 */
export function chatStop(runId: string): Promise<{ ok: boolean }> {
  return apiFetch<{ ok: boolean }>("/api/chat/stop", {
    method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ run_id: runId }) });
}

/** 授权卡的载荷：六键全必填（wait 事件原样透传；卡片标题位取 action，命令全文取 command）。 */
export interface PendingAuthCall {
  kind: "auth";
  call_id: string;
  tool: string;
  action: string;      // 中文动作短语，卡片标题位（R11：不走 DETAIL_MAX 截断）
  target: string;      // 写盘目标路径 / 命令的工作目录，读类调用为空串
  command: string;     // 命令全文，非命令类为空串
  cwd: string;
}

/** 问答卡的载荷（kind="ask"）：澄清子图把拿不准的问题整组报给用户裁决。 */
export interface PendingAskCall {
  kind: "ask";
  call_id: string;
  title: string;          // 这组问题的总标题（如「这份需求的验收口径」）
  questions: AskQuestion[];   // 逐题作答，至少一道（后端校验）
}

/** 等待卡载荷：按 kind 判别整卡形状——两种卡共用一条 wait 通道、一条续跑路径。 */
export type PendingCallInfo = PendingAuthCall | PendingAskCall;

/** 已答项：授权卡是批准/拒绝，问答卡恒为 "answer"（与后端 gate.ANSWER 同字面）。 */
export type PendingDecidedCall =
  | (PendingAuthCall & { decision: AuthDecision })
  | (PendingAskCall & { decision: "answer" });

export interface PendingRunInfo {
  run_id: string;
  session_id: string;   // 待批停止后这条会话第一次落盘：前端按它决定要不要重开正文（R14）
  perm_mode: string;    // 挂起时锁的那一档，只用于展示，不受用户事后切档影响
  prefix: string;       // 已投递正文前缀：刷新后气泡照显示
  steps: ChatStep[];
  waiting: PendingCallInfo[];
  decided: PendingDecidedCall[];
  created_at: number;
}

/** 登记一条决策：204 无体（apiFetch 短路成 null）。404=这条已结束，409=这条已答过。 */
export function chatApprove(runId: string, callId: string, decision: AuthDecision,
  remember: boolean): Promise<null> {
  return apiFetch<null>("/api/chat/approve", {
    method: "POST", headers: JSON_HEADERS,
    body: JSON.stringify({ run_id: runId, call_id: callId, decision, remember }) });
}

/** 问答卡作答：204 无体。404=这条已结束，409=这组已经答过；续跑仍走 /chat/resume/stream。 */
export function chatAnswer(runId: string, callId: string,
  answers: Record<string, string>): Promise<null> {
  return apiFetch<null>("/api/chat/answer", {
    method: "POST", headers: JSON_HEADERS,
    body: JSON.stringify({ run_id: runId, call_id: callId, answers }) });
}

/** 待批表按「智能体 × 项目」取（R14）：挂起那轮没落盘，刷新后前端只认得这两个键。 */
export function getPending(agentId: string, projectId: string): Promise<{ runs: PendingRunInfo[] }> {
  return apiFetch<{ runs: PendingRunInfo[] }>(
    `/api/chat/pending?${new URLSearchParams({ agent_id: agentId, project_id: projectId }).toString()}`);
}

export interface ChatSession {
  id: string;
  agent_id: string;
  project_id: string;
  title: string;
  created_at: number;
  updated_at: number;
  message_count: number;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  ts: number;
  steps: ChatStep[] | null;
  /** 被停止的 assistant 行：只进 UI 挂「（已停止）」，不进 content。 */
  stopped?: boolean;
}

const sessionsApi = (sub = "") => `/api/chat/sessions${sub}`;

export function getSessions(agentId: string, projectId: string): Promise<{ sessions: ChatSession[] }> {
  return apiFetch<{ sessions: ChatSession[] }>(
    `${sessionsApi()}?${new URLSearchParams({ agent_id: agentId, project_id: projectId }).toString()}`);
}

export function getSessionMessages(
  sessionId: string,
  agentId: string,
  projectId: string,
): Promise<{ session_id: string; messages: ChatMessage[] }> {
  return apiFetch<{ session_id: string; messages: ChatMessage[] }>(
    `${sessionsApi(`/${sessionId}/messages`)}?${new URLSearchParams({
      agent_id: agentId,
      project_id: projectId,
    }).toString()}`,
  );
}

/** 该会话的全部 run（新到旧）：前端据此列出「每一次回答」，点开回放其过程。 */
export function getSessionRuns(
  sessionId: string,
  agentId: string,
  projectId: string,
): Promise<{ runs: RunInfo[] }> {
  return apiFetch<{ runs: RunInfo[] }>(
    `${sessionsApi(`/${sessionId}/runs`)}?${new URLSearchParams({
      agent_id: agentId,
      project_id: projectId,
    }).toString()}`,
  );
}

/** 一次 run 的完整事件流：与实时 SSE 同一套事件词，喂同一个 reducer。 */
export function getRunJournal(runId: string): Promise<{ run_id: string; events: JournalEvent[] }> {
  return apiFetch<{ run_id: string; events: JournalEvent[] }>(
    `/api/chat/runs/${encodeURIComponent(runId)}/journal`,
  );
}

/** 204 由 apiFetch 短路成 null（与 deleteProject 同款），失败时抛 ApiError。 */
export function deleteChatSession(
  sessionId: string,
  agentId: string,
  projectId: string,
): Promise<null> {
  return apiFetch<null>(
    `${sessionsApi(`/${sessionId}`)}?${new URLSearchParams({
      agent_id: agentId,
      project_id: projectId,
    }).toString()}`,
    { method: "DELETE" },
  );
}

export interface Project {
  id: string;
  name: string;
  desc: string;
  dir: string;
  agents: string[];
  kb: string;
  session_count: number;
  dir_exists: boolean;
}

export interface ProjectsResponse {
  projects: Project[];
}

export interface ProjectFormValues {
  name: string;
  desc: string;
  dir: string;
  agents: string[];
}

export function getProjects(): Promise<ProjectsResponse> {
  return apiFetch<ProjectsResponse>("/api/projects");
}

export function postProject(values: ProjectFormValues): Promise<Project> {
  return apiFetch<Project>("/api/projects", {
    method: "POST", headers: JSON_HEADERS, body: JSON.stringify(values) });
}

export function putProject(id: string, values: ProjectFormValues): Promise<Project> {
  return apiFetch<Project>(`/api/projects/${id}`, {
    method: "PUT", headers: JSON_HEADERS, body: JSON.stringify(values) });
}

export function deleteProject(id: string): Promise<null> {
  return apiFetch<null>(`/api/projects/${id}`, { method: "DELETE" });
}

/* 本机目录选择器：绝对路径只有「拥有桌面的进程」能给，浏览器自己的 showDirectoryPicker
   只暴露末级文件夹名（File System Access API 的隐私限制）。后端与浏览器同机，所以由它弹
   系统「选择文件夹」窗——等价于 Electron / Tauri 里 main 进程弹 dialog 再交给渲染进程。
   path 为空串表示用户取消了弹窗。 */
export interface PickDirResponse { path: string }

export function postPickDir(path: string): Promise<PickDirResponse> {
  return apiFetch<PickDirResponse>("/api/fs/pick-dir", {
    method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ path }) });
}
