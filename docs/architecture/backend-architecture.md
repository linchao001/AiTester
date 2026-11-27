# 后端架构

后端是分批分层的 FastAPI 服务：`interaction` 收请求，`services` 装配，`kernel` 跑图，
各 `agents` 自带编排，`adapters` 接外部，`storage` 落数据。

## 分层

```
interaction/   HTTP 边界：路由、请求/响应 schema、错误到状态码的映射
services/      业务门面：守门、装配、事件流折返；不认识具体智能体
context/       上下文拼装（system prompt + 历史 + 本轮输入）
agents/        每个智能体一个包，自带编排层（拓扑 + 事件流）
kernel/        图执行与检查点：Orchestration、RunControl、中断/续跑、StageSpec
adapters/      外部接入：LLM provider、文件工具、OCR、Web
memory/        记忆层：Hy Memory 封装、落点、召回拼装与后台写入
storage/       jsong 配置仓库 + 项目级 SQLite（检查点与任务表）
```

依赖方向单向：`interaction → services → {context, agents, adapters, kernel, memory, storage}`。
`kernel` 不认识任何具体智能体；`services` 也不按智能体名分叉。

> 知识库（原 `kb/` 层、`/api/kb/*` 与 `/api/kb/browse/*` 路由、`kb_assistant` 智能体及其工具）
> 已整体下线，前端 `/kb` 仅保留入口占位页。新增知识能力请另起独立分层，勿在 `memory/` 里复用。

## 项目空间

平台产物统一收口到 `{project.dir}/.AiTester/`（定义见 `project_runtime.py`）：

| 路径 | 内容 |
|------|------|
| `session_history/<agent_id>/` | 会话索引 `index.json` 与逐会话 `sess_*.jsonl`，聊天历史的唯一真相 |
| `design/` | 用例设计产物 |
| `store.db` | 项目级 SQLite：LangGraph 检查点 + 业务任务表 `agent_task` |

跨项目共享的应用级配置（模型 Key、能力开关、项目清单、记忆配置）落在 `~/.AiTester/`，不进代码仓库。

## 记忆层 `memory/`

`memory/` 封装 [Hy Memory](https://pypi.org/project/hy-memory/)（`hy-memory==2.0.4`），是它与
本项目的唯一接触面。**库落 `~/.AiTester/mem`，与项目无关**：跨项目共享一份记忆，
项目 id 只作为 `workspace_id` / `meta` 里的标签（Hy Memory 的 chat 检索链路不吃
`workspace_id`，只有 coding 链路吃，所以这里不是硬隔离）。

| 文件 | 职责 |
|------|------|
| `paths.py` | `memory_root()` / `memory_data_dir()` / `memory_db_paths()`：向量库、Kuzu、缓存、历史、coding 五个落点的单点定义 |
| `service.py` | `MemoryService`：懒建单例 client、`recall()` 拼装注入块、`remember()` 后台写入、`status()` / `reload()` / `close()` |

### 三条硬约束

1. **落点必须由封装层钉死。** Hy Memory 全部本地存储都由 `MEMORY_DATA_DIR` 派生（缺省
   `~/.hy_memory`），但子配置在 `MemoryConfig()` 构造时就读 env。所以构造 client 时先设
   env、再 `from_dict` 逐项钉一遍，双保险。
2. **构造是重活且会硬失败。** 构造即预热 writer/reader；`ultra` 下 Kuzu 不可用、本地精排
   模型缺失都会直接抛。所以只在 `warm()`（后台线程）或 `reload()` 里造，失败只把状态置
   `failed`，绝不拦下服务启动。
3. **记忆是旁路。** `recall()` / `remember()` 一律吞异常并降级：服务没起来、Key 失效、库损坏
   时对话照常，只是没有记忆——与 `_task_try` 同一口径。

### 接入点

- **召回**：`ChatService.prepare` 在算完 `history`、拼 `messages` 之前调 `memory.recall()`，
  命中的记忆经 `_with_memory` 追加进首条 system 消息。不动 `ContextBuilder` 三参数协议。
- **写入**：`ChatService._persist` 在「会话已落盘」的同一闸门内调 `memory.remember()`，
  只入队；`ultra`/`pro` 的 LLM 抽取在单线程 `ThreadPoolExecutor` 里跑，不占 SSE 泵线程。
  临时键（非 `sess_`）既不落历史也不进记忆库。
- **L3 总结（显式）**：写入链路**不会**自动产出会话摘要。上层在会话结束时调用
  `memory.finalize_session(agent_id=..., session_id=...)` 才会生成；它与写入共用同一个
  单线程执行器，先落完在途 `add` 再开始总结，结果按 `done/skipped/not_ready/failed`
  返回，不抛异常。调用方应放到后台线程，避免阻塞请求。
- **L6 心智模型归纳（显式）**：`memory.summarize_schemas(agent_id=..., max_batches=None)`
  封装 Hy Memory 的 `evolve()`，把已写入的 L2 事实聚类归纳成 `L6_SCHEMA`（抽象叙事模板）
  并跑一次 cross-domain sweeper。仅 `ultra` 模式可用，需要花 LLM 且是全量扫描，所以同样
  只在上层显式调用时触发；与写入共用单线程执行器，结果按 `done/not_ready/failed` 返回。

配置在 `services/memory_config.py`（`~/.AiTester/memory_config.json`），HTTP 面在
`interaction/memory.py`（`/api/memory`，每个 PUT 都返回整份视图，与 `/api/capabilities` 同约定）。

## 一次回合的路径

1. `interaction/router` 收 SSE 请求，调 `services.chat.prepare`。
2. `prepare` 守门（项目可达、会话归属、权限档位），再让 `services.agent_runtime` 装配实例。
3. `prepare` 用本轮提问向 `memory` 召回相关记忆，拼进 system prompt 后交给编排层。
4. 实例的 `orchestration.stream` 跑图，事件逐条推给前端；工具调用经过 `kernel.gate` 授权。
5. 终态才落盘：`ChatService._persist` 写 `SessionStore`，同时把这一轮入队给记忆层抽取；
   然后删检查点线程、收尾任务行。
6. 挂起（等人批 / 等作答）时状态进检查点与待批表，批准后从同一线程续跑。
