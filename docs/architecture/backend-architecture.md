# 后端架构

后端是分批分层的 FastAPI 服务：`interaction` 收请求，`services` 装配，`kernel` 跑图，
各 `agents` 自带编排，`adapters` 接外部，`kb` / `storage` 落数据。

## 分层

```
interaction/   HTTP 边界：路由、请求/响应 schema、错误到状态码的映射
services/      业务门面：守门、装配、事件流折返；不认识具体智能体
context/       上下文拼装（system prompt + 历史 + 本轮输入）
agents/        每个智能体一个包，自带编排层（拓扑 + 事件流）
kernel/        图执行与检查点：Orchestration、RunControl、中断/续跑、StageSpec
adapters/      外部接入：LLM provider、文件工具、知识库工具、OCR、Web
kb/            知识库层：Reme 实例池、KB job 配置、节点存储、别名与路径判据
storage/       jsong 配置仓库 + 项目级 SQLite（检查点与任务表）
```

依赖方向单向：`interaction → services → {context, agents, adapters, kernel, kb, storage}`。
`kernel` 不认识任何具体智能体；`services` 也不按智能体名分叉。

## 知识库层 `kb/`

`kb/` 只服务**共享业务知识库**（`/kb` 页面与 `knowledge_search` / `prepare_kb_write` 工具）。
个人记忆与核心记忆已下线，等新的记忆底座接入时另起一层，不要塞回这里。

| 文件 | 职责 |
|------|------|
| `manager.py` | `KbManager`：专属事件循环线程 + 按 workspace 绝对路径的 Reme 实例池（一个项目一个实例），负责 `run_job` / `run_index` / 启停与摘除 |
| `config.py` | `KbConfig` 与 `build_reme_config()`：以 dict 构造 Reme `Application`，jobs 白名单全为知识库 job |
| `steps.py` | `CaseNodesStep`：三层业务节点（链路 / 故事 / 测试点）markdown 读写的唯一实现，经 `kb_plugin` 注册进 Reme |
| `node_schema.py` | 节点存储形态单点：桶名、类型前缀、id 形状 |
| `aliases.py` | 项目配置里 `kb` 别名的校验与解析（真实 KB id 与实体路径不回显给前端） |
| `paths.py` | KB 实体根解析、隐藏名判据、mtime 毫秒化（浏览读侧与写侧共用同一判据） |

### 实例与路径

- 池键 = 解析后的 workspace 绝对路径，落点为 `{project.dir}/.AiTester`；`agent_id` 不参与。
- `{project.dir}/.AiTester/knowledge` 是指向 KB 实体的 junction，浏览与工具共用这一个挂载点。
- KB 实体根解析优先级：`settings.kb_bases_dir` > `REME_KNOWLEDGE_BASES_DIR` > `~/.reme/knowledge_bases`。

### 索引

`index_update_loop` 是 Reme 内建的后台索引环，watch `knowledge` 整根（递归含节点桶），
读侧各实例秒级收敛。`index_sync` 做一次性增量重扫，`reindex` 清库重建；两者同 workspace 单飞，
在途再入抛 `IndexBusyError`（路由映射 409）。

### 写入路径

模型永远不直接写盘：检索用 `knowledge_search`，写入 / 编辑 / 删除先产出草案
（`prepare_kb_write`），用户在卡片上确认后由前端调 `/api/kb/*` 端点，再经 Reme 的
`save_to_knowledge` / `edit` / `delete` / `frontmatter_delete` job 落盘。

## 项目空间

平台产物统一收口到 `{project.dir}/.AiTester/`（定义见 `project_runtime.py`）：

| 路径 | 内容 |
|------|------|
| `session_history/<agent_id>/` | 会话索引 `index.json` 与逐会话 `sess_*.jsonl`，聊天历史的唯一真相 |
| `design/` | 用例设计产物 |
| `store.db` | 项目级 SQLite：LangGraph 检查点 + 业务任务表 `agent_task` |
| `knowledge/` | 共享知识库挂载点（junction） |

跨项目共享的应用级配置（模型 Key、能力开关、项目清单）落在 `~/.AiTester/`，不进代码仓库。

## 一次回合的路径

1. `interaction/router` 收 SSE 请求，调 `services.chat.prepare`。
2. `prepare` 守门（项目可达、会话归属、权限档位），再让 `services.agent_runtime` 装配实例。
3. 实例的 `orchestration.stream` 跑图，事件逐条推给前端；工具调用经过 `kernel.gate` 授权。
4. 终态才落盘：`ChatService._persist` 写 `SessionStore`，然后删检查点线程、收尾任务行。
5. 挂起（等人批 / 等作答）时状态进检查点与待批表，批准后从同一线程续跑。
