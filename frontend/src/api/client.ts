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

export interface MemoryRuntimeInfo {
  /** disabled / idle / starting / ready / failed */
  state: string;
  error: string;
  mode: string;
  enabled: boolean;
  root: string;
}

export interface MemoryLlmView {
  uid: string;
  base_url: string;
  model: string;
  max_tokens: number;
  has_key: boolean;
  key_masked: string;
}

export interface MemoryEmbeddingView {
  base_url: string;
  model: string;
  dimensions: number;
  has_key: boolean;
  key_masked: string;
}

export interface MemoryConfigResponse {
  enabled: boolean;
  mode: string;
  mode_notes: Record<string, string>;
  llm: MemoryLlmView;
  embedding: MemoryEmbeddingView;
  recall: { limit: number; min_score: number };
  write: { enabled: boolean };
  runtime: MemoryRuntimeInfo;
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

export function getMemory(): Promise<MemoryConfigResponse> {
  return apiFetch<MemoryConfigResponse>("/api/memory");
}

export function putMemoryEnabled(enabled: boolean): Promise<MemoryConfigResponse> {
  return apiFetch<MemoryConfigResponse>("/api/memory/enabled", {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify({ enabled }),
  });
}

export function putMemoryMode(mode: string): Promise<MemoryConfigResponse> {
  return apiFetch<MemoryConfigResponse>("/api/memory/mode", {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify({ mode }),
  });
}

export interface MemoryLlmUpdate {
  uid?: string;
  base_url?: string;
  api_key?: string;
  model?: string;
  max_tokens?: number;
}

export function putMemoryLlm(update: MemoryLlmUpdate): Promise<MemoryConfigResponse> {
  return apiFetch<MemoryConfigResponse>("/api/memory/llm", {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify(update),
  });
}

export interface MemoryEmbeddingUpdate {
  base_url?: string;
  api_key?: string;
  model?: string;
  dimensions?: number;
}

export function putMemoryEmbedding(
  update: MemoryEmbeddingUpdate,
): Promise<MemoryConfigResponse> {
  return apiFetch<MemoryConfigResponse>("/api/memory/embedding", {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify(update),
  });
}

export function putMemoryRecall(
  limit: number,
  minScore: number,
): Promise<MemoryConfigResponse> {
  return apiFetch<MemoryConfigResponse>("/api/memory/recall", {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify({ limit, min_score: minScore }),
  });
}

export function putMemoryWrite(enabled: boolean): Promise<MemoryConfigResponse> {
  return apiFetch<MemoryConfigResponse>("/api/memory/write", {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify({ enabled }),
  });
}

export function postMemoryReload(): Promise<MemoryConfigResponse> {
  return apiFetch<MemoryConfigResponse>("/api/memory/reload", { method: "POST" });
}

/** 知识库层配置：发布密钥只回掩码，留空提交表示保持不变。 */
export interface KnowledgeConfigResponse {
  base_url: string;
  channel_id: string;
  host_origin: string;
  has_token: boolean;
  token_masked: string;
  has_api_key: boolean;
  api_key_masked: string;
  default_kb_ids: string[];
}

export interface KnowledgeConfigUpdate {
  base_url?: string;
  channel_id?: string;
  host_origin?: string;
  publish_token?: string;
  api_key?: string;
  default_kb_ids?: string[];
}

export function getKnowledgeConfig(): Promise<KnowledgeConfigResponse> {
  return apiFetch<KnowledgeConfigResponse>("/api/kb/config");
}

export function putKnowledgeConfig(
  update: KnowledgeConfigUpdate,
): Promise<KnowledgeConfigResponse> {
  return apiFetch<KnowledgeConfigResponse>("/api/kb/config", {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify(update),
  });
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

export interface WsItem { name: string; rel: string; dir: boolean; size: number; mtime: number }
export interface WsTreeResponse { rel: string; items: WsItem[] }
export interface WsFileResponse { rel: string; name: string; ext: string; content: string; size: number; mtime: number; editable: boolean }
export interface WsWriteResponse { rel: string; size: number; mtime: number }

/** 项目工作区接口：项目目录浏览与读写。 */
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

export interface ChatStep {
  tool: string;
  ok: boolean;
  round: number;
  detail: string;
  /** 哪个子图干的；单图路径没有这个键（后端只在宿主路径才加） */
  stage?: string;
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
  /** 缺省即 `free`：旧客户端不发这个字段，后端也不报错（默认档零行为是红线）。 */
  perm_mode?: PermMode;
}

const STREAM_EVENTS = new Set(["start", "delta", "call", "step", "wait", "done", "error"]);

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
      return;                               // 坏帧丢一条，不砸整条流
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

/* 环境部署 · 设备管理：台账落 ~/.AiTester/devices.json；connected/latency_ms/probe_reason
   是后端用设备类型的默认 SSH 账号登录一次的探测结果。 */

export type ConnectionStatus = "connected" | "disconnected";

export const DEVICE_KINDS = ["M50", "1684"] as const;
export type DeviceKind = (typeof DEVICE_KINDS)[number];

export interface Device {
  id: string;
  name: string;
  kind: DeviceKind;
  addr: string;
  connected: boolean;
  latency_ms: number | null;
  probe_reason: string;
  updated: string;
}

export interface DevicesResponse {
  devices: Device[];
}

export interface DeviceFormValues {
  name: string;
  kind: DeviceKind;
  addr: string;
}

export function getDevices(): Promise<DevicesResponse> {
  return apiFetch<DevicesResponse>("/api/devices");
}

export function postDevice(values: DeviceFormValues): Promise<Device> {
  return apiFetch<Device>("/api/devices", {
    method: "POST", headers: JSON_HEADERS, body: JSON.stringify(values) });
}

export function putDevice(id: string, values: DeviceFormValues): Promise<Device> {
  return apiFetch<Device>(`/api/devices/${id}`, {
    method: "PUT", headers: JSON_HEADERS, body: JSON.stringify(values) });
}

/** 204 由 apiFetch 短路成 null（与 deleteProject 同款），失败时抛 ApiError。 */
export function deleteDevice(id: string): Promise<null> {
  return apiFetch<null>(`/api/devices/${id}`, { method: "DELETE" });
}

/* 环境部署：一次可为多台设备建任务；日志按 offset 增量读取，前端轮询拼接。 */
export type DeployStatus = "running" | "succeeded" | "failed";

export interface DeployTaskInfo {
  task_id: string;
  device_id: string;
  device_name: string;
  host: string;
  status: DeployStatus;
  log: string;
  next_offset: number;
  error: string;
  started_at: number;
  finished_at: number | null;
}

export function postDeployTasks(
  deviceIds: string[],
  packageUrl: string,
): Promise<{ tasks: DeployTaskInfo[] }> {
  return apiFetch<{ tasks: DeployTaskInfo[] }>("/api/deploy/tasks", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ device_ids: deviceIds, package_url: packageUrl }),
  });
}

export interface DeployRecordInfo {
  task_id: string;
  device_id: string;
  device_name: string;
  host: string;
  package_url: string;
  status: DeployStatus;
  error: string;
  started_at: number;
  finished_at: number | null;
}

export function getDeployRecords(deviceId = ""): Promise<{ records: DeployRecordInfo[] }> {
  const q = new URLSearchParams(deviceId ? { device_id: deviceId } : {});
  const suffix = q.toString() ? `?${q}` : "";
  return apiFetch<{ records: DeployRecordInfo[] }>(`/api/deploy/records${suffix}`);
}

export interface DeployRecordLog {
  task_id: string;
  status: DeployStatus;
  log: string;
  next_offset: number;
  error: string;
}

export function getDeployRecordLog(taskId: string, offset: number): Promise<DeployRecordLog> {
  const q = new URLSearchParams({ offset: String(offset) });
  return apiFetch<DeployRecordLog>(`/api/deploy/records/${taskId}/log?${q}`);
}

/* 环境部署 · 自动化测试：项目只登记仓库 SSH 链接，台账落
   ~/.AiTester/test_projects.json；执行记录与日志落 ~/.AiTester/test_runs。 */

export interface TestProject {
  id: string;
  name: string;
  desc: string;
  repo_ssh: string;
  default_device_id: string;
  /** 仓库内执行目录；空=仓库根 */
  workdir: string;
  /** 默认指令模板，{ip} 会替换成所选设备主机；空=执行时必须手填 */
  command: string;
  python_version: string;
  install_command: string;
  env_vars: Record<string, string>;
  /** 执行超时秒数；null=不限制 */
  timeout: number | null;
  report_entry: string;
  junit_path: string;
  /** 执行记录的「重跑失败用例」入口开关；默认关闭 */
  rerun_failed: boolean;
  updated: string;
}

export interface TestProjectsResponse {
  projects: TestProject[];
}

export interface TestProjectFormValues {
  name: string;
  desc: string;
  repo_ssh: string;
  default_device_id: string;
  workdir: string;
  command: string;
  python_version: string;
  install_command: string;
  env_vars: Record<string, string>;
  /** 执行超时秒数；null=不限制 */
  timeout: number | null;
  report_entry: string;
  junit_path: string;
  rerun_failed: boolean;
}

export function getTestProjects(): Promise<TestProjectsResponse> {
  return apiFetch<TestProjectsResponse>("/api/test-projects");
}

export function postTestProject(values: TestProjectFormValues): Promise<TestProject> {
  return apiFetch<TestProject>("/api/test-projects", {
    method: "POST", headers: JSON_HEADERS, body: JSON.stringify(values) });
}

export function putTestProject(
  id: string, values: TestProjectFormValues,
): Promise<TestProject> {
  return apiFetch<TestProject>(`/api/test-projects/${id}`, {
    method: "PUT", headers: JSON_HEADERS, body: JSON.stringify(values) });
}

/** 204 由 apiFetch 短路成 null（与 deleteProject 同款），失败时抛 ApiError。 */
export function deleteTestProject(id: string): Promise<null> {
  return apiFetch<null>(`/api/test-projects/${id}`, { method: "DELETE" });
}

/** 执行结果四态：未开始（排队中）/ 进行中 / 已完成（含失败）/ 被终止。 */
export type TestRunStatus = "pending" | "running" | "finished" | "terminated";

export interface TestRunInfo {
  run_id: string;
  project_id: string;
  project_name: string;
  device_id: string;
  device_name: string;
  host: string;
  repo_ssh: string;
  /** 历史执行记录里的指令快照；项目配置本身不再保存指令。 */
  command: string;
  mode: "direct" | "custom";
  status: TestRunStatus;
  log: string;
  next_offset: number;
  error: string;
  exit_code: number | null;
  git_commit: string;
  report_path: string;
  total_cases: number;
  passed_cases: number;
  failed_cases: number;
  skipped_cases: number;
  started_at: number;
  finished_at: number | null;
}

export interface TestRunStart {
  project_id: string;
  device_id: string;
  command: string;
  mode: "direct" | "custom";
}

export function postTestRun(values: TestRunStart): Promise<TestRunInfo> {
  return apiFetch<TestRunInfo>("/api/test-runs", {
    method: "POST", headers: JSON_HEADERS, body: JSON.stringify(values) });
}

export function getTestRuns(projectId = ""): Promise<{ runs: TestRunInfo[] }> {
  const q = new URLSearchParams(projectId ? { project_id: projectId } : {});
  const suffix = q.toString() ? `?${q}` : "";
  return apiFetch<{ runs: TestRunInfo[] }>(`/api/test-runs${suffix}`);
}

export interface TestRunLog {
  run_id: string;
  status: TestRunStatus;
  log: string;
  next_offset: number;
  error: string;
  exit_code: number | null;
  report_path: string;
}

export function getTestRunLog(runId: string, offset: number): Promise<TestRunLog> {
  const q = new URLSearchParams({ offset: String(offset) });
  return apiFetch<TestRunLog>(`/api/test-runs/${runId}/log?${q}`);
}

export function stopTestRun(runId: string): Promise<{ ok: boolean }> {
  return apiFetch<{ ok: boolean }>(`/api/test-runs/${runId}/stop`, {
    method: "POST" });
}

/** 按该次执行的报告新增一条记录，只重跑报告里的失败用例。 */
export function rerunTestRunFailed(runId: string): Promise<TestRunInfo> {
  return apiFetch<TestRunInfo>(`/api/test-runs/${runId}/rerun-failed`, {
    method: "POST" });
}

export function deleteTestRun(runId: string): Promise<null> {
  return apiFetch<null>(`/api/test-runs/${runId}`, { method: "DELETE" });
}

export interface TestRunDeleteResult {
  deleted: number;
  /** 未开始与进行中的记录不会被删除，数量在这里返回。 */
  skipped_unsettled: number;
}

export function deleteTestRuns(runIds: string[]): Promise<TestRunDeleteResult> {
  return apiFetch<TestRunDeleteResult>("/api/test-runs/batch-delete", {
    method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ run_ids: runIds }) });
}
