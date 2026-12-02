# 统一存储引擎抽象层实施计划（一期默认 SQLite，支持切换 MySQL / PG）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把全部数据操作封装为引擎中立的端口层与引擎注册表；**一期默认 SQLite 平台库**（开箱即用关系库，替代散落的 JSON 文件），通过单一 DSN 配置可切换 JSON 文件（兼容）/ MySQL / 未来 PG，服务层与 `main.py` 在任何切换下零改动；首次启动把 `~/.AiTester` 下的 JSON 存量幂等导入所选引擎。

**Architecture:** 端口-适配器模式，两条正交的引擎切换轴：
1. **平台数据轴**（`STORAGE_DSN`）：4 份单文档配置 + 3 份实体台账 + 2 份记录集 + 2 组执行/部署日志。端口是 `ConfigRepository`（load/save 整文档，现有 `JsonConfigRepository` 协议上移改名、旧名保留为兼容别名）与 `LogStore`（append/read/delete）。`storage/engines/` 下每引擎一个自包含单元，由 `build_platform_storage()` 按 DSN scheme 查注册表装配出 `PlatformStorage` bundle。
2. **智能体存储轴**（`CHECKPOINT_DSN`）：LangGraph 检查点 + 任务表，现为每项目一个 `store.db`。端口是 `ProjectStoreBackend`（saver 工厂 / 任务表工厂 / `list_thread_ids` 引擎方言 SQL / close），把 `ProjectCheckpoints` 里裸写的 SQLite 细节下沉到 `SqliteProjectBackend`；PG 后端按文末扩展指南接入即可。

**Tech Stack:** Python 3.11 / FastAPI（不动）/ sqlite3（标准库）/ pymysql（已加入依赖，纯 Python 驱动，无 ORM）/ langgraph-checkpoint-sqlite（现有）/ pytest。

**Spec:** 用户需求（2026-12-01 对话，三次演进）：「需要配置一个 mysql 数据库引擎，作为平台数据的存储底座。进行改造，并将现有 json 数据，写入数据库」→「我希望将数据操作封装一层抽象，以便于后续轻松更换数据库引擎……智能体的存储引擎，目前是 sqlite，后续也可能切换 PG。需要架构上支持低成本甚至零改动成本」→「平台数据也可以是sqlite存储，一期先默认sqlite，但支持切换mysql和PG」。

## 评审修订记录（2026-12-02，架构评审后固化）

> 本节是本计划在执行 Task 1~3 之后、Task 4 开工之前的一次架构评审结论。**以下修订点已写入正文各节，执行时以正文为准**；本表只做索引，避免执行者去翻历史版本。

| # | 修订点 | 落点 |
|---|---|---|
| R1 | 日志落盘由「单行 `content = content \|\| excluded.content` 拼接」改为**分块行**：实测 3MB 日志（3000×1KB）单行拼接 sync=FULL 6~48s（随 WAL 增长剧烈波动）、sync=NORMAL 43s；分块行 6.36s / 0.20s，整读 3MB 仅 ~7.5ms | 「关键设计决策」新增小节；Task 4 / Task 5 的 DDL 与仓库实现 |
| R2 | PG 检查点 saver **原生同时提供同步 `PostgresSaver` 与异步 `AsyncPostgresSaver`**，不存在「同步调用需评估事件循环策略」这一接入障碍，删除原表述 | 存储扩展指南 B |
| R3 | 文档行库补 `store_meta` 表与 `schema_version`：程序只接受 `<=` 自身支持版本的库，库比程序新则拒绝启动（不做静默降级） | Task 4 / Task 5 DDL + 测试 |
| R4 | 统一端口错误契约：未写过 → `load() is None`；**已有行 JSON 损坏 → 抛 `ConfigStorageError`（绝不静默返回 None）**；仓库/日志运行期 IO 失败 → `ConfigStorageError`；引擎连接/建表/迁移失败 → `StorageEngineError(detail)` 且信息不含 DSN 密码 | Global Constraints + Task 4 / Task 5 |
| R5 | `PlatformStorage.close` 从「类内方法」改为 **dataclass 字段 `close: Callable[[], None]`**（否则引擎无法传 `conn.close`；JSON 引擎传 no-op）；`StorageEngineError` 补 `detail` 属性 | Task 4 Step 5；Task 3 的落地注意 |
| R6 | `build_platform_storage` 必须先做 `paths = paths or StoragePaths()` 再取 `astuple(paths)`——对 `None` 调 `astuple` 会抛 `TypeError` | Task 4 Step 5（正文代码已含此归一化） |
| R7 | `ProjectStoreBackend.list_thread_ids(saver)` 会强迫后端窥探 saver 内部结构，改为 **`list_thread_ids(project_id, project_dir)`**：后端自开连接查方言表 | Task 6（含 `ports.py` 修订） |
| R8 | conftest 的环境变量清理必须补 `STORAGE_DSN` / `CHECKPOINT_DSN`：否则开发者机器上导出的真库 DSN 会灌进模块级 `app = create_app()`，测试直连生产库 | Task 4 Step 7 |
| R9 | 明确**单写入实例假设**与连接生命周期：不引入分布式锁；同一 `platform.db` 可被多个 app 实例各持连接（WAL 多读单写，`busy_timeout` 兜底）；`PlatformStorage.close()` 之后 bundle 不可再用 | Global Constraints + 「生命周期与并发约束」 |
| R10 | MySQL 连接补 `ping(reconnect=True)` 保活与 `read_timeout` / `write_timeout`：长驻进程里连接被服务端掐断时自动重连，而不是把每次写都变成 `StorageEngineError` | Task 5 connection.py |
| R11 | 架构约束校验模式补 `SqliteSaver` / `langgraph.checkpoint.sqlite`；同时明确「JSON 兼容实现（`FileJsonConfigRepository` / `FileLogStore`）与内存仓库属服务层允许直接使用的兼容件」 | Global Constraints + Verification |
| R12 | 临时性能基准脚本 `_bench_logs_tmp.py` / `_bench_logs_review_tmp.py` 只用于本次评审取证，**实现完成后删除**，不入库 | Verification |

## Global Constraints

- **服务层零 import 引擎**：`services/`、`interaction/`、`knowledge/` 下任何模块不得 import `aitester.storage.engines.*`、`pymysql`、`sqlite3`、`SqliteSaver`、`langgraph.checkpoint.sqlite`；只允许 import `aitester.storage`（及 `aitester.storage.ports`）。例外：`FileJsonConfigRepository` / `FileLogStore` / `InMemoryRepository` 是包根导出的**兼容实现**，服务层在「未注入端口」的默认路径上直接实例化它们是既有约定，不算违规。每个任务收尾时用 Grep 工具校验。
- **单写入实例假设**：一期只支持「单进程单写入实例」（当前单机部署事实）。不引入分布式锁、不做多实例并发写协调；同机多 app 实例共用一个 `platform.db` 时靠 WAL（多读单写）+ `busy_timeout=5000` 串行化，写冲突表现为短暂等待而非数据损坏。
- **`main.py` 是唯一装配点**：只调 `build_platform_storage()` / `build_checkpoint_backend()`，不出现任何引擎类名；新增引擎 = 新增 `engines/` 子包 + `register_engine()`，`main.py` 与服务层零改动。
- **一期默认规则（本计划最重要的一条兼容规则）**：
  - `STORAGE_DSN` 留空 + `create_app` 无任何路径覆盖 → **SQLite 引擎**（`root/platform.db`，即 `~/.AiTester/platform.db`，启动时建表并幂等导入 JSON 存量）；
  - `STORAGE_DSN` 留空 + 任一路径覆盖显式传入 → **JSON 引擎**（与改造前行为逐字节一致——现有 60+ 测试大量用 tmp_path 覆盖，靠这条规则零改动通过）;
  - 显式 DSN 永远胜出：`json://` → JSON；`sqlite://` → SQLite（默认 `root/platform.db`，`sqlite:///<绝对路径>` 可指定库文件）；`mysql://` → MySQL。
- **迁移幂等**：只向「空行/空 key」导入，绝不覆盖库内已有数据；源文件损坏记 warning 跳过；可安全反复重启。
- **引擎失败绝不静默回落**：连接/建表/迁移任何一步失败 → 启动抛 `StorageEngineError`（两边写一半是最坏状态）。
- **端口错误契约（四个引擎必须逐条一致）**：
  - 未写过（文件不存在 / 行不存在）→ `load()` 返回 `None`，`LogStore.read()` 返回 `""`；
  - 目标已有行但 JSON 损坏 → **抛 `ConfigStorageError`（带 namespace / 文件路径，不带 DSN 密码）**，绝不静默返回 `None` 让服务层落回默认值后整存覆盖掉坏掉的原始数据；
  - 仓库 / 日志端口的运行期 IO 失败（驱动异常、磁盘满）→ 包装成 `ConfigStorageError`；
  - 引擎装配期失败（DSN 解析、连接、建表、schema 版本不兼容、迁移写失败）→ `StorageEngineError`，其 `detail` 面向用户且不含密码。
- **库 schema 版本**：文档行引擎必须维护 `store_meta(key, value)` 中的 `schema_version`。构造时：无版本 → 写入当前版本 `1`；已有版本 `<= 1` → 正常启动；`> 1`（库比程序新）→ 抛 `StorageEngineError` 拒绝启动，绝不按旧结构静默读写。字段演进仍靠「整文档」天然兼容，`schema_version` 只保护**表结构**本身的变更。
- **记录字段往返无损**：`None`（`finished_at`/`exit_code`）保 `None`、bool 保 bool、float epoch 原样、中文无损（MySQL utf8mb4）。本计划用「文档行」设计从结构上保证这一点（见下节），不逐字段拆列。
- 测试命令一律 `cd backend && uv run pytest ... -v`；MySQL 集成测试用环境变量 `AITESTER_MYSQL_DSN` 门控，未设置时 skip；SQLite 是本地文件，全部测试**无门控直接跑**。
- 每个任务独立提交，提交信息中文、沿用 `feat(scope):` / `refactor(scope):` 风格。
- **明确不在本期范围**：项目级会话正文（`.AiTester/session_history/*.jsonl`）、记忆层向量库（`~/.AiTester/mem`）、自动化工作区（`~/.AiTester/automation`，`automation_root` 参数继续直达 `WorkspaceService`，不进 bundle）；PG 引擎实现（两条轴均只做架构预留，见文末扩展指南）。

## 关键设计决策：为什么是「文档行」而不是「拆列表」

> **本节是对前一版计划（MySQL 直写拆列方案）的修正，实施前必须理解。**

前版计划为 8 张表设计了逐字段拆列的 DDL 与行映射（`devices` 表有 `account`/`password_hash`/`created_at_ms` 等列、`deploy_records` 表有 `pkg_task_id`/`log_offset`/`log_tail` 等列）。**经与真实代码逐行核对，那些字段全部不存在**——真实结构是：

| 数据源 | 真实文档结构（`repo.load()` 返回值） | 真实实体字段 |
|---|---|---|
| devices.json | `{"version":1,"devices":[...]}` | `id, name, kind, addr, updated`（updated 是 `"YYYY-MM-DD HH:MM"` 字符串） |
| projects.json | `{"version":1,"projects":[...]}` | `id, name, desc, dir, agents`（agents 是 list[str]） |
| test_projects.json | `{"version":1,"projects":[...]}` | `id, name, desc, repo_ssh, default_device_id, workdir, command, python_version, install_command, env_vars, timeout, report_entry, junit_path, rerun_failed, updated`（15 字段） |
| deploy/records.json | `{"version":1,"records":[...]}` | `task_id, device_id, device_name, host, package_url, status, error, started_at(float), finished_at(float\|None)` |
| test_runs/records.json | `{"version":1,"records":[...]}` | `run_id, project_id, project_name, device_id, device_name, host, repo_ssh, command, mode, status, error, exit_code, git_commit, report_path, total_cases, passed_cases, failed_cases, skipped_cases, started_at(float), finished_at(float\|None)`（20 字段） |
| model/capability/memory/knowledge_config.json | 各自的整文档 dict | — |

而且**全部 9 个 `ConfigRepository` 槽位的消费协议完全一致**：服务层内存持全量、`load()` 返回整文档、`save()` 全量整存（`_repo.save({"version": 1, "records": self._records})`，见 `deploy.py:174` / `autotest_run.py:264` / `device_config.py:166` 等）。没有任何服务做 SQL 级查询——`list_records`/`_find` 全是内存过滤。

拆列方案在这种消费模型下的真实风险不是「多写点映射代码」，而是：**服务层将来加一个字段，关系库行映射不同步，数据静默丢失**（JSON 引擎不会丢）。前版计划的 DDL 已经在没有任何告警的情况下与真实字段脱节，就是这个风险的实证。

因此本计划采用**文档行（document row）设计**：

```sql
-- 一张表承载全部 9 个数据源，每个数据源一行，doc 列存整文档 JSON
CREATE TABLE app_config (namespace TEXT PRIMARY KEY, doc TEXT NOT NULL);
-- 日志按 append 语义：一个 key 多行分块，chunk_id 单调 = 追加序（详见下一节）
CREATE TABLE logs (
    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL, log_key TEXT NOT NULL, content TEXT NOT NULL
);
CREATE INDEX logs_key ON logs(scope, log_key);
```

- 9 个槽位共用一个泛型 `ConfigRepository` 实现类（构造参数只有 `db + namespace`），两个日志槽位共用一个泛型 `LogStore` 实现类（`db + scope`）；
- `save()` = 单行 upsert（比拆列方案的「事务内 DELETE 全表 + 批量 INSERT」更原子、更简单）；`load()` = 单行读；
- 字段演进（服务层加字段）自动兼容——doc 就是整文档，零 ALTER、零迁移；
- 三个引擎（SQLite/MySQL/PG）的仓库实现**逐行同构**，只有 DDL 方言与 upsert 语法不同——这正是「低成本换引擎」的最优解；
- 迁移器可以写成**引擎无关**（读 JSON 文件 → 往 bundle 端口里写），SQLite/MySQL 共用一份。

代价：无 SQL 级查询能力。现状无此需求（全量内存模型）；将来需要结构化查询时，为特定 namespace 增加影子表或升级该槽位的仓库实现即可——端口不变，只换实现（见扩展指南）。平台数据量为个位到千行级，单文档几 MB 内，`TEXT`/`LONGTEXT` 完全容纳。

## 关键设计决策：日志为什么是「分块行」而不是单行拼接

> **本节是对评审时性能实测的固化，实施前必须理解。**

最直觉的 LogStore 实现是「一个 key 一行，追加时 `UPDATE ... SET content = content || excluded.content`」。评审时用同一套基准脚本对 3MB 日志（3000 次 × 1KB 追加，模拟一次测试执行的大日志）做了实测：

| 方案 | sync=FULL | sync=NORMAL | 读 3MB |
|---|---|---|---|
| 单行拼接（`content = content \|\| excluded.content`） | 6.12s ~ 48.44s（随 WAL 增长与 checkpoint 时机剧烈波动） | 43.01s | — |
| 分块行（每条追加 = 一条 INSERT） | 6.36s | 0.20s | ~7.5ms |

结论：单行拼接每次追加都要**重写整份日志**，代价随日志长度线性增长（3000 条累计 4.5GB 级重写量），且 WAL 在 FULL 同步下不断膨胀、checkpoint 抖动导致耗时不可预测；日志本来就是「只追加、整读」的形态，与关系库的更新模型天然不合。

因此日志表采用**分块行**：

```sql
CREATE TABLE logs (
    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,  -- 单调递增 = 全局追加序
    scope    TEXT NOT NULL,                      -- 'deploy' / 'test_run'
    log_key  TEXT NOT NULL,                      -- task_id / run_id
    content  TEXT NOT NULL                       -- 一次 append 的文本块
);
CREATE INDEX logs_key ON logs(scope, log_key);
```

- `append` = 纯 INSERT（无读改写，写代价恒定）；
- `read` = `SELECT content ... WHERE scope = ? AND log_key = ? ORDER BY chunk_id` 后拼接（3MB 实测 ~7.5ms，远快于一次全量 UPDATE）；
- `delete` = 一条 `DELETE ... WHERE scope = ? AND log_key = ?`；
- `AUTOINCREMENT` 保证「删掉最大 rowid 后新插入不会复用旧号」——同 key 的分块序永远等于追加序；
- MySQL 对应 `chunk_id BIGINT AUTO_INCREMENT PRIMARY KEY`，`AUTO_INCREMENT` 同样单调不复用（InnoDB 重启后按 `max(id)+1` 继续，删除空洞不影响有序性）。

代价：行数随追加次数增长（一次 3MB 日志约 3000 行，平台级完全可接受），需要一次性读取拼接。迁移器与端口契约不变（`append/read/delete` 三方法）。

## 架构总览

```
                        ┌────────────────────────────────────────────────────┐
                        │                    aitester.main                    │
                        │   build_platform_storage(dsn, root, paths)         │
                        │   build_checkpoint_backend(dsn)                    │
                        └──────────────────┬─────────────────────────────────┘
                                           │ 只依赖端口与 bundle
        ┌──────────────────────────────────┼──────────────────────────────────┐
        │ storage/ports.py                 │ storage/engines/__init__.py      │ storage/checkpoints.py
        │  ConfigRepository (协议)         │  PlatformStorage (bundle)        │  ProjectStoreBackend (协议)
        │  LogStore (协议)                 │  StoragePaths (9 个路径覆盖)     │  SqliteProjectBackend
        │  TaskStoreProtocol (协议)        │  register_engine(scheme, f)      │  build_checkpoint_backend()
        │  ProjectStoreBackend (协议)      │  build_platform_storage()        │
        └───────┬──────────────────────────┴───────────┬──────────────────────┘
                │ 实现（实现 ports，禁止反向 import services） │ 按注册表分发
   ┌────────────┴──────────┐  ┌──────────────────────────┴───────────┐  ┌─────────────────────┐
   │ engines/json_files.py │  │ engines/sqlite_platform.py（一期默认）│  │ engines/mysql/      │
   │ engines/log_files.py  │  │  文档行 DDL + 泛型仓库 + WAL         │  │  connection.py      │
   │ （兼容选项）           │  │ engines/migrate_json.py（引擎无关）  │  │  repos.py           │
   └───────────────────────┘  └──────────────────────────────────────┘  └─────────────────────┘

   检查点轴（独立切换）：
   storage/checkpoints.py: SqliteProjectBackend（现行为：每项目 store.db）
   services/checkpoint_registry.py: ProjectCheckpoints(projects, backend=…)  ← 公共接口不变
```

**引擎选择规则（`build_platform_storage` 内部逻辑）：**

```
STORAGE_DSN 留空？
├─ 是 → create_app 有任一路径覆盖？
│        ├─ 有 → json-files 引擎（兼容：与改造前逐字节一致，现有测试全部走这条）
│        └─ 无 → sqlite 引擎（一期默认：root/platform.db）
└─ 否 → 按 DSN scheme 分发：json / sqlite / mysql（未注册 → StorageEngineError）
```

## 涉及的数据与落点

| 数据 | 现状（JSON 文件） | 一期默认（SQLite `platform.db`） | `STORAGE_DSN=mysql://` |
|---|---|---|---|
| 模型/能力/记忆/知识库配置 | `~/.AiTester/*.json`（4 份） | `app_config` 行 `namespace='model_config'` 等 | 同（MySQL `app_config` 表） |
| 设备台账 | `~/.AiTester/devices.json` | `app_config` 行 `namespace='devices'` | 同 |
| 项目台账 | `~/.AiTester/projects.json` | `app_config` 行 `namespace='projects'` | 同 |
| 测试项目台账 | `~/.AiTester/test_projects.json` | `app_config` 行 `namespace='test_projects'` | 同 |
| 部署记录 / 测试执行记录 | `~/.AiTester/{deploy,test_runs}/records.json` | `app_config` 行 `namespace='deploy_records'` / `'test_run_records'` | 同 |
| 部署日志 / 测试执行日志 | `~/.AiTester/*/logs/<id>.log` | `logs` 分块行 `(scope='deploy', log_key=task_id, chunk_id)` 等 | 同（LONGTEXT 分块） |
| 库结构版本 | 无（JSON 无此概念） | `store_meta` 行 `key='schema_version', value='1'` | 同 |
| 检查点 + 任务表 | `{project.dir}/.AiTester/store.db` | 不变（`CHECKPOINT_DSN` 独立控制，本期仅端口化） | 不变 |

## File Structure

- Create: `backend/src/aitester/storage/ports.py` —— 引擎中立端口：`ConfigRepository`、`LogStore`、`TaskStoreProtocol`、`ProjectStoreBackend`
- Create: `backend/src/aitester/storage/engines/__init__.py` —— `PlatformStorage`、`StoragePaths`、`StorageEngineError`、`register_engine`、`build_platform_storage`
- Create: `backend/src/aitester/storage/engines/log_files.py` —— `FileLogStore`（现有落盘日志行为抽成端口实现，JSON 引擎件）
- Create: `backend/src/aitester/storage/engines/json_files.py` —— JSON 文件引擎 bundle 工厂 + 注册
- Create: `backend/src/aitester/storage/engines/sqlite_platform.py` —— **SQLite 平台引擎（一期默认）**：DDL + 泛型仓库 + bundle 工厂 + 注册
- Create: `backend/src/aitester/storage/engines/migrate_json.py` —— **引擎无关**的 JSON 存量幂等迁移器（走端口写目标引擎）
- Create: `backend/src/aitester/storage/engines/mysql/__init__.py` —— MySQL bundle 工厂 + 注册
- Create: `backend/src/aitester/storage/engines/mysql/connection.py` —— DSN 解析、连接、DDL
- Create: `backend/src/aitester/storage/engines/mysql/repos.py` —— 泛型仓库（与 SQLite 版同构）
- Create: `backend/src/aitester/storage/checkpoints.py` —— `ProjectStoreBackend` 协议的 SQLite 实现（从 `checkpoint_registry` 搬家）+ `build_checkpoint_backend()`
- Modify: `backend/src/aitester/storage/json_config_repo.py` —— 协议定义改为从 `ports` import 的类型别名
- Modify: `backend/src/aitester/storage/__init__.py` —— 聚合导出端口与新符号 + 引擎注册 import
- Modify: `backend/src/aitester/services/deploy.py` —— 构造器加 `repo`/`log_store` 注入，日志读写走 `LogStore`
- Modify: `backend/src/aitester/services/autotest_run.py` —— 同上
- Modify: `backend/src/aitester/services/checkpoint_registry.py` —— `ProjectCheckpoints` 注入 `ProjectStoreBackend`，SQLite 方言下沉
- Modify: `backend/src/aitester/storage/ports.py` —— `ProjectStoreBackend.list_thread_ids` 签名改为 `(project_id, project_dir)`（不再把 saver 交给后端窥探）
- Modify: `backend/tests/conftest.py` —— `_SETTINGS_ENV_VARS` 补 `STORAGE_DSN` / `CHECKPOINT_DSN`，防止机器环境变量把测试接到真库
- Modify: `backend/src/aitester/main.py` —— 装配改走 `build_platform_storage()` / `build_checkpoint_backend()`
- Modify: `backend/src/aitester/config.py` —— 已完成（`storage_dsn` / `checkpoint_dsn`）
- Modify: `backend/pyproject.toml` —— 已完成（`pymysql>=1.1`）
- Modify: `backend/.env.example` —— 注释更新为一期默认 SQLite 语义
- Test: `backend/tests/test_storage_ports.py`、`backend/tests/test_engine_registry.py`、`backend/tests/test_sqlite_engine.py`、`backend/tests/test_sqlite_default_wiring.py`、`backend/tests/test_mysql_infra.py`、`backend/tests/test_mysql_integration.py`、`backend/tests/test_mysql_wiring.py`、`backend/tests/test_checkpoint_backend.py`

---

### Task 1: 存储端口层 ports.py（协议上移 + 兼容别名）

**Files:**
- Create: `backend/src/aitester/storage/ports.py`
- Modify: `backend/src/aitester/storage/json_config_repo.py`（协议定义改为别名 import）
- Modify: `backend/src/aitester/storage/__init__.py`（导出 `ConfigRepository`）
- Test: `backend/tests/test_storage_ports.py`

**Interfaces:**
- Consumes: 无（首个任务）
- Produces:
  - `class ConfigRepository(Protocol)`：`load() -> dict[str, Any] | None` / `save(config: dict[str, Any]) -> None`
  - `class LogStore(Protocol)`：`append(key: str, text: str) -> None` / `read(key: str) -> str` / `delete(key: str) -> None`
  - `class TaskStoreProtocol(Protocol)`：`start / mark_running / mark_waiting / finish / abandon / update_session / get / unfinished / list_by_session / prune_finished`（与 `storage/task_store.py` 的 `TaskStore` 公共方法面一致）
  - `class ProjectStoreBackend(Protocol)`：`open_saver(project_id, project_dir) -> BaseCheckpointSaver` / `open_tasks(project_id, project_dir) -> TaskStoreProtocol` / `list_thread_ids(project_id, project_dir) -> list[str]` / `close_saver(saver) -> None` / `close() -> None`
  - 兼容别名：`aitester.storage.json_config_repo.JsonConfigRepository = ConfigRepository`（服务层 12 处旧 import 零改动）

- [ ] **Step 1: 写端口层的失败测试**

`backend/tests/test_storage_ports.py`：

```python
"""端口层：协议是结构化的（Protocol），测试用「现有实现满足协议」来钉住契约。"""
from pathlib import Path

from aitester.storage import FileJsonConfigRepository, JsonConfigRepository
from aitester.storage.ports import ConfigRepository, LogStore, TaskStoreProtocol


class _LogStoreStub:
    def append(self, key: str, text: str) -> None: ...
    def read(self, key: str) -> str: ...
    def delete(self, key: str) -> None: ...


class _TaskStoreStub:
    def start(self, *a, **k) -> None: ...
    def mark_running(self, task_id: str) -> None: ...
    def mark_waiting(self, task_id: str, *, prefix_text: str, steps: list, queue: list) -> None: ...
    def finish(self, task_id: str, status: str, error: str = "") -> int: return 0
    def abandon(self, task_id: str, error: str) -> int: return 0
    def update_session(self, task_id: str, session_id: str) -> None: ...
    def get(self, task_id: str): return None
    def unfinished(self, project_id: str) -> list: return []
    def list_by_session(self, session_id: str) -> list: return []
    def prune_finished(self, project_id: str, retention_days: int = 30, now_ms: int | None = None) -> int: return 0


def test_file_json_repo_satisfies_config_repository(tmp_path: Path):
    repo = FileJsonConfigRepository(tmp_path / "c.json")
    assert repo.load() is None
    repo.save({"version": 1})
    assert repo.load() == {"version": 1}
    _: ConfigRepository = repo  # 结构化协议：赋值即静态检查


def test_legacy_alias_is_engine_neutral_protocol():
    # 服务层 12 处 import 的旧名必须继续可用，且指向引擎中立协议
    assert JsonConfigRepository is ConfigRepository


def test_log_store_protocol_shape():
    store: LogStore = _LogStoreStub()  # 结构匹配即可替换


def test_task_store_protocol_shape():
    tasks: TaskStoreProtocol = _TaskStoreStub()
    assert tasks.unfinished("p") == []
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_storage_ports.py -v`
Expected: FAIL（`ModuleNotFoundError: aitester.storage.ports`）

- [ ] **Step 3: 实现 ports.py**

`backend/src/aitester/storage/ports.py`：

```python
"""引擎中立端口：服务层只依赖这里，任何数据库引擎都作为端口实现插入。

三条端口对应三类数据形态：
- ``ConfigRepository``：整文档读写（load/save dict）。全部 9 个配置/台账/记录
  服务都是「内存持全量、变更即整存」，整文档协议对 JSON 文件零成本，对关系库
  是单行 upsert——平台数据量为个位到千行级，不需要更细粒度。
- ``LogStore``：按 key 追加/整读/删除一段日志文本（key = run_id / task_id）。
- ``ProjectStoreBackend``：智能体运行数据后端（LangGraph 检查点 + 任务表）。
  同时收 ``project_dir``（SQLite 靠目录隔离）与 ``project_id``（PG 靠 schema
  隔离），端口不预知引擎的隔离策略。

新引擎接入步骤见 docs/superpowers/plans/2026-12-01-storage-engine-abstraction.md
的「存储扩展指南」。
"""

from __future__ import annotations

from typing import Any, Protocol

from langgraph.checkpoint.base import BaseCheckpointSaver


class ConfigRepository(Protocol):
    """整文档配置仓库：load 返回 None 表示「从未写过」（文件不存在/行不存在）。"""

    def load(self) -> dict[str, Any] | None: ...

    def save(self, config: dict[str, Any]) -> None: ...


class LogStore(Protocol):
    """按 key 追加/整读/删除一段日志文本。read 对不存在的 key 返回空串。"""

    def append(self, key: str, text: str) -> None: ...

    def read(self, key: str) -> str: ...

    def delete(self, key: str) -> None: ...


class TaskStoreProtocol(Protocol):
    """业务任务表：重启后待批卡的调度源。方法面与 storage/task_store.TaskStore 一致。"""

    def start(
        self, task_id: str, session_id: str, agent_id: str,
        project_id: str, perm_mode: str, request: str,
    ) -> None: ...

    def mark_running(self, task_id: str) -> None: ...

    def mark_waiting(
        self, task_id: str, *, prefix_text: str,
        steps: list[dict[str, Any]], queue: list[dict[str, Any]],
    ) -> None: ...

    def finish(self, task_id: str, status: str, error: str = "") -> int: ...

    def abandon(self, task_id: str, error: str) -> int: ...

    def update_session(self, task_id: str, session_id: str) -> None: ...

    def get(self, task_id: str) -> Any: ...

    def unfinished(self, project_id: str) -> list[Any]: ...

    def list_by_session(self, session_id: str) -> list[Any]: ...

    def prune_finished(
        self, project_id: str, retention_days: int = 30,
        now_ms: int | None = None,
    ) -> int: ...


class ProjectStoreBackend(Protocol):
    """智能体存储后端：检查点 saver 与任务表的引擎工厂。

    ``list_thread_ids`` 单独成方法：LangGraph 没有「列出全部线程」的公共 API，
    孤儿线程清理必须查储层内部表——表名与连接方式是引擎方言（SQLite 查
    ``checkpoints``/``writes``，PG 查 ``checkpoints``/``checkpoint_writes``），
    必须由后端实现提供。**该方法接收 ``project_id, project_dir`` 而非 saver**：
    后端自开连接查方言表，不去窥探 saver 对象的内部属性（``saver.conn``/``saver.lock``
    是 SQLite saver 的私有结构，换成其它引擎就不存在）。
    """

    def open_saver(
        self, project_id: str, project_dir: str
    ) -> BaseCheckpointSaver: ...

    def open_tasks(
        self, project_id: str, project_dir: str
    ) -> TaskStoreProtocol: ...

    def list_thread_ids(self, project_id: str, project_dir: str) -> list[str]: ...

    def close_saver(self, saver: BaseCheckpointSaver) -> None: ...

    def close(self) -> None: ...
```

- [ ] **Step 4: json_config_repo.py 协议上移**

`backend/src/aitester/storage/json_config_repo.py` 删除协议定义（`class JsonConfigRepository(Protocol)` 整段），文件头 import 区补 `from aitester.storage.ports import ConfigRepository`，并删掉不再使用的 `Protocol` import，在原位置放：

```python
# 协议已上移到 ports.py（引擎中立）；旧名保留为类型别名，服务层 12 处 import 零改动
JsonConfigRepository = ConfigRepository
```

同文件定义统一仓库异常（JSON 引擎同样遵守 Global Constraints 的错误契约），`FileJsonConfigRepository.load()` 文件不存在 → `None`；存在但 JSON 损坏 → 抛 `ConfigStorageError`（不静默返回 None）：

```python
class ConfigStorageError(RuntimeError):
    """配置读写失败，detail 面向用户且含定位信息（文件路径 / namespace），不含 DSN 密码。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail
```

- [ ] **Step 5: storage/__init__.py 导出端口**

import 区补 `from aitester.storage.ports import ConfigRepository, LogStore, ProjectStoreBackend, TaskStoreProtocol`，`__all__` 补这四个名字；`json_config_repo` 的 import 区补 `ConfigStorageError`，`__all__` 一并导出（Task 4 的 SQLite 引擎与 Task 5 的 MySQL 引擎都从包根拿它）。模块 docstring 改为：

```python
"""存储层：引擎中立端口（ports）+ JSON 文件/SQLite 现实现 + 引擎注册表（engines）。"""
```

- [ ] **Step 6: 运行端口测试**

Run: `cd backend && uv run pytest tests/test_storage_ports.py -v`
Expected: PASS（4 个用例）

- [ ] **Step 7: 全量回归（协议上移不得破坏任何现有 import）**

Run: `cd backend && uv run pytest -q`
Expected: 与改造前相同的通过数（新增 4 个用例）

- [ ] **Step 8: Commit**

```bash
git add backend/src/aitester/storage/ports.py backend/src/aitester/storage/json_config_repo.py backend/src/aitester/storage/__init__.py backend/tests/test_storage_ports.py
git commit -m "refactor(storage): 协议上移为引擎中立端口 ConfigRepository/LogStore/ProjectStoreBackend，旧名保留别名"
```

---

### Task 2: LogStore 端口落地——FileLogStore + 两个服务注入 repo/log_store

**Files:**
- Create: `backend/src/aitester/storage/engines/__init__.py`（本任务只放包骨架 docstring，注册表 Task 3 再加）
- Create: `backend/src/aitester/storage/engines/log_files.py`
- Modify: `backend/src/aitester/storage/__init__.py`（导出 `FileLogStore`）
- Modify: `backend/src/aitester/services/deploy.py`（`__init__`、`_append`、`read_log`，删 `self._log_dir`）
- Modify: `backend/src/aitester/services/autotest_run.py`（`__init__`、`_append`、`read_log`、`_delete_log`，删 `self._log_dir`）
- Test: `backend/tests/test_storage_ports.py`（追加 FileLogStore 行为用例）；现有 `tests/test_log_scaling.py`、`tests/test_api_deploy.py`、`tests/test_api_test_runs.py` 作为等价性回归

**Interfaces:**
- Consumes: Task 1 的 `LogStore`/`ConfigRepository` 协议
- Produces:
  - `class FileLogStore`：`__init__(root: Path | None)`；实现 `LogStore`；`root=None` 时三方法全为空操作（与旧 `_log_dir=None` 行为一致）
  - `DeployService.__init__(..., *, repo: ConfigRepository | None = None, log_store: LogStore | None = None)`（仅关键字参数）
  - `TestRunService.__init__(..., *, repo: ConfigRepository | None = None, log_store: LogStore | None = None)`

- [ ] **Step 1: engines 包骨架 + FileLogStore**

`backend/src/aitester/storage/engines/__init__.py`（本任务仅包 docstring）：

```python
"""存储引擎包：每个引擎一个自包含单元，实现 storage.ports 的端口。

接入新引擎 = 在本包下新增模块/子包 + ``register_engine(scheme, factory)`` 注册，
服务层与 main.py 零改动（注册表与 bundle 定义见 __init__，Task 3 引入）。
"""
```

`backend/src/aitester/storage/engines/log_files.py`：

```python
"""文件日志引擎件：``<root>/<key>.log``，与旧内联落盘行为逐字节一致。

append 时 mkdir -p 并 UTF-8 追加；read 用 errors="replace" 容错；delete 缺文件不抛。
root 为 None 时全部空操作（与旧 ``_log_dir=None`` 的行为一致）。
"""

from __future__ import annotations

from pathlib import Path


class FileLogStore:
    """落盘 ``<root>/<key>.log``，实现 ports.LogStore。"""

    def __init__(self, root: Path | None) -> None:
        self._root = root

    def _path(self, key: str) -> Path | None:
        return self._root / f"{key}.log" if self._root is not None else None

    def append(self, key: str, text: str) -> None:
        path = self._path(key)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(text)

    def read(self, key: str) -> str:
        path = self._path(key)
        if path is None or not path.exists():
            return ""
        return path.read_text(encoding="utf-8", errors="replace")

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path is not None:
            path.unlink(missing_ok=True)
```

- [ ] **Step 2: 追加 FileLogStore 行为测试**

`backend/tests/test_storage_ports.py` 追加（import 区补 `from aitester.storage import FileLogStore`）：

```python
def test_file_log_store_round_trip(tmp_path: Path):
    store = FileLogStore(tmp_path / "logs")
    assert store.read("tr_x") == ""            # 不存在的 key → 空串
    store.append("tr_x", "first\n")
    store.append("tr_x", "second\n")
    assert store.read("tr_x") == "first\nsecond\n"
    assert (tmp_path / "logs" / "tr_x.log").read_text(encoding="utf-8") == "first\nsecond\n"
    store.delete("tr_x")
    store.delete("tr_x")                        # 重复删不抛
    assert store.read("tr_x") == ""


def test_file_log_store_none_root_is_noop():
    store = FileLogStore(None)
    store.append("k", "text")                   # 不落盘不抛
    assert store.read("k") == ""
    store.delete("k")
```

Run: `cd backend && uv run pytest tests/test_storage_ports.py -v`
Expected: PASS（6 个用例）

- [ ] **Step 3: storage/__init__.py 导出 FileLogStore**

import 区补 `from aitester.storage.engines.log_files import FileLogStore`，`__all__` 补 `"FileLogStore"`。

- [ ] **Step 4: deploy.py 改走端口**

`backend/src/aitester/services/deploy.py`：

1. import 行 `from aitester.storage import FileJsonConfigRepository` 改为：

```python
from aitester.storage import (
    ConfigRepository,
    FileJsonConfigRepository,
    FileLogStore,
    LogStore,
)
```

2. `DeployService.__init__` 签名（`pkgs_domain` 之后）加仅关键字参数 `repo: ConfigRepository | None = None, log_store: LogStore | None = None`，并把

```python
        self._deploy_dir = deploy_dir
        self._repo = (
            FileJsonConfigRepository(deploy_dir / "records.json")
            if deploy_dir is not None
            else None
        )
        self._log_dir = deploy_dir / "logs" if deploy_dir is not None else None
```

替换为：

```python
        # 注入优先（引擎 bundle）；默认保持 deploy_dir/records.json + logs/
        self._repo = repo
        if self._repo is None and deploy_dir is not None:
            self._repo = FileJsonConfigRepository(deploy_dir / "records.json")
        self._logs: LogStore = (
            log_store if log_store is not None
            else FileLogStore(deploy_dir / "logs" if deploy_dir is not None else None)
        )
```

（`self._deploy_dir` / `self._log_dir` 一并删除——改造后全文无任何引用。）

3. `read_log` 里的磁盘回读分支（`text = ""` 起三行）替换为：

```python
            text = self._logs.read(task_id)
```

4. `_append` 里的落盘分支（`task.append_log(clean)` 之后四行）替换为：

```python
            task.append_log(clean)
            self._logs.append(task.task_id, clean)
```

- [ ] **Step 5: autotest_run.py 改走端口**

`backend/src/aitester/services/autotest_run.py`：

1. import 行改法同 deploy.py（四个名字）。
2. `TestRunService.__init__` 签名（`timeout` 参数之前）加仅关键字参数 `repo: ConfigRepository | None = None, log_store: LogStore | None = None`，`self._repo` / `self._log_dir` 两段赋值替换方式与 deploy.py 完全相同（默认 `run_dir / "records.json"` + `run_dir / "logs"`）。
3. `read_log` 的磁盘回读分支替换为 `text = self._logs.read(run_id)`（保留原注释「进程重启后记录只剩持久化日志：只读一次，按字符偏移切片」）。
4. `_append` 的落盘分支替换为 `run.append_log(clean)` + `self._logs.append(run.run_id, clean)`。
5. `_delete_log` 整个方法体替换为：

```python
    def _delete_log(self, run_id: str) -> None:
        self._logs.delete(run_id)
```

（改完用 Grep 搜两个文件里的 `_log_dir`，必须零残留。）

- [ ] **Step 6: 等价性回归**

Run: `cd backend && uv run pytest tests/test_storage_ports.py tests/test_log_scaling.py tests/test_api_deploy.py tests/test_api_test_runs.py -v`
Expected: 全部 PASS（后三个文件断言 `.log` 文件与 `records.json` 的落盘行为，证明默认路径逐字节等价）

- [ ] **Step 7: 全量回归**

Run: `cd backend && uv run pytest -q`
Expected: 通过数只增不减（较 Task 1 新增 2 个 FileLogStore 用例）

- [ ] **Step 8: Commit**

```bash
git add backend/src/aitester/storage/__init__.py backend/src/aitester/storage/engines/__init__.py backend/src/aitester/storage/engines/log_files.py backend/src/aitester/services/deploy.py backend/src/aitester/services/autotest_run.py backend/tests/test_storage_ports.py
git commit -m "refactor(storage): 执行/部署日志抽成 LogStore 端口，deploy/testrun 服务支持 repo/log_store 注入，默认行为不变"
```

---

### Task 3: 平台存储引擎注册表 + JSON 引擎 + main.py 装配切换（等价性关口）

> 本任务结束时默认引擎仍是 JSON（空 DSN 一律走 JSON），先保证「走工厂装配」这一重构本身零回归；Task 4 才实现 SQLite 引擎并翻转默认规则。

**Files:**
- Modify: `backend/src/aitester/storage/engines/__init__.py`（注册表 + bundle）
- Create: `backend/src/aitester/storage/engines/json_files.py`
- Modify: `backend/src/aitester/storage/__init__.py`（导出 `PlatformStorage`/`StoragePaths`/`build_platform_storage`/`register_engine`/`StorageEngineError`）
- Modify: `backend/src/aitester/main.py`
- Test: `backend/tests/test_engine_registry.py`、`backend/tests/test_sqlite_default_wiring.py`（本任务先建「空 DSN → JSON」基线用例；默认规则翻转用例 Task 4 再改）

**Interfaces:**
- Consumes: Task 1 端口、Task 2 `FileLogStore` 与服务注入参数
- Produces:
  - `@dataclass(frozen=True) class StoragePaths`：9 个 `Path | None` 字段——`model_config_path, capability_config_path, projects_path, devices_path, deploy_dir, test_projects_path, test_runs_dir, memory_config_path, knowledge_config_path`（与 `create_app` 参数一一对应，`automation_root` 不进 bundle；JSON 引擎消费，其他引擎只用来判定「是否有路径覆盖」）
  - `@dataclass(frozen=True) class PlatformStorage`：字段 `engine: str`、`model_config/capability_config/projects/devices/test_projects/memory_config/knowledge_config/deploy_records/test_run_records: ConfigRepository`、`deploy_logs/test_run_logs: LogStore`、`close: Callable[[], None]`
  - `class StorageEngineError(RuntimeError)`：属性 `detail: str`
  - `EngineFactory = Callable[[str, Path, StoragePaths], PlatformStorage]`（参数：dsn、数据根目录、路径覆盖）
  - `def register_engine(scheme: str, factory: EngineFactory) -> None`
  - `def build_platform_storage(dsn: str, root: Path, paths: StoragePaths | None = None) -> PlatformStorage`：本任务版本——dsn 空 → `json-files`；否则按 scheme（`dsn.split(":", 1)[0].lower()`）查注册表，未注册抛 `StorageEngineError`（列出已注册 scheme）；工厂异常包成 `StorageEngineError`（不泄露密码）。**Task 4 会在这里加入「空 DSN + 无路径覆盖 → sqlite」的默认规则。**

- [ ] **Step 1: 写注册表的失败测试**

`backend/tests/test_engine_registry.py`：

```python
"""引擎注册表：scheme 分发、bundle 字段装配、未知引擎报错。不依赖真库。"""
from pathlib import Path

import pytest

from aitester.storage import (
    FileJsonConfigRepository,
    FileLogStore,
    StorageEngineError,
    StoragePaths,
    build_platform_storage,
    register_engine,
)
from aitester.storage.engines import PlatformStorage


def _paths(tmp_path: Path) -> StoragePaths:
    return StoragePaths(
        model_config_path=tmp_path / "m.json",
        capability_config_path=tmp_path / "c.json",
        projects_path=tmp_path / "projects.json",
        devices_path=tmp_path / "devices.json",
        deploy_dir=tmp_path / "deploy",
        test_projects_path=tmp_path / "test_projects.json",
        test_runs_dir=tmp_path / "test_runs",
        memory_config_path=tmp_path / "memory.json",
        knowledge_config_path=tmp_path / "kb.json",
    )


def test_empty_dsn_with_overrides_builds_json_engine(tmp_path: Path):
    bundle = build_platform_storage("", tmp_path, _paths(tmp_path))
    assert bundle.engine == "json-files"
    assert isinstance(bundle.model_config, FileJsonConfigRepository)
    assert isinstance(bundle.deploy_logs, FileLogStore)
    assert bundle.deploy_logs.read("nope") == ""      # LogStore 端口可用
    bundle.devices.save({"version": 1, "devices": []})
    assert (tmp_path / "devices.json").exists()       # 路径覆盖生效
    bundle.close()                                     # JSON 引擎 close 是 no-op


def test_json_engine_defaults_without_overrides(tmp_path: Path):
    bundle = build_platform_storage("json://", tmp_path, None)  # 显式 JSON
    bundle.projects.save({"version": 1, "projects": []})
    assert (tmp_path / "projects.json").exists()       # 无覆盖 → root 下默认名
    bundle.deploy_records.save({"version": 1, "records": []})
    assert (tmp_path / "deploy" / "records.json").exists()
    bundle.test_run_logs.append("tr_x", "hi")
    assert (tmp_path / "test_runs" / "logs" / "tr_x.log").read_text(encoding="utf-8") == "hi"


def test_unknown_scheme_rejected(tmp_path: Path):
    with pytest.raises(StorageEngineError, match="mongodb"):
        build_platform_storage("mongodb://u:p@h/db", tmp_path, _paths(tmp_path))


def test_register_engine_dispatch(tmp_path: Path):
    built = {}

    def fake_engine(dsn: str, root: Path, paths: StoragePaths) -> PlatformStorage:
        built["args"] = (dsn, root, paths)
        return build_platform_storage("json://", root, paths)  # 复用 JSON bundle 占位

    register_engine("test-fake", fake_engine)
    bundle = build_platform_storage("test-fake://whatever", tmp_path, _paths(tmp_path))
    assert bundle.engine == "json-files"
    assert built["args"][0] == "test-fake://whatever"
    assert built["args"][1] == tmp_path
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_engine_registry.py -v`
Expected: FAIL（ImportError：`StoragePaths` 等未定义）

- [ ] **Step 3: 实现注册表与 JSON 引擎**

`backend/src/aitester/storage/engines/__init__.py` 整体替换为：

```python
"""存储引擎包：每个引擎一个自包含单元，实现 storage.ports 的端口。

接入新引擎 = 在本包下新增模块/子包 + ``register_engine(scheme, factory)`` 注册，
服务层与 main.py 零改动。``build_platform_storage`` 按 DSN scheme 分发——
``json://`` = JSON 文件（兼容选项），``sqlite://`` = SQLite 平台库（一期默认），
``mysql://`` = MySQL；未来 ``postgresql://`` = PG（见存储扩展指南）。
"""

from __future__ import annotations

from dataclasses import astuple, dataclass
from pathlib import Path
from typing import Callable

from aitester.storage.ports import ConfigRepository, LogStore


@dataclass(frozen=True)
class StoragePaths:
    """JSON 引擎的路径覆盖（与 create_app 参数一一对应）。

    其他引擎不消费具体路径，只据此判定「调用方是否显式指定了 JSON 布局」——
    空路径覆盖 + 空 DSN = 生产默认（SQLite 平台库），有覆盖 = 测试/兼容（JSON）。
    """

    model_config_path: Path | None = None
    capability_config_path: Path | None = None
    projects_path: Path | None = None
    devices_path: Path | None = None
    deploy_dir: Path | None = None
    test_projects_path: Path | None = None
    test_runs_dir: Path | None = None
    memory_config_path: Path | None = None
    knowledge_config_path: Path | None = None


@dataclass(frozen=True)
class PlatformStorage:
    """平台数据的全部仓库：main.py 只消费这个 bundle，不接触引擎具体类。"""

    engine: str
    model_config: ConfigRepository
    capability_config: ConfigRepository
    projects: ConfigRepository
    devices: ConfigRepository
    test_projects: ConfigRepository
    memory_config: ConfigRepository
    knowledge_config: ConfigRepository
    deploy_records: ConfigRepository
    deploy_logs: LogStore
    test_run_records: ConfigRepository
    test_run_logs: LogStore
    close: Callable[[], None]


class StorageEngineError(RuntimeError):
    """存储引擎装配失败，detail 面向用户且不含 DSN 密码。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


EngineFactory = Callable[[str, Path, StoragePaths], PlatformStorage]

_ENGINES: dict[str, EngineFactory] = {}


def register_engine(scheme: str, factory: EngineFactory) -> None:
    """注册引擎工厂。scheme 为 DSN 前缀（小写），如 ``sqlite``、``mysql``。"""
    _ENGINES[scheme.lower()] = factory


def build_platform_storage(
    dsn: str, root: Path, paths: StoragePaths | None = None
) -> PlatformStorage:
    dsn = (dsn or "").strip()
    paths = paths or StoragePaths()
    root = Path(root)
    if not dsn:
        # 一期默认规则（Task 4 接入 sqlite 引擎后启用）：
        #   无路径覆盖 → sqlite 平台库；有覆盖（测试/兼容）→ json-files。
        # 本任务（Task 3）先全部走 json-files，保证装配重构零回归。
        has_override = any(v is not None for v in astuple(paths))
        scheme = "json-files" if has_override else "json-files"  # Task 4 翻转此处
    else:
        scheme = dsn.split(":", 1)[0].lower()
    factory = _ENGINES.get(scheme)
    if factory is None:
        known = ", ".join(sorted(_ENGINES)) or "（无）"
        raise StorageEngineError(
            f"不支持的存储引擎 DSN：{scheme}（可用引擎：{known}）"
        )
    try:
        return factory(dsn, root, paths)
    except StorageEngineError:
        raise
    except Exception as exc:
        raise StorageEngineError(f"存储引擎初始化失败（{type(exc).__name__}）：{exc}") from exc


# 默认引擎在此注册；sqlite/mysql 引擎由各自模块注册（import 即注册）
from aitester.storage.engines import json_files as _json_files  # noqa: E402,F401
```

`backend/src/aitester/storage/engines/json_files.py`：

```python
"""JSON 文件引擎（兼容选项）：与改造前的落盘行为逐字节一致。

七份单文档配置 + 三份实体台账落 JSON 文件，执行/部署记录落各自 records.json，
日志落 logs/<key>.log。空 DSN + 有路径覆盖（测试）或显式 ``json://`` 时走这里。
"""

from __future__ import annotations

from pathlib import Path

from aitester.storage.engines import (
    EngineFactory,
    PlatformStorage,
    StoragePaths,
    register_engine,
)
from aitester.storage.engines.log_files import FileLogStore
from aitester.storage.json_config_repo import FileJsonConfigRepository


def _repo(explicit: Path | None, default: Path) -> FileJsonConfigRepository:
    return FileJsonConfigRepository(explicit or default)


def json_files_engine(dsn: str, root: Path, paths: StoragePaths) -> PlatformStorage:
    deploy_dir = paths.deploy_dir or root / "deploy"
    test_runs_dir = paths.test_runs_dir or root / "test_runs"
    return PlatformStorage(
        engine="json-files",
        model_config=_repo(paths.model_config_path, root / "model_config.json"),
        capability_config=_repo(
            paths.capability_config_path, root / "capability_config.json"
        ),
        projects=_repo(paths.projects_path, root / "projects.json"),
        devices=_repo(paths.devices_path, root / "devices.json"),
        test_projects=_repo(paths.test_projects_path, root / "test_projects.json"),
        memory_config=_repo(paths.memory_config_path, root / "memory_config.json"),
        knowledge_config=_repo(paths.knowledge_config_path, root / "knowledge_config.json"),
        deploy_records=FileJsonConfigRepository(deploy_dir / "records.json"),
        deploy_logs=FileLogStore(deploy_dir / "logs"),
        test_run_records=FileJsonConfigRepository(test_runs_dir / "records.json"),
        test_run_logs=FileLogStore(test_runs_dir / "logs"),
        close=lambda: None,
    )


register_engine("json-files", json_files_engine)
register_engine("json", json_files_engine)
```

注意循环 import：`engines/__init__.py` 尾部 import `json_files`，而 `json_files` 又 `from aitester.storage.engines import ...`——Python 允许（尾部 import 时 `engines` 模块已初始化完注册表所需符号）。若启动报部分初始化错误，把 `json_files` 需要的名字改为从定义处直接 import；以实际运行为准修正。

- [ ] **Step 4: storage/__init__.py 导出**

import 区补：

```python
from aitester.storage.engines import (
    PlatformStorage,
    StorageEngineError,
    StoragePaths,
    build_platform_storage,
    register_engine,
)
```

`__all__` 补这五个名字。

- [ ] **Step 5: 运行注册表测试**

Run: `cd backend && uv run pytest tests/test_engine_registry.py -v`
Expected: PASS（4 个用例）

- [ ] **Step 6: main.py 装配切换到 bundle**

`backend/src/aitester/main.py`：

1. import 行 `from aitester.storage import FileJsonConfigRepository` 替换为：

```python
from aitester.storage import StoragePaths, build_platform_storage
```

（`StoragePaths` 已在 Step 4 从包根导出；`main.py` 只依赖包根，不直接 import `storage.engines`。）

2. `create_app` 里，从 `s = settings or get_settings()` 开始到 `knowledge_config = KnowledgeConfigService(...)` 的整段装配替换为：

```python
    s = settings or get_settings()
    root = app_data_dir()      # 现取：测试改 config.APP_DATA_DIR 即可整体改道

    # 唯一装配点：DSN 决定引擎（Task 4 起空 DSN+无覆盖 = SQLite；显式 json:// = JSON；
    # mysql:// = MySQL；未来 postgresql:// = PG）
    storage = build_platform_storage(
        s.storage_dsn,
        root,
        StoragePaths(
            model_config_path=model_config_path,
            capability_config_path=capability_config_path,
            projects_path=projects_path,
            devices_path=devices_path,
            deploy_dir=deploy_dir,
            test_projects_path=test_projects_path,
            test_runs_dir=test_runs_dir,
            memory_config_path=memory_config_path,
            knowledge_config_path=knowledge_config_path,
        ),
    )
    logger.info("平台存储引擎：%s", storage.engine)

    model_config = ModelConfigService(storage.model_config, s)
    capability_config = CapabilityConfigService(
        storage.capability_config, model_config
    )
    project_config = ProjectService(storage.projects)
    # 设备台账：在线状态是读侧现探测，不落库
    device_config = DeviceService(storage.devices)
    # 部署记录 + 日志：经 bundle 注入（JSON 引擎下与原 deploy_dir 行为一致）
    deploy_service = DeployService(
        device_config,
        deploy_dir=deploy_dir or root / "deploy",
        repo=storage.deploy_records,
        log_store=storage.deploy_logs,
    )
    test_projects = TestProjectService(storage.test_projects)
    automation_workspace = WorkspaceService(automation_root or root / "automation")
    test_runs = TestRunService(
        test_projects,
        device_config,
        workspace=automation_workspace,
        run_dir=test_runs_dir or root / "test_runs",
        repo=storage.test_run_records,
        log_store=storage.test_run_logs,
    )
    # 记忆库本身落 ~/.AiTester/mem（不动）；这里只是记忆层配置文档
    memory_config = MemoryConfigService(storage.memory_config, model_config, s)
    memory_service = MemoryService(memory_config, s, model_config)
    knowledge_config = KnowledgeConfigService(storage.knowledge_config, s)
```

（保留原装配段中其他不涉存储的行原样；上面只替换存储相关的构造与注入。）

3. lifespan 的 `finally` 从

```python
        finally:
            memory_service.shutdown()
            checkpoints.close_all()
```

改为：

```python
        finally:
            memory_service.shutdown()
            checkpoints.close_all()
            storage.close()
```

- [ ] **Step 7: 写基线接线测试（Task 4 会改写第一个用例）**

`backend/tests/test_sqlite_default_wiring.py`：

```python
"""create_app 的存储引擎接线：本文件钉住「默认引擎」行为。

Task 3 基线：空 DSN + 有路径覆盖 → JSON 文件（与改造前一致）。
Task 4 翻转：空 DSN + 无路径覆盖 → SQLite platform.db。
"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aitester.config import Settings
from aitester.main import create_app
from aitester.services.device_probe import ProbeResult


class _NoopProbe:
    """测试桩：避免创建设备时真去探测 10.0.0.8 拖慢测试。"""

    async def probe(self, host: str, port: int, user: str, password: str) -> ProbeResult:
        return ProbeResult(False, reason="测试桩不探测")


def _paths(tmp_path: Path) -> dict:
    return dict(
        model_config_path=tmp_path / "m.json",
        capability_config_path=tmp_path / "c.json",
        projects_path=tmp_path / "projects.json",
        devices_path=tmp_path / "devices.json",
        deploy_dir=tmp_path / "deploy",
        test_projects_path=tmp_path / "test_projects.json",
        test_runs_dir=tmp_path / "test_runs",
    )


def test_empty_dsn_with_overrides_keeps_json_files(tmp_path):
    app = create_app(settings=Settings(_env_file=None), **_paths(tmp_path))
    app.state.device_probe = _NoopProbe()
    client = TestClient(app)
    resp = client.post(
        "/api/devices", json={"name": "设备A", "kind": "M50", "addr": "10.0.0.8"}
    )
    assert resp.status_code == 201, resp.text
    stored = json.loads((tmp_path / "devices.json").read_text(encoding="utf-8"))
    assert [d["name"] for d in stored["devices"]] == ["设备A"]
```

- [ ] **Step 8: 运行接线测试**

Run: `cd backend && uv run pytest tests/test_sqlite_default_wiring.py -v`
Expected: PASS（1 个用例——走工厂后 JSON 落盘行为不变）

- [ ] **Step 9: 全量回归（大重构的等价性关口）**

Run: `cd backend && uv run pytest -q`
Expected: 全部通过；`uv run python -c "from aitester.main import app"` 不报错（模块级 `app = create_app()` 在空 DSN + 无覆盖下暂走 JSON，Task 4 起改走 SQLite）

- [ ] **Step 10: 架构约束校验**

用 Grep 工具搜 `backend/src/aitester/services`、`backend/src/aitester/interaction`、`backend/src/aitester/knowledge` 下 `storage\.engines|pymysql|sqlite3`，期望零匹配（`main.py` 不在校验范围，它是唯一装配点）。

- [ ] **Step 11: Commit**

```bash
git add backend/src/aitester/storage/__init__.py backend/src/aitester/storage/engines/__init__.py backend/src/aitester/storage/engines/json_files.py backend/src/aitester/main.py backend/tests/test_engine_registry.py backend/tests/test_sqlite_default_wiring.py
git commit -m "refactor(storage): 平台存储引擎注册表——DSN 按 scheme 分发，main.py 只消费 PlatformStorage bundle，JSON 引擎行为等价"
```

---

### Task 4: SQLite 平台引擎（一期默认）+ 引擎无关迁移器 + 默认规则翻转

> 本任务是一期的核心交付：默认引擎从 JSON 翻转为 SQLite（`root/platform.db`），开箱即用关系库。迁移器写成引擎无关（读 JSON → 往 bundle 端口写），Task 5 的 MySQL 引擎直接复用。

**Files:**
- Create: `backend/src/aitester/storage/engines/sqlite_platform.py`
- Create: `backend/src/aitester/storage/engines/migrate_json.py`
- Modify: `backend/src/aitester/storage/engines/__init__.py`（翻转空 DSN 默认规则 + 尾部 import 注册 + `PlatformStorage.close` 改字段 + `StorageEngineError.detail`）
- Modify: `backend/src/aitester/config.py`（注释措辞「首次启动时」）
- Modify: `backend/.env.example`（STORAGE_DSN 注释重写为一期默认 SQLite 语义）
- Modify: `backend/tests/conftest.py`（`_SETTINGS_ENV_VARS` 补 `STORAGE_DSN` / `CHECKPOINT_DSN`）
- Modify: `backend/tests/test_sqlite_default_wiring.py`（追加 3 个默认引擎用例）
- Modify: `backend/tests/test_api_projects.py`（改写 `test_default_config_lives_in_home_app_dir` 为 platform.db 断言）
- Test: `backend/tests/test_sqlite_engine.py`

**Interfaces:**
- Consumes: Task 3 的注册表 / bundle / `StoragePaths`
- Produces:
  - `sqlite_platform`（模块内符号，不导出到 `aitester.storage` 包根——消费者只看端口）：
    - `class _Conn`：单连接 + `threading.Lock` 串行化（`check_same_thread=False`，与项目库 `open_store` 同款策略）+ `isolation_level=None`（autocommit，单行 upsert 天然原子）+ WAL + busy_timeout + 建表 DDL + `_ensure_schema_version()`（写/校验 `store_meta.schema_version`）；`execute(sql, params) -> Cursor`；`close()`
    - `class SqliteConfigRepository(conn, namespace)`：实现 `ConfigRepository`。`save` = 单行 upsert（`INSERT ... ON CONFLICT(namespace) DO UPDATE SET doc = excluded.doc`），doc 整文档 `json.dumps(ensure_ascii=False)`；`load` = 单行读：**行缺失返回 `None`；行存在但 JSON 损坏 / 非 dict → 抛 `ConfigStorageError`（带 namespace，不静默返回 None）**
    - `class SqliteLogStore(conn, scope)`：实现 `LogStore`。**分块行**：`append` = 纯 INSERT（`logs(chunk_id INTEGER PRIMARY KEY AUTOINCREMENT, scope, log_key, content)`）；`read` = `ORDER BY chunk_id` 拼接，缺失返回空串；`delete` = 按 `(scope, log_key)` 整组删除，幂等
    - `def sqlite_engine(dsn, root, paths) -> PlatformStorage`：解析路径 → 开连接建表并校验 schema 版本 → 组 bundle（`engine="sqlite"`，9 槽位 + 2 日志 + `close=conn.close`）→ **构造后立即跑 `migrate_json_store`**（幂等，只填空）→ 返回
    - DSN 路径解析：`sqlite://` 或空 → `root / "platform.db"`；`sqlite:///D:/data.db`（Windows 盘符，strip 三斜杠后多出的前导 `/`）或 `sqlite:///相对路径` → 指定库文件
  - `migrate_json.migrate_json_store(root, paths, storage) -> dict[str, int]`：**引擎无关**——只碰 `Path` 与 bundle 端口（`ConfigRepository.load/save`、`LogStore.read/append`），SQLite/MySQL/未来 PG 共用。返回 `{槽位: 导入条数}`。**目标行损坏时 `load()` 会抛 `ConfigStorageError`：迁移器不吞这个异常（启动即失败，绝不覆盖坏数据）**
- 默认规则翻转：`build_platform_storage` 空 DSN 分支改为「无路径覆盖 → `"sqlite"`；有覆盖 → `"json-files"`」
- 落地注意（评审 R5/R6）：`PlatformStorage.close` 必须是 dataclass 字段而不是类内方法，JSON 引擎传 `close=lambda: None`；`build_platform_storage` 内先 `paths = paths or StoragePaths()` 再 `astuple(paths)`。

- [ ] **Step 1: 写 SQLite 引擎的失败测试**

`backend/tests/test_sqlite_engine.py`：

```python
"""SQLite 平台引擎：文档行 upsert、值保真、日志拼接、迁移幂等、schema/错误契约。本地文件，无门控。"""
import json
import sqlite3
from pathlib import Path

import pytest

from aitester.storage import ConfigStorageError, StorageEngineError, build_platform_storage


def test_document_upsert_round_trip_and_overwrite(tmp_path: Path):
    bundle = build_platform_storage("sqlite://", tmp_path, None)
    assert bundle.engine == "sqlite"
    doc = {"version": 1, "devices": [
        {"id": "dev_1", "name": "设备A", "kind": "M50", "addr": "10.0.0.8",
         "updated": "2026-12-01 10:00"}]}
    bundle.devices.save(doc)
    assert bundle.devices.load() == doc            # 中文无损
    bundle.devices.save({"version": 1, "devices": []})   # 整文档覆盖
    assert bundle.devices.load() == {"version": 1, "devices": []}
    assert bundle.projects.load() is None          # 其他槽位未写过 = None
    bundle.close()


def test_value_fidelity_none_bool_float(tmp_path: Path):
    bundle = build_platform_storage("sqlite://", tmp_path, None)
    doc = {"version": 1, "records": [
        {"status": "success", "finished_at": None, "exit_code": None,
         "started_at": 1764528000.25, "flag": True}]}
    bundle.deploy_records.save(doc)
    assert bundle.deploy_records.load() == doc     # None 保 None、bool 保 bool、float 原样
    bundle.close()


def test_log_store_append_read_delete_and_scope_isolation(tmp_path: Path):
    bundle = build_platform_storage("sqlite://", tmp_path, None)
    assert bundle.deploy_logs.read("t1") == ""     # 不存在的 key → 空串
    bundle.deploy_logs.append("t1", "first\n")
    bundle.deploy_logs.append("t1", "第二段\n")
    assert bundle.deploy_logs.read("t1") == "first\n第二段\n"
    bundle.deploy_logs.delete("t1")
    bundle.deploy_logs.delete("t1")                # 重复删不抛
    assert bundle.deploy_logs.read("t1") == ""
    bundle.deploy_logs.append("k", "d")            # scope 隔离：deploy 与 test_run 同 key 互不可见
    bundle.test_run_logs.append("k", "r")
    assert bundle.deploy_logs.read("k") == "d"
    assert bundle.test_run_logs.read("k") == "r"
    bundle.close()


def test_migration_imports_json_and_is_idempotent(tmp_path: Path):
    # 造 JSON 存量：devices.json + deploy/records.json + deploy/logs/task_1.log
    (tmp_path / "devices.json").write_text(json.dumps(
        {"version": 1, "devices": [{"id": "d1", "name": "旧设备"}]},
        ensure_ascii=False), encoding="utf-8")
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "records.json").write_text(
        '{"version":1,"records":[]}', encoding="utf-8")
    (tmp_path / "deploy" / "logs").mkdir()
    (tmp_path / "deploy" / "logs" / "task_1.log").write_text("旧日志", encoding="utf-8")

    first = build_platform_storage("sqlite://", tmp_path, None)
    assert first.devices.load()["devices"][0]["name"] == "旧设备"
    assert first.deploy_records.load() == {"version": 1, "records": []}
    assert first.deploy_logs.read("task_1") == "旧日志"
    first.close()

    # 模拟重启 + 源文件又被改动：库内已有数据绝不覆盖（幂等只填空）
    (tmp_path / "devices.json").write_text(
        '{"version":1,"devices":[{"id":"d2","name":"新设备"}]}', encoding="utf-8")
    second = build_platform_storage("sqlite://", tmp_path, None)
    assert second.devices.load()["devices"][0]["name"] == "旧设备"
    second.close()


def test_sqlite_dsn_explicit_path(tmp_path: Path):
    db = tmp_path / "sub" / "custom.db"
    bundle = build_platform_storage(f"sqlite:///{db.as_posix()}", tmp_path, None)
    bundle.projects.save({"version": 1, "projects": []})
    assert db.exists()
    assert not (tmp_path / "platform.db").exists()  # 显式路径胜过默认名
    bundle.close()


def test_corrupt_source_skipped_not_fatal(tmp_path: Path):
    (tmp_path / "devices.json").write_text("{ 坏 JSON", encoding="utf-8")
    bundle = build_platform_storage("sqlite://", tmp_path, None)   # 不抛：记 warning 跳过
    assert bundle.devices.load() is None
    bundle.close()


def test_corrupt_target_row_raises_config_error(tmp_path: Path):
    """目标行已损坏 → 抛 ConfigStorageError，绝不静默返回 None（否则会被默认值覆盖）。"""
    bundle = build_platform_storage("sqlite://", tmp_path, None)
    with sqlite3.connect(tmp_path / "platform.db") as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_config(namespace, doc)"
            " VALUES('devices', '{ 坏 JSON')"
        )
    with pytest.raises(ConfigStorageError):
        bundle.devices.load()
    bundle.close()


def test_newer_schema_version_refuses_startup(tmp_path: Path):
    """库比程序新（schema_version > 支持版本）→ 拒绝启动，不按旧结构静默读写。"""
    bundle = build_platform_storage("sqlite://", tmp_path, None)
    bundle.close()
    with sqlite3.connect(tmp_path / "platform.db") as conn:
        conn.execute("UPDATE store_meta SET value = '2' WHERE key = 'schema_version'")
    with pytest.raises(StorageEngineError):
        build_platform_storage("sqlite://", tmp_path, None)
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_sqlite_engine.py -v`
Expected: FAIL（`build_platform_storage("sqlite://", ...)` 抛 `StorageEngineError: 不支持的存储引擎 DSN：sqlite`）

- [ ] **Step 3: 实现引擎无关迁移器 migrate_json.py**

`backend/src/aitester/storage/engines/migrate_json.py`：

```python
"""引擎无关的 JSON 存量迁移器：读 JSON 文件 → 往 bundle 端口写。

幂等规则：只向「空行 / 空 key」导入，绝不覆盖库内已有数据——反复重启安全，
迁移后源文件再被改动也不会污染库。源文件损坏记 warning 跳过（不拦启动）。
不删源文件：回退 json:// 引擎时数据仍在原处。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from aitester.storage.engines import PlatformStorage, StoragePaths

logger = logging.getLogger(__name__)


def migrate_json_store(
    root: Path, paths: StoragePaths, storage: PlatformStorage
) -> dict[str, int]:
    """把 root（+ 显式路径覆盖）下的 JSON 存量幂等导入 storage。返回各槽位导入计数。"""
    counts: dict[str, int] = {}
    root = Path(root)
    deploy_dir = Path(paths.deploy_dir or root / "deploy")
    test_runs_dir = Path(paths.test_runs_dir or root / "test_runs")
    sources: dict[str, Path] = {
        "model_config": paths.model_config_path or root / "model_config.json",
        "capability_config": paths.capability_config_path
        or root / "capability_config.json",
        "projects": paths.projects_path or root / "projects.json",
        "devices": paths.devices_path or root / "devices.json",
        "test_projects": paths.test_projects_path or root / "test_projects.json",
        "memory_config": paths.memory_config_path or root / "memory_config.json",
        "knowledge_config": paths.knowledge_config_path or root / "knowledge_config.json",
        "deploy_records": deploy_dir / "records.json",
        "test_run_records": test_runs_dir / "records.json",
    }
    for slot, source in sources.items():
        if not source.exists():
            continue
        repo = getattr(storage, slot)      # bundle 字段名与槽位名一致
        if repo.load() is not None:
            continue                        # 只填空行：库内已有数据绝不覆盖
        try:
            doc = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("迁移：源文件损坏，跳过 %s（%s）", slot, source)
            continue
        if isinstance(doc, dict):
            repo.save(doc)
            counts[slot] = 1
    counts.update(_migrate_logs(deploy_dir / "logs", storage.deploy_logs, "deploy_logs"))
    counts.update(_migrate_logs(test_runs_dir / "logs", storage.test_run_logs, "test_run_logs"))
    if any(counts.values()):
        logger.info("迁移：JSON 存量导入完成 %s", counts)
    return counts


def _migrate_logs(source_dir: Path, store, slot: str) -> dict[str, int]:
    if not source_dir.is_dir():
        return {}
    imported = 0
    for path in sorted(source_dir.glob("*.log")):
        key = path.stem
        if store.read(key):
            continue                        # 只填空 key
        try:
            store.append(key, path.read_text(encoding="utf-8", errors="replace"))
            imported += 1
        except OSError:
            logger.warning("迁移：日志读取失败，跳过 %s", path)
    return {slot: imported} if imported else {}
```

- [ ] **Step 4: 实现 SQLite 平台引擎 sqlite_platform.py**

`backend/src/aitester/storage/engines/sqlite_platform.py`：

```python
"""SQLite 平台引擎（一期默认）：文档行 + WAL。

一张 ``app_config`` 承载 9 个槽位（每槽位一行整文档 JSON），一张 ``logs``
承载两组日志（scope 隔离）。单连接 + 一把锁串行化（``check_same_thread=False``
是 sqlite3 的支持用法，与项目库 ``open_store`` 同款策略）；``isolation_level=None``
（autocommit）下单行 upsert 天然原子。字段演进零 ALTER：doc 就是整文档。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from aitester.storage.engines import (
    EngineFactory,
    PlatformStorage,
    StoragePaths,
    register_engine,
)
from aitester.storage.engines.migrate_json import migrate_json_store
from aitester.storage.json_config_repo import ConfigStorageError

BUSY_TIMEOUT_MS = 5000
SCHEMA_VERSION = 1                     # 只保护表结构本身；字段演进靠整文档天然兼容

DDL = """
CREATE TABLE IF NOT EXISTS app_config (
    namespace  TEXT PRIMARY KEY,
    doc        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS logs (
    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,   -- 单调递增 = 全局追加序
    scope    TEXT NOT NULL,                        -- 'deploy' / 'test_run'
    log_key  TEXT NOT NULL,                        -- task_id / run_id
    content  TEXT NOT NULL                         -- 一次 append 的文本块
);
CREATE INDEX IF NOT EXISTS logs_key ON logs(scope, log_key);
CREATE TABLE IF NOT EXISTS store_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class _Conn:
    """单连接 + 锁：跨线程共享由锁串行化。autocommit，免手工事务管理。"""

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(db_path),
            timeout=BUSY_TIMEOUT_MS / 1000,
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        self.lock = threading.Lock()
        with self.lock:
            self._conn.executescript(DDL)
            self._ensure_schema_version()

    def _ensure_schema_version(self) -> None:
        """库比程序新则拒绝启动（绝不按旧结构静默读写）。"""
        row = self._conn.execute(
            "SELECT value FROM store_meta WHERE key = 'schema_version'"
        ).fetchone()
        if row is None:
            self._conn.execute(
                "INSERT INTO store_meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            return
        try:
            found = int(row[0])
        except (TypeError, ValueError):
            raise StorageEngineError(f"store_meta.schema_version 非法：{row[0]!r}") from None
        if found > SCHEMA_VERSION:
            raise StorageEngineError(
                f"数据库 schema 版本 {found} 高于程序支持的 {SCHEMA_VERSION}，"
                "请升级程序后再启动"
            )

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self.lock:
            return self._conn.execute(sql, params)

    def close(self) -> None:
        with self.lock:
            self._conn.close()


class SqliteConfigRepository:
    """文档行仓库：save = 单行 upsert；load 缺失 → None，损坏 → ConfigStorageError。"""

    def __init__(self, conn: _Conn, namespace: str) -> None:
        self._conn = conn
        self._ns = namespace

    def load(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT doc FROM app_config WHERE namespace = ?", (self._ns,)
        ).fetchone()
        if row is None:
            return None
        try:
            doc = json.loads(row[0])
        except ValueError as exc:
            # 绝不静默当未写过：否则服务层落回默认值后整存会覆盖掉坏掉的原始数据
            raise ConfigStorageError(
                f"配置行已损坏：namespace={self._ns}（{exc}）"
            ) from exc
        if not isinstance(doc, dict):
            raise ConfigStorageError(
                f"配置行不是 JSON 对象：namespace={self._ns}"
            )
        return doc

    def save(self, config: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT INTO app_config(namespace, doc) VALUES(?, ?)"
            " ON CONFLICT(namespace) DO UPDATE SET doc = excluded.doc",
            (self._ns, json.dumps(config, ensure_ascii=False)),
        )


class SqliteLogStore:
    """日志行仓库：分块行——append = 纯 INSERT，read 按 chunk_id 拼接，delete 整组删。"""

    def __init__(self, conn: _Conn, scope: str) -> None:
        self._conn = conn
        self._scope = scope

    def append(self, key: str, text: str) -> None:
        self._conn.execute(
            "INSERT INTO logs(scope, log_key, content) VALUES(?, ?, ?)",
            (self._scope, key, text),
        )

    def read(self, key: str) -> str:
        rows = self._conn.execute(
            "SELECT content FROM logs WHERE scope = ? AND log_key = ?"
            " ORDER BY chunk_id",
            (self._scope, key),
        ).fetchall()
        return "".join(row[0] for row in rows)

    def delete(self, key: str) -> None:
        self._conn.execute(
            "DELETE FROM logs WHERE scope = ? AND log_key = ?", (self._scope, key)
        )


def _db_path(dsn: str, root: Path) -> Path:
    raw = dsn[len("sqlite://"):].strip()
    if not raw:
        return root / "platform.db"
    # sqlite:///D:/data.db → urlparse 会把 /D:/... 当 path，strip 三斜杠后多出的前导 /
    if raw.startswith("/") and len(raw) > 2 and raw[1].isalpha() and raw[2] == ":":
        raw = raw[1:]
    return Path(raw)


def sqlite_engine(dsn: str, root: Path, paths: StoragePaths) -> PlatformStorage:
    conn = _Conn(_db_path(dsn, root))
    storage = PlatformStorage(
        engine="sqlite",
        model_config=SqliteConfigRepository(conn, "model_config"),
        capability_config=SqliteConfigRepository(conn, "capability_config"),
        projects=SqliteConfigRepository(conn, "projects"),
        devices=SqliteConfigRepository(conn, "devices"),
        test_projects=SqliteConfigRepository(conn, "test_projects"),
        memory_config=SqliteConfigRepository(conn, "memory_config"),
        knowledge_config=SqliteConfigRepository(conn, "knowledge_config"),
        deploy_records=SqliteConfigRepository(conn, "deploy_records"),
        deploy_logs=SqliteLogStore(conn, "deploy"),
        test_run_records=SqliteConfigRepository(conn, "test_run_records"),
        test_run_logs=SqliteLogStore(conn, "test_run"),
        close=conn.close,
    )
    migrate_json_store(root, paths, storage)   # 幂等：只填空行/空 key
    return storage


register_engine("sqlite", sqlite_engine)
```

- [ ] **Step 5: 翻转默认规则 + 注册 SQLite 引擎**

`backend/src/aitester/storage/engines/__init__.py`：

1. `build_platform_storage` 的空 DSN 分支替换为：

```python
    if not dsn:
        # 一期默认规则：无路径覆盖 → SQLite 平台库（root/platform.db，构造时建表
        # 并幂等导入 JSON 存量）；有覆盖（测试/兼容）→ JSON 文件，与改造前逐字节一致
        has_override = any(v is not None for v in astuple(paths))
        scheme = "sqlite" if not has_override else "json-files"
    else:
        scheme = dsn.split(":", 1)[0].lower()
```

2. 文件尾部注册区追加：

```python
from aitester.storage.engines import sqlite_platform as _sqlite_platform  # noqa: E402,F401
```

- [ ] **Step 6: config.py 与 .env.example 注释同步**

`backend/src/aitester/config.py`：`storage_dsn` 注释中「首次数据操作时自动建表并幂等导入现有 JSON 存量」改为「首次启动时自动建表并幂等导入现有 JSON 存量」（迁移发生在引擎构造时，即进程装配那一刻）。

`backend/.env.example` 的 `STORAGE_DSN` 段替换为：

```
# 平台数据存储引擎（设备/项目/测试/部署/记录/日志/四类配置）：
# 留空 = SQLite（默认，~/.AiTester/platform.db；首次启动自动建表并幂等导入
#   ~/.AiTester 下的现有 JSON 存量——只填空行、绝不覆盖，可安全反复重启）；
# json:// = 旧 JSON 文件模式（~/.AiTester/*.json，兼容回退）；
# mysql://user:password@127.0.0.1:3306/aitester = MySQL
#   （密码含特殊字符时 URL 编码，如 @ 写成 %40）
STORAGE_DSN=
```

`CHECKPOINT_DSN` 段保持不变（语义未变）。

- [ ] **Step 7: 追加默认引擎接线用例 + 改写 home 目录断言 + 补齐测试隔离**

`backend/tests/conftest.py` 的 `_SETTINGS_ENV_VARS` 追加 `"STORAGE_DSN"` / `"CHECKPOINT_DSN"`（环境变量会直接灌进 `Settings`，测试进程 import `main` 时模块级 `create_app()` 就会连上开发者机器导出的真库——必须清掉，否则测试直连生产库）：

```python
_SETTINGS_ENV_VARS = (
    "HOST",
    "PORT",
    "DEEPSEEK_API_KEY",
    "DASHSCOPE_API_KEY",
    "WEKNORA_BASE_URL",
    "WEKNORA_CHANNEL_ID",
    "WEKNORA_PUBLISH_TOKEN",
    "WEKNORA_HOST_ORIGIN",
    "STORAGE_DSN",
    "CHECKPOINT_DSN",
)
```

`backend/tests/test_sqlite_default_wiring.py` 追加 3 个用例（import 区补 `from aitester import config as config_module`）：

```python
def test_empty_dsn_without_overrides_uses_sqlite(tmp_path, monkeypatch):
    """一期默认：空 DSN + 无路径覆盖 → SQLite platform.db，且跨 app 实例持久。"""
    monkeypatch.setattr(config_module, "APP_DATA_DIR", tmp_path)
    app = create_app(settings=Settings(_env_file=None))
    app.state.device_probe = _NoopProbe()
    resp = TestClient(app).post(
        "/api/devices", json={"name": "设备A", "kind": "M50", "addr": "10.0.0.8"}
    )
    assert resp.status_code == 201, resp.text
    assert (tmp_path / "platform.db").exists()
    assert not (tmp_path / "devices.json").exists()      # 默认不再写 JSON

    app2 = create_app(settings=Settings(_env_file=None))  # 新 bundle、新连接
    app2.state.device_probe = _NoopProbe()
    names = [d["name"] for d in TestClient(app2).get("/api/devices").json()["devices"]]
    assert names == ["设备A"]                              # 数据确实在库里


def test_explicit_json_dsn_wins_over_default(tmp_path, monkeypatch):
    """显式 json:// 永远胜出：兼容回退路径有测试钉住。"""
    monkeypatch.setattr(config_module, "APP_DATA_DIR", tmp_path)
    app = create_app(settings=Settings(_env_file=None, storage_dsn="json://"))
    app.state.device_probe = _NoopProbe()
    resp = TestClient(app).post(
        "/api/devices", json={"name": "设备B", "kind": "M50", "addr": "10.0.0.8"}
    )
    assert resp.status_code == 201, resp.text
    assert (tmp_path / "devices.json").exists()
    assert not (tmp_path / "platform.db").exists()


def test_json_stock_migrates_into_default_sqlite(tmp_path, monkeypatch):
    """存量 JSON 在默认引擎首次装配时幂等导入 platform.db。"""
    import json as _json
    monkeypatch.setattr(config_module, "APP_DATA_DIR", tmp_path)
    (tmp_path / "devices.json").write_text(_json.dumps(
        {"version": 1, "devices": [
            {"id": "dev_old", "name": "旧设备", "kind": "M50",
             "addr": "10.0.0.8", "updated": "2026-11-30 09:00"}]},
        ensure_ascii=False), encoding="utf-8")

    app = create_app(settings=Settings(_env_file=None))
    app.state.device_probe = _NoopProbe()
    names = [d["name"] for d in TestClient(app).get("/api/devices").json()["devices"]]
    assert names == ["旧设备"]
    assert (tmp_path / "platform.db").exists()
```

`backend/tests/test_api_projects.py` 的 `test_default_config_lives_in_home_app_dir` 改写为（该测试原断言 `projects.json`/`memory_config.json` 落盘，默认引擎翻转后改为 platform.db 断言；测试意图「配置落在家目录、不进代码仓库」不变）：

```python
def test_default_config_lives_in_home_app_dir(tmp_path, monkeypatch):
    """不注入路径时，默认引擎（SQLite）把平台数据落在 `~/.AiTester/platform.db`，
    不写 JSON 文件、不进代码仓库的 backend/data。"""
    from aitester import config as config_module

    assert config_module.APP_DATA_DIR == Path.home() / ".AiTester"
    # 唯一定义点在 config；main 与 memory/ 都经 app_data_dir() 现取
    monkeypatch.setattr(config_module, "APP_DATA_DIR", tmp_path)
    application = create_app(settings=Settings(_env_file=None))
    c = TestClient(application)
    c.post("/api/projects", json=_body(c))
    assert (tmp_path / "platform.db").exists()
    assert not (tmp_path / "projects.json").exists()
    assert not (tmp_path / "memory_config.json").exists()   # 配置文档也进了库
    assert not (tmp_path / "data").exists()
    # 记忆库本身仍在家目录（记忆层不进关系库）：根在 ~/.AiTester/mem
    assert c.get("/api/memory").json()["runtime"]["root"] == str(tmp_path / "mem")
```

> **已知影响（无需处理，但要记录）**：`main.py` 模块级 `app = create_app()` 在被 import 时（如 `tests/test_api.py` 的 `client = TestClient(app)`）会以真实 `~/.AiTester` 为 root 构造 SQLite 引擎：首次会建 `~/.AiTester/platform.db` 并导入真实 JSON 存量。这与改造前「import 即写真实 `~/.AiTester/*.json`」的副作用等级一致，且幂等迁移保证不覆盖任何已有数据，可接受。

- [ ] **Step 8: 运行 SQLite 引擎与接线测试**

Run: `cd backend && uv run pytest tests/test_sqlite_engine.py tests/test_sqlite_default_wiring.py tests/test_engine_registry.py -v`
Expected: 全部 PASS（引擎 8 + 接线 4 + 注册表 4）

- [ ] **Step 9: 全量回归（默认引擎翻转的等价性关口）**

Run: `cd backend && uv run pytest -q`
Expected: 全部通过。重点观察：60+ 个带路径覆盖的测试走 JSON 引擎零改动通过；`test_api.py` 的模块级 `client`（无覆盖）走 SQLite 默认引擎，`/api/health` 与 `/api/chat/echo` 不触存储槽位，行为不变。

- [ ] **Step 10: 架构约束校验**

用 Grep 工具搜 `backend/src/aitester/services`、`backend/src/aitester/interaction`、`backend/src/aitester/knowledge` 下 `storage\.engines|pymysql|sqlite3`，期望零匹配。

- [ ] **Step 11: Commit**

```bash
git add backend/src/aitester/storage/engines/__init__.py backend/src/aitester/storage/engines/sqlite_platform.py backend/src/aitester/storage/engines/migrate_json.py backend/src/aitester/config.py backend/.env.example backend/tests/conftest.py backend/tests/test_sqlite_engine.py backend/tests/test_sqlite_default_wiring.py backend/tests/test_api_projects.py
git commit -m "feat(storage): SQLite 平台引擎落地为一期默认（文档行 + WAL + 幂等迁移器），空 DSN 无覆盖即走 platform.db"
```

---

### Task 5: MySQL 平台引擎（文档行泛型仓库 + 门控集成测试）

> 复用 Task 4 的引擎无关迁移器与文档行设计：仓库与 SQLite 版逐行同构，只有方言不同——DDL（`LONGTEXT`/`utf8mb4`/InnoDB）、占位符（`%s`）、upsert 语法（`ON DUPLICATE KEY UPDATE`）。`pymysql` 已在依赖里（`pyproject.toml` 前置完成）。无真库的基础设施测试**不门控直接跑**（连接失败路径用 `127.0.0.1:1` 保留端口，即刻拒绝不等待）；行为测试用 `AITESTER_MYSQL_DSN` 门控，未设置时 skip——CI 不装 MySQL 也不红。

**Files:**
- Create: `backend/src/aitester/storage/engines/mysql/__init__.py`（bundle 工厂 + 注册）
- Create: `backend/src/aitester/storage/engines/mysql/connection.py`（DSN 解析 + 连接 + DDL）
- Create: `backend/src/aitester/storage/engines/mysql/repos.py`（泛型仓库，与 SQLite 版同构）
- Modify: `backend/src/aitester/storage/engines/__init__.py`（注册区尾部 import mysql）
- Test: `backend/tests/test_mysql_infra.py`（无门控）
- Test: `backend/tests/test_mysql_integration.py`（`AITESTER_MYSQL_DSN` 门控）
- Test: `backend/tests/test_mysql_wiring.py`（门控，create_app 全链路）

**Interfaces:**
- Consumes: Task 3 注册表 / `PlatformStorage` / `StoragePaths`，Task 4 `migrate_json_store`
- Produces:
  - `mysql.connection`（模块内符号，不导出到包根）：
    - `@dataclass(frozen=True) class MysqlTarget`：`host/port/user/password/database`
    - `parse_dsn(dsn) -> MysqlTarget`：`mysql://user:password@host:port/db`，user/password 走 `urllib.parse.unquote`（密码特殊字符必须 URL 编码，`@` 写 `%40`）；缺 host 或 database 抛 `ValueError`
    - `DDL: tuple[str, ...]`：文档行建表——`app_config(namespace, doc)`、`logs(chunk_id, scope, log_key, content)`（**分块行**：`chunk_id BIGINT AUTO_INCREMENT PRIMARY KEY`，`INDEX logs_key(scope, log_key)`）、`store_meta`（列名 `key` / `value` 是 MySQL 保留字，DDL 里必须加反引号）；InnoDB + utf8mb4（`log_key` 191 = utf8mb4 下 InnoDB 索引安全长度）
    - `class MysqlConn`：pymysql 单连接 + `threading.Lock`（与 SQLite `_Conn` 同款串行化策略）、`autocommit=True`（单行 upsert 天然原子，不需要显式事务）、`charset="utf8mb4"`（中文/emoji 无损）、`connect_timeout=5`、`read_timeout` / `write_timeout`（长驻进程防写挂死）；构造即建表（`CREATE TABLE IF NOT EXISTS`，幂等）并写/校验 `store_meta.schema_version`（与 SQLite 版同规则：库比程序新 → `StorageEngineError`）；每次 `execute` 前 `ping(reconnect=True)` 保活（服务端掐断连接时自动重连，而不是把每次写都变成 `StorageEngineError`）；`execute(sql, params) -> Cursor`（pymysql 默认游标在 execute 时全量缓冲结果，锁内执行、锁外 fetch 缓冲安全）；`close()`
  - `mysql.repos`：
    - `class MysqlConfigRepository(conn, namespace)`：`save` = 单行 upsert（`ON DUPLICATE KEY UPDATE doc = VALUES(doc)`）；`load` 缺行 → `None`；**JSON 损坏 / 非 dict → 抛 `ConfigStorageError`**——与 SQLite 版语义逐条对齐
    - `class MysqlLogStore(conn, scope)`：**分块行**——`append` = 纯 INSERT，`read` = `ORDER BY chunk_id` 拼接（缺失返回空串），`delete` = 按 `(scope, log_key)` 整组删；与 SQLite 版逐行同构
    - 注意：`VALUES(col)` 在 MySQL 8.0.20+ 标记弃用但仍可用，且 MariaDB 兼容；新别名语法 `AS new` 与 MariaDB 不兼容——为两者通吃沿用 `VALUES()`
  - `mysql.mysql_engine(dsn, root, paths) -> PlatformStorage`：parse → 连接建表 → 组 bundle（`engine="mysql"`，9 槽位 + 2 日志 + `close=conn.close`）→ **复用 `migrate_json_store`**（引擎无关，与 SQLite 共用一份代码）→ 返回
  - 注册：模块尾部 `register_engine("mysql", mysql_engine)`（import 即注册；`engines/__init__.py` 注册区追加 `from aitester.storage.engines import mysql as _mysql`）
- 测试门控约定：`AITESTER_MYSQL_DSN` 必须指向**一次性测试库**（集成/接线用例会清空其中 `app_config`/`logs` 两张表）；本机起库：`docker run --rm -e MYSQL_ROOT_PASSWORD=root -e MYSQL_DATABASE=aitester_test -p 3306:3306 mysql:8`

- [ ] **Step 1: 写无门控基础设施测试**

`backend/tests/test_mysql_infra.py`：

```python
"""MySQL 引擎基础设施（无门控，不连真库）：
DSN 解析、文档行 DDL 形状、连接失败的错误包装（不静默回落、不泄露密码）。"""
from pathlib import Path

import pytest

from aitester.storage import StorageEngineError, build_platform_storage
from aitester.storage.engines.mysql.connection import DDL, parse_dsn


def test_parse_dsn_decodes_url_encoded_password():
    t = parse_dsn("mysql://root:p%40ss%21@127.0.0.1:3307/aitester")
    assert (t.host, t.port, t.user, t.password, t.database) == (
        "127.0.0.1", 3307, "root", "p@ss!", "aitester")    # %40→@、%21→!


def test_parse_dsn_defaults_port_and_empty_password():
    t = parse_dsn("mysql://root@db.local/aitester")
    assert t.port == 3306
    assert t.password == ""


def test_parse_dsn_rejects_missing_database():
    with pytest.raises(ValueError):
        parse_dsn("mysql://root@db.local")


def test_ddl_is_document_row_utf8mb4():
    joined = " ".join(DDL).lower()
    assert "namespace" in joined                     # 文档行主键
    assert "doc longtext" in joined                  # 整文档列：MB 级文档可容纳
    assert "chunk_id" in joined and "auto_increment" in joined   # 日志分块行
    assert "store_meta" in joined                    # schema 版本保护
    assert "utf8mb4" in joined                       # 中文与 emoji 无损


def test_connection_refused_raises_engine_error_without_password(tmp_path: Path):
    """引擎失败绝不静默回落；DSN 密码不得泄露到错误信息。
    127.0.0.1:1 是保留端口，连接被拒绝即刻失败——不依赖外部 MySQL，也不等超时。"""
    with pytest.raises(StorageEngineError) as ei:
        build_platform_storage(
            "mysql://root:secret_pw@127.0.0.1:1/aitester", tmp_path, None)
    assert "secret_pw" not in str(ei.value)
    assert "secret_pw" not in repr(ei.value)
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_mysql_infra.py -v`
Expected: FAIL（`ModuleNotFoundError: aitester.storage.engines.mysql`）

- [ ] **Step 3: 实现 connection.py**

`backend/src/aitester/storage/engines/mysql/connection.py`：

```python
"""MySQL 连接与 DDL：DSN 解析、pymysql 连接、文档行建表。

单机单进程部署：单连接 + 锁串行化（与 SQLite 平台引擎同款策略），autocommit——
单行 upsert 天然原子，不需要显式事务。utf8mb4 保证中文与 emoji 无损。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

import pymysql

from aitester.storage.engines import StorageEngineError

SCHEMA_VERSION = 1

# 文档行设计（见计划「关键设计决策」）：一张表承载全部 9 个配置/台账/记录槽位，
# 一张表承载两组日志（分块行），一张 store_meta 承载 schema 版本。
# InnoDB + utf8mb4；doc/content 用 LONGTEXT（整文档可达 MB 级）。
DDL = (
    "CREATE TABLE IF NOT EXISTS app_config ("
    " namespace VARCHAR(64) NOT NULL,"
    " doc LONGTEXT NOT NULL,"
    " PRIMARY KEY (namespace)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS logs ("
    " chunk_id BIGINT NOT NULL AUTO_INCREMENT,"   # 单调递增 = 全局追加序
    " scope VARCHAR(32) NOT NULL,"
    " log_key VARCHAR(191) NOT NULL,"             # 191 = utf8mb4 下 InnoDB 索引安全长度
    " content LONGTEXT NOT NULL,"
    " PRIMARY KEY (chunk_id),"
    " INDEX logs_key (scope, log_key)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS store_meta ("
    " `key` VARCHAR(64) NOT NULL,"                # key/value 是 MySQL 保留字，必须反引号
    " `value` VARCHAR(255) NOT NULL,"
    " PRIMARY KEY (`key`)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
)


@dataclass(frozen=True)
class MysqlTarget:
    host: str
    port: int
    user: str
    password: str
    database: str


def parse_dsn(dsn: str) -> MysqlTarget:
    """解析 ``mysql://user:password@host:port/database``。

    密码里的特殊字符必须 URL 编码（``@`` 写 ``%40``），这里统一 unquote 还原。
    """
    parsed = urlparse(dsn)
    database = parsed.path.lstrip("/")
    if not parsed.hostname or not database:
        raise ValueError("MySQL DSN 缺 host 或 database")
    return MysqlTarget(
        host=parsed.hostname,
        port=parsed.port or 3306,
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        database=database,
    )


class MysqlConn:
    """单连接 + 锁：pymysql 连接非线程安全，与 SQLite ``_Conn`` 同款串行化。"""

    def __init__(self, target: MysqlTarget) -> None:
        self._conn = pymysql.connect(
            host=target.host,
            port=target.port,
            user=target.user,
            password=target.password,
            database=target.database,
            charset="utf8mb4",
            autocommit=True,          # 单行 upsert 自带原子性
            connect_timeout=5,
            read_timeout=10,          # 长驻进程：防止半开连接把请求挂死
            write_timeout=10,
        )
        self.lock = threading.Lock()
        with self.lock:
            for stmt in DDL:
                with self._conn.cursor() as cur:
                    cur.execute(stmt)
            self._ensure_schema_version()

    def _ensure_schema_version(self) -> None:
        """库比程序新则拒绝启动（与 SQLite 版同规则，绝不静默降级）。"""
        with self._conn.cursor() as cur:
            cur.execute("SELECT `value` FROM store_meta WHERE `key` = 'schema_version'")
            row = cur.fetchone()
            if row is None:
                cur.execute(
                    "INSERT INTO store_meta(`key`, `value`) VALUES('schema_version', %s)",
                    (str(SCHEMA_VERSION),),
                )
                return
        try:
            found = int(row[0])
        except (TypeError, ValueError):
            raise StorageEngineError(f"store_meta.schema_version 非法：{row[0]!r}") from None
        if found > SCHEMA_VERSION:
            raise StorageEngineError(
                f"数据库 schema 版本 {found} 高于程序支持的 {SCHEMA_VERSION}，"
                "请升级程序后再启动"
            )

    def execute(self, sql: str, params: tuple):
        """锁内执行；pymysql 默认游标在 execute 时已全量缓冲结果，
        返回后锁外 fetch 也安全（不与后续 execute 争连接）。"""
        with self.lock:
            self._conn.ping(reconnect=True)   # 保活：服务端掐断连接时自动重连
            cur = self._conn.cursor()
            cur.execute(sql, params)
            return cur

    def close(self) -> None:
        self._conn.close()
```

- [ ] **Step 4: 实现 repos.py（与 SQLite 版逐行同构）**

`backend/src/aitester/storage/engines/mysql/repos.py`：

```python
"""MySQL 泛型仓库：与 SQLite 版（sqlite_platform）逐行同构，只有方言不同——
占位符 ``%s`` 与 upsert 语法 ``ON DUPLICATE KEY UPDATE``。
``VALUES(col)`` 在 MySQL 8.0.20+ 标记弃用但仍可用，且 MariaDB 兼容；
新别名语法 ``AS new`` 与 MariaDB 不兼容，为两者通吃沿用 VALUES()。"""

from __future__ import annotations

import json
import logging
from typing import Any

from aitester.storage.engines.mysql.connection import MysqlConn
from aitester.storage.json_config_repo import ConfigStorageError

logger = logging.getLogger(__name__)


class MysqlConfigRepository:
    """整文档配置仓库：一行一 namespace；save = 单行 upsert；load 缺失 → None，损坏 → ConfigStorageError。"""

    def __init__(self, conn: MysqlConn, namespace: str) -> None:
        self._conn = conn
        self._ns = namespace

    def load(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT doc FROM app_config WHERE namespace = %s", (self._ns,)
        ).fetchone()
        if row is None:
            return None
        try:
            doc = json.loads(row[0])
        except ValueError as exc:
            raise ConfigStorageError(
                f"配置行已损坏：namespace={self._ns}（{exc}）"
            ) from exc
        if not isinstance(doc, dict):
            raise ConfigStorageError(
                f"配置行不是 JSON 对象：namespace={self._ns}"
            )
        return doc

    def save(self, config: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT INTO app_config(namespace, doc) VALUES(%s, %s)"
            " ON DUPLICATE KEY UPDATE doc = VALUES(doc)",
            (self._ns, json.dumps(config, ensure_ascii=False)),
        )


class MysqlLogStore:
    """日志行仓库：分块行——append = 纯 INSERT，read 按 chunk_id 拼接，delete 整组删。"""

    def __init__(self, conn: MysqlConn, scope: str) -> None:
        self._conn = conn
        self._scope = scope

    def append(self, key: str, text: str) -> None:
        self._conn.execute(
            "INSERT INTO logs(scope, log_key, content) VALUES(%s, %s, %s)",
            (self._scope, key, text),
        )

    def read(self, key: str) -> str:
        rows = self._conn.execute(
            "SELECT content FROM logs WHERE scope = %s AND log_key = %s"
            " ORDER BY chunk_id",
            (self._scope, key),
        ).fetchall()
        return "".join(row[0] for row in rows)

    def delete(self, key: str) -> None:
        self._conn.execute(
            "DELETE FROM logs WHERE scope = %s AND log_key = %s", (self._scope, key)
        )
```

- [ ] **Step 5: 实现 bundle 工厂 + 注册**

`backend/src/aitester/storage/engines/mysql/__init__.py`：

```python
"""MySQL 引擎：文档行泛型仓库 + 复用引擎无关迁移器。

DSN：``mysql://user:password@host:port/database``（密码特殊字符 URL 编码）。
首次装配建表并幂等导入 JSON 存量（只填空行/空 key，绝不覆盖库内已有数据）。
"""

from __future__ import annotations

from pathlib import Path

from aitester.storage.engines import (
    PlatformStorage,
    StoragePaths,
    register_engine,
)
from aitester.storage.engines.migrate_json import migrate_json_store
from aitester.storage.engines.mysql.connection import MysqlConn, parse_dsn
from aitester.storage.engines.mysql.repos import MysqlConfigRepository, MysqlLogStore


def mysql_engine(dsn: str, root: Path, paths: StoragePaths) -> PlatformStorage:
    conn = MysqlConn(parse_dsn(dsn))
    storage = PlatformStorage(
        engine="mysql",
        model_config=MysqlConfigRepository(conn, "model_config"),
        capability_config=MysqlConfigRepository(conn, "capability_config"),
        projects=MysqlConfigRepository(conn, "projects"),
        devices=MysqlConfigRepository(conn, "devices"),
        test_projects=MysqlConfigRepository(conn, "test_projects"),
        memory_config=MysqlConfigRepository(conn, "memory_config"),
        knowledge_config=MysqlConfigRepository(conn, "knowledge_config"),
        deploy_records=MysqlConfigRepository(conn, "deploy_records"),
        deploy_logs=MysqlLogStore(conn, "deploy"),
        test_run_records=MysqlConfigRepository(conn, "test_run_records"),
        test_run_logs=MysqlLogStore(conn, "test_run"),
        close=conn.close,
    )
    migrate_json_store(root, paths, storage)   # 引擎无关迁移器：与 SQLite 共用一份
    return storage


register_engine("mysql", mysql_engine)
```

`backend/src/aitester/storage/engines/__init__.py` 注册区（sqlite 之后）追加：

```python
from aitester.storage.engines import mysql as _mysql  # noqa: E402,F401
```

（循环 import 说明同 Task 3：尾部 import 时 `engines` 已初始化完注册表所需符号。）

- [ ] **Step 6: 运行无门控基础设施测试**

Run: `cd backend && uv run pytest tests/test_mysql_infra.py -v`
Expected: PASS（5 个用例——不连真库也全绿）

- [ ] **Step 7: 写门控集成测试（镜像 SQLite 引擎的核心语义用例）**

`backend/tests/test_mysql_integration.py`：

```python
"""MySQL 引擎集成测试：需要真库，未设置 AITESTER_MYSQL_DSN 时整文件 skip。

DSN 必须指向一次性测试库（用例会清空其中 app_config/logs 两张表）。本机起库：
  docker run --rm -e MYSQL_ROOT_PASSWORD=root -e MYSQL_DATABASE=aitester_test \\
    -p 3306:3306 mysql:8
运行：
  AITESTER_MYSQL_DSN='mysql://root:root@127.0.0.1:3306/aitester_test' \\
    uv run pytest tests/test_mysql_integration.py -v

用例镜像 test_sqlite_engine.py 的核心语义（文档行 upsert、值保真、日志分块、迁移幂等、
错误契约、schema 版本）：同一端口的语义必须在每个引擎上一致。显式库路径只对 SQLite 有意义；
源文件损坏跳过由共用迁移器覆盖。
"""
import json
import os
from pathlib import Path

import pytest

_DSN = os.environ.get("AITESTER_MYSQL_DSN", "")
pytestmark = pytest.mark.skipif(
    not _DSN, reason="未设置 AITESTER_MYSQL_DSN（须指向一次性测试库）"
)

from aitester.storage import ConfigStorageError, StorageEngineError, build_platform_storage


@pytest.fixture()
def clean_db():
    """用例间清空文档表并复位 schema_version：互不影响（DSN 指向的必须是可清空的测试库）。"""
    from aitester.storage.engines.mysql.connection import MysqlConn, parse_dsn

    conn = MysqlConn(parse_dsn(_DSN))
    conn.execute("DELETE FROM app_config", ())
    conn.execute("DELETE FROM logs", ())
    conn.execute("UPDATE store_meta SET `value` = '1' WHERE `key` = 'schema_version'", ())
    conn.close()


@pytest.fixture()
def bundle(clean_db, tmp_path: Path):
    b = build_platform_storage(_DSN, tmp_path, None)
    yield b
    b.close()


def test_document_upsert_round_trip_and_overwrite(bundle):
    assert bundle.engine == "mysql"
    doc = {"version": 1, "devices": [
        {"id": "dev_1", "name": "设备A", "kind": "M50", "addr": "10.0.0.8",
         "updated": "2026-12-01 10:00"}]}
    bundle.devices.save(doc)
    assert bundle.devices.load() == doc                  # utf8mb4 中文无损
    bundle.devices.save({"version": 1, "devices": []})   # 整文档覆盖
    assert bundle.devices.load() == {"version": 1, "devices": []}
    assert bundle.projects.load() is None                # 其他 namespace 未写过


def test_value_fidelity_none_bool_float(bundle):
    doc = {"version": 1, "records": [
        {"status": "success", "finished_at": None, "exit_code": None,
         "started_at": 1764528000.25, "flag": True}]}
    bundle.deploy_records.save(doc)
    assert bundle.deploy_records.load() == doc           # None/bool/float 往返无损


def test_log_store_append_read_delete_and_scope_isolation(bundle):
    assert bundle.deploy_logs.read("t1") == ""           # 不存在的 key → 空串
    bundle.deploy_logs.append("t1", "first\n")
    bundle.deploy_logs.append("t1", "第二段\n")
    assert bundle.deploy_logs.read("t1") == "first\n第二段\n"
    bundle.deploy_logs.delete("t1")
    bundle.deploy_logs.delete("t1")                      # 重复删不抛
    assert bundle.deploy_logs.read("t1") == ""
    bundle.deploy_logs.append("k", "d")                  # scope 隔离
    bundle.test_run_logs.append("k", "r")
    assert bundle.deploy_logs.read("k") == "d"
    assert bundle.test_run_logs.read("k") == "r"


def test_migration_imports_json_and_is_idempotent(clean_db, tmp_path: Path):
    (tmp_path / "devices.json").write_text(json.dumps(
        {"version": 1, "devices": [{"id": "d1", "name": "旧设备"}]},
        ensure_ascii=False), encoding="utf-8")

    first = build_platform_storage(_DSN, tmp_path, None)
    assert first.devices.load()["devices"][0]["name"] == "旧设备"
    first.close()

    # 模拟重启 + 源文件又被改动：库内已有数据绝不覆盖（幂等只填空）
    (tmp_path / "devices.json").write_text(
        '{"version":1,"devices":[{"id":"d2","name":"新设备"}]}', encoding="utf-8")
    second = build_platform_storage(_DSN, tmp_path, None)
    assert second.devices.load()["devices"][0]["name"] == "旧设备"
    second.close()


def test_corrupt_target_row_raises_config_error(clean_db, tmp_path: Path):
    """与 SQLite 版同一错误契约：目标行损坏 → ConfigStorageError，不静默返回 None。"""
    from aitester.storage.engines.mysql.connection import MysqlConn, parse_dsn

    conn = MysqlConn(parse_dsn(_DSN))
    conn.execute(
        "INSERT INTO app_config(namespace, doc) VALUES('devices', '{ 坏 JSON')"
        " ON DUPLICATE KEY UPDATE doc = VALUES(doc)", ())
    conn.close()
    b = build_platform_storage(_DSN, tmp_path, None)     # 无 JSON 存量，不触发迁移
    with pytest.raises(ConfigStorageError):
        b.devices.load()
    b.close()


def test_newer_schema_version_refuses_startup(clean_db, tmp_path: Path):
    """与 SQLite 版同一保护：库比程序新 → 拒绝启动，不按旧结构静默读写。"""
    from aitester.storage.engines.mysql.connection import MysqlConn, parse_dsn

    conn = MysqlConn(parse_dsn(_DSN))
    conn.execute(
        "UPDATE store_meta SET `value` = '2' WHERE `key` = 'schema_version'", ())
    conn.close()
    with pytest.raises(StorageEngineError):
        build_platform_storage(_DSN, tmp_path, None)
```

- [ ] **Step 8: 运行门控集成测试**

Run（两种情况都要跑）:
1. 未设置环境变量：`cd backend && uv run pytest tests/test_mysql_integration.py -v`
   Expected: 6 个用例全部 SKIP
2. 有真库（本机 docker 起 mysql:8 后）：
   PowerShell: `$env:AITESTER_MYSQL_DSN='mysql://root:root@127.0.0.1:3306/aitester_test'; cd backend; uv run pytest tests/test_mysql_integration.py -v`
   Expected: 6 个用例全部 PASS

- [ ] **Step 9: 写门控接线测试（create_app 全链路）**

`backend/tests/test_mysql_wiring.py`：

```python
"""MySQL 全链路接线：create_app(STORAGE_DSN=mysql://) → API 写 → 库里有行 →
新 app 实例（新 bundle、新连接）从库里读回。AITESTER_MYSQL_DSN 门控
（须指向一次性测试库，测试开头清空文档表）。"""
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_DSN = os.environ.get("AITESTER_MYSQL_DSN", "")
pytestmark = pytest.mark.skipif(
    not _DSN, reason="未设置 AITESTER_MYSQL_DSN（须指向一次性测试库）"
)

from aitester import config as config_module
from aitester.config import Settings
from aitester.main import create_app
from aitester.services.device_probe import ProbeResult


class _NoopProbe:
    async def probe(self, host: str, port: int, user: str, password: str) -> ProbeResult:
        return ProbeResult(False, reason="测试桩不探测")


def test_full_stack_writes_and_reads_mysql(tmp_path: Path, monkeypatch):
    # 家目录改道 tmp_path：迁移源（无 JSON 存量，不导入）与记忆层都不碰真实 ~/.AiTester
    monkeypatch.setattr(config_module, "APP_DATA_DIR", tmp_path)

    from aitester.storage.engines.mysql.connection import MysqlConn, parse_dsn
    conn = MysqlConn(parse_dsn(_DSN))
    conn.execute("DELETE FROM app_config", ())
    conn.execute("DELETE FROM logs", ())
    conn.close()

    app = create_app(settings=Settings(_env_file=None, storage_dsn=_DSN))
    app.state.device_probe = _NoopProbe()
    resp = TestClient(app).post(
        "/api/devices", json={"name": "设备A", "kind": "M50", "addr": "10.0.0.8"})
    assert resp.status_code == 201, resp.text
    assert not (tmp_path / "devices.json").exists()      # 不走 JSON 引擎

    # 直查数据库：文档行确实落库（绕过端口断言，钉住物理落点）
    conn = MysqlConn(parse_dsn(_DSN))
    row = conn.execute(
        "SELECT doc FROM app_config WHERE namespace = 'devices'", ()).fetchone()
    conn.close()
    assert [d["name"] for d in json.loads(row[0])["devices"]] == ["设备A"]

    # 新 app 实例：数据从库里读回
    app2 = create_app(settings=Settings(_env_file=None, storage_dsn=_DSN))
    app2.state.device_probe = _NoopProbe()
    names = [d["name"] for d in TestClient(app2).get("/api/devices").json()["devices"]]
    assert names == ["设备A"]
```

- [ ] **Step 10: 运行接线测试**

Run: 有真库时 `cd backend && $env:AITESTER_MYSQL_DSN='mysql://root:root@127.0.0.1:3306/aitester_test'; uv run pytest tests/test_mysql_wiring.py -v`
Expected: 1 个用例 PASS（未设置时 SKIP）

- [ ] **Step 11: 全量回归**

Run: `cd backend && uv run pytest -q`（先清掉环境变量）
Expected: 全部通过；`test_mysql_integration.py` / `test_mysql_wiring.py` 显示 skip（`s`），其余全绿——**不装 MySQL 的 CI 也不红**。

- [ ] **Step 12: 架构约束校验**

用 Grep 工具搜 `backend/src/aitester/services`、`backend/src/aitester/interaction`、`backend/src/aitester/knowledge` 下 `storage\.engines|pymysql|sqlite3`，期望零匹配（测试文件不在校验范围——测试允许直连引擎实现做断言）。

- [ ] **Step 13: Commit**

```bash
git add backend/src/aitester/storage/engines/__init__.py backend/src/aitester/storage/engines/mysql backend/tests/test_mysql_infra.py backend/tests/test_mysql_integration.py backend/tests/test_mysql_wiring.py
git commit -m "feat(storage): MySQL 引擎（文档行泛型仓库 + utf8mb4 + 复用幂等迁移器），AITESTER_MYSQL_DSN 门控集成测试"
```

---

### Task 6: 检查点轴端口化——ProjectStoreBackend 落地，ProjectCheckpoints 去引擎硬编码

> 现状是智能体存储轴切 PG 的全部障碍集中在 `checkpoint_registry.py`：直接 import `SqliteSaver`、`prune_orphan_threads` 里裸写 SQLite 方言 SQL（`checkpoints`/`writes` 表名 + `saver.lock`/`saver.conn`）、`close_all` 摸 `saver.conn`。本任务把这三处引擎细节下沉到 `storage/checkpoints.py` 的 `SqliteProjectBackend`（端口在 Task 1 已定义），`ProjectCheckpoints` 只依赖端口。**行为零变化**：`tests/test_checkpointer_scope.py` / `tests/test_sqlite_saver.py` 通过兼容 re-export 零改动通过；`pending_checkpoint` 只用 LangGraph 公共 API（`setup`/`get_tuple`），留在服务层不动。

**Files:**
- Create: `backend/src/aitester/storage/checkpoints.py`
- Modify: `backend/src/aitester/services/checkpoint_registry.py`（端口化 + 兼容 re-export）
- Modify: `backend/src/aitester/storage/__init__.py`（导出 `build_checkpoint_backend`）
- Modify: `backend/src/aitester/main.py`（注入 `build_checkpoint_backend(s.checkpoint_dsn)`）
- Test: `backend/tests/test_checkpoint_backend.py`

**Interfaces:**
- Consumes: Task 1 `ProjectStoreBackend` / `TaskStoreProtocol` 端口；`Settings.checkpoint_dsn`（已存在）
- Produces:
  - `storage/checkpoints.py`：
    - `STORE_FILENAME = "store.db"`、`store_path_for(project_dir)`、`open_saver(db_path) -> SqliteSaver`——三个符号从 `checkpoint_registry` **原样搬家**（实现一行不动，只挪位置；原模块保留兼容 re-export，两个现有测试文件零改动）
    - `class SqliteProjectBackend`：实现 `ProjectStoreBackend`。`open_saver(project_id, project_dir)` = 现行为 `open_saver(store_path_for(project_dir))`——`project_id` 参数本实现用不上（路径由 `project_dir` 决定），PG 后端会用它做 schema 隔离，端口同时收两个标识正是为此；`open_tasks(project_id, project_dir)` = `TaskStore(store_path_for(project_dir))`；`list_thread_ids(project_id, project_dir)` = 自开一条 `sqlite3` 连接查方言表（`SELECT DISTINCT thread_id FROM checkpoints UNION SELECT DISTINCT thread_id FROM writes`）后关闭——**不再窥探 saver 的 `conn`/`lock` 私有结构**；`close_saver(saver)` = 原 `close_all` 的 `getattr(saver, "conn", None).close()` + 失败仅记 warning；`close()` = no-op（每项目自开连接，无进程级共享资源）
    - `def build_checkpoint_backend(dsn: str) -> ProjectStoreBackend`：空 / `sqlite://` → `SqliteProjectBackend()`；其他 scheme（含 `postgresql`）抛 `StorageEngineError`（PG 接入见扩展指南）
  - `checkpoint_registry.py`：
    - `ProjectCheckpoints(projects, backend: ProjectStoreBackend | None = None)`：`None` 默认 `build_checkpoint_backend("")`（现有测试 `ProjectCheckpoints(projects)` 零改动；生产装配由 main.py 显式注入，走 `CHECKPOINT_DSN`）
    - `saver_for` 返回类型 `SqliteSaver` → `BaseCheckpointSaver`，`tasks_for` → `TaskStoreProtocol`（消费方全是鸭子类型调用，零影响）
    - `prune_orphan_threads` 改走 `self._backend.list_thread_ids(project_id, project_dir)`（`project_dir` 从 `self._projects.get(project_id)["dir"]` 取）；`close_all` 改走 `self._backend.close_saver(saver)` + `self._backend.close()`
    - 兼容 re-export：`from aitester.storage.checkpoints import STORE_FILENAME, open_saver, store_path_for  # noqa: F401`（`tests/test_sqlite_saver.py` 与 `tests/test_checkpointer_scope.py` 从本模块导入 `open_saver`）
    - 模块级不再出现 `SqliteSaver` / `langgraph.checkpoint.sqlite` / `aitester.storage.sqlite` / `aitester.storage.task_store` 的 import
  - `storage/__init__.py`：`__all__` 补 `build_checkpoint_backend`（服务层经包根拿默认后端，符合「服务层只 import `aitester.storage`」的约束；包根本就因引擎注册而传递引入实现，导出工厂不新增耦合）
  - `main.py`：`checkpoints = ProjectCheckpoints(project_config)` → `ProjectCheckpoints(project_config, backend=build_checkpoint_backend(s.checkpoint_dsn))`，import 行 `from aitester.storage import build_checkpoint_backend`

- [ ] **Step 1: 写检查点后端的失败测试**

`backend/tests/test_checkpoint_backend.py`：

```python
"""检查点后端：SqliteProjectBackend 满足 ProjectStoreBackend 端口、
build_checkpoint_backend 的 DSN 分发、ProjectCheckpoints 注入后端后行为不变。"""
from pathlib import Path

import pytest

from aitester.services.checkpoint_registry import ProjectCheckpoints
from aitester.services.project_config import ProjectService
from aitester.storage import (
    FileJsonConfigRepository,
    StorageEngineError,
    build_checkpoint_backend,
)
from aitester.storage.checkpoints import SqliteProjectBackend, store_path_for
from aitester.storage.ports import ProjectStoreBackend, TaskStoreProtocol


def test_sqlite_backend_satisfies_port():
    backend = SqliteProjectBackend()
    _: ProjectStoreBackend = backend      # 结构化协议：赋值即静态检查


def test_build_checkpoint_backend_dispatch():
    assert isinstance(build_checkpoint_backend(""), SqliteProjectBackend)
    assert isinstance(build_checkpoint_backend("sqlite://"), SqliteProjectBackend)
    with pytest.raises(StorageEngineError, match="postgresql"):
        build_checkpoint_backend("postgresql://u:p@h/db")


def test_open_saver_and_tasks_share_project_db(tmp_path: Path):
    """检查点与任务表同库（现行为）：{project_dir}/.AiTester/store.db。"""
    backend = SqliteProjectBackend()
    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    saver = backend.open_saver("p1", str(project_dir))
    saver.setup()
    tasks: TaskStoreProtocol = backend.open_tasks("p1", str(project_dir))
    assert store_path_for(project_dir).exists()
    backend.close_saver(saver)


def test_list_thread_ids_returns_distinct_threads(tmp_path: Path):
    """方言 SQL 下沉：列出 saver 内部表的全部线程。"""
    from langchain_core.messages import HumanMessage
    from langgraph.graph import END, START, StateGraph
    from typing_extensions import TypedDict

    backend = SqliteProjectBackend()
    saver = backend.open_saver("p1", str(tmp_path))
    saver.setup()

    class _S(TypedDict, total=False):
        messages: list

    graph = StateGraph(_S)
    graph.add_node("n", lambda _: {"messages": []})
    graph.add_edge(START, "n")
    graph.add_edge("n", END)
    compiled = graph.compile(checkpointer=saver)
    for tid in ("t-a", "t-b"):
        compiled.invoke({"messages": [HumanMessage(content="x")]},
                        {"configurable": {"thread_id": tid}})

    assert sorted(backend.list_thread_ids("p1", str(tmp_path))) == ["t-a", "t-b"]
    backend.close_saver(saver)


def _make_project(tmp_path: Path) -> tuple[ProjectService, str]:
    projects = ProjectService(FileJsonConfigRepository(tmp_path / "projects.json"))
    pid = projects.create(name="订单系统", desc="", dir_=str(tmp_path / "reqs"),
                          agents=["case_design"])["id"]
    return projects, pid


def test_project_checkpoints_accepts_injected_backend(tmp_path: Path):
    """注入端口实现后 ProjectCheckpoints 行为不变。"""
    projects, pid = _make_project(tmp_path)

    checkpoints = ProjectCheckpoints(projects, backend=SqliteProjectBackend())
    checkpoints.tasks_for(pid).start(
        task_id="t1", session_id="s1", agent_id="case_design",
        project_id=pid, perm_mode="default", request="跑一遍")
    assert [t.task_id
            for t in checkpoints.tasks_for(pid).unfinished(pid)] == ["t1"]
    checkpoints.saver_for(pid).setup()
    checkpoints.close_all()


def test_default_construction_keeps_current_behavior(tmp_path: Path):
    """默认构造（不传 backend）= 每项目 store.db：现有测试零改动的前提。"""
    projects, pid = _make_project(tmp_path)

    checkpoints = ProjectCheckpoints(projects)          # 不传 backend
    saver = checkpoints.saver_for(pid)
    assert saver.__class__.__name__ == "SqliteSaver"
    assert store_path_for(tmp_path / "reqs").exists()
    checkpoints.close_all()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_checkpoint_backend.py -v`
Expected: FAIL（`ModuleNotFoundError: aitester.storage.checkpoints` / `ImportError: build_checkpoint_backend`）

- [ ] **Step 3: 实现 storage/checkpoints.py（实现搬家，行为原样）**

`backend/src/aitester/storage/checkpoints.py`：

```python
"""智能体存储后端：LangGraph 检查点 + 业务任务表的项目级 SQLite 实现。

从 services/checkpoint_registry 搬家而来（实现原样，只挪位置）：
``open_saver`` / ``store_path_for`` / ``STORE_FILENAME`` 在原模块保留兼容 re-export。
方言细节（SqliteSaver 构造、``checkpoints``/``writes`` 表名、``store_path_for`` 路径规则）收在这里——
``ProjectCheckpoints`` 只依赖 ``ProjectStoreBackend`` 端口，切 PG 时新增
``PostgresProjectBackend`` 即可（见计划文档「存储扩展指南」）。
"""

from __future__ import annotations

import logging
from pathlib import Path

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver

from aitester.project_runtime import project_runtime_root
from aitester.storage.engines import StorageEngineError
from aitester.storage.ports import ProjectStoreBackend, TaskStoreProtocol
from aitester.storage.sqlite import open_store
from aitester.storage.task_store import TaskStore

logger = logging.getLogger(__name__)

STORE_FILENAME = "store.db"


def store_path_for(project_dir: str | Path) -> Path:
    """`{project.dir}/.AiTester/store.db`：检查点与任务表同库，跟着项目目录走。"""
    return project_runtime_root(project_dir) / STORE_FILENAME


def open_saver(db_path: str | Path) -> SqliteSaver:
    """官方 SQLite saver + 跨线程连接。

    `SqliteSaver` 内部用一把锁串行化访问，`check_same_thread=False` 正是它文档
    推荐的「单连接多线程」用法；而一次 run 的图装配与执行发生在 SSE 泵线程，
    与 `prepare` 所在线程不同，所以不能退到默认的 `check_same_thread=True`。
    """
    return SqliteSaver(open_store(Path(db_path), check_same_thread=False))


class SqliteProjectBackend:
    """每项目一个 store.db：检查点与任务表同库，跟着项目目录走（现行为不变）。

    `project_id` 参数在本实现里用不上（路径由 `project_dir` 决定）；PG 后端会用
    它做 schema 隔离——端口同时收两个标识正是为此。
    """

    def open_saver(self, project_id: str, project_dir: str) -> BaseCheckpointSaver:
        return open_saver(store_path_for(project_dir))

    def open_tasks(self, project_id: str, project_dir: str) -> TaskStoreProtocol:
        return TaskStore(store_path_for(project_dir))

    def list_thread_ids(self, project_id: str, project_dir: str) -> list[str]:
        """LangGraph 没有「列出全部线程」的公共 API：方言 SQL 查库内表。

        自开一条连接（WAL 下与 saver 连接互不阻塞），查完即关——不窥探
        saver 的 ``conn`` / ``lock`` 私有结构（换引擎后那些属性不存在）。
        """
        conn = open_store(store_path_for(project_dir))
        try:
            rows = conn.execute(
                "SELECT DISTINCT thread_id FROM checkpoints"
                " UNION SELECT DISTINCT thread_id FROM writes").fetchall()
        finally:
            conn.close()
        return [str(row[0]) for row in rows]

    def close_saver(self, saver: BaseCheckpointSaver) -> None:
        conn = getattr(saver, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                logger.warning("关闭检查点连接失败", exc_info=True)

    def close(self) -> None:
        """无进程级共享资源（每项目自开连接），无需收尾。"""


def build_checkpoint_backend(dsn: str) -> ProjectStoreBackend:
    """检查点轴装配点：空 DSN = 每项目 store.db（现行为）。

    未来 ``postgresql://`` 走 PostgresProjectBackend（见存储扩展指南）；
    引擎失败绝不静默回落。
    """
    dsn = (dsn or "").strip()
    scheme = dsn.split(":", 1)[0].lower() if dsn else "sqlite"
    if scheme in ("sqlite", ""):
        return SqliteProjectBackend()
    raise StorageEngineError(
        f"检查点存储引擎暂不支持：{scheme}（当前可用：sqlite）"
    )
```

（import 说明：`checkpoints` 从 `engines` 只拿 `StorageEngineError`——该类在 `engines/__init__.py` 顶部定义、早于尾部引擎注册 import，因此 `storage/__init__.py` 里两者的 import 顺序无环。）

- [ ] **Step 4: storage/__init__.py 导出装配工厂**

import 区补 `from aitester.storage.checkpoints import build_checkpoint_backend`，`__all__` 补该名字（`SqliteProjectBackend` 不导出——消费者只看端口与工厂）。

- [ ] **Step 5: 重写 checkpoint_registry.py（端口化 + 兼容 re-export）**

`backend/src/aitester/services/checkpoint_registry.py` 整体替换为：

```python
"""按项目持有项目库：LangGraph 检查点 + 业务任务表，每项目一个 `store.db`。

检查点存图状态：一次回答进行到一半（等人批、等作答）时，图状态存在这里，
同进程内 pending→resume 与重启后的待批卡恢复都靠它。任务表存「这次 run 是谁、
什么状态、用户原话、待答队列」，是启动恢复的调度源。

引擎细节（SqliteSaver 构造、方言 SQL、连接关闭）全部下沉到
`aitester.storage.checkpoints` 的 `ProjectStoreBackend` 实现；本模块只依赖端口，
`CHECKPOINT_DSN` 换后端（如未来 PG）时这里零改动。
"""

from __future__ import annotations

import logging
import threading

from langgraph.checkpoint.base import BaseCheckpointSaver

from aitester.services.project_config import ProjectService
from aitester.storage import (
    ProjectStoreBackend,
    TaskStoreProtocol,
    build_checkpoint_backend,
)
from aitester.storage.checkpoints import (  # noqa: F401  兼容 re-export
    STORE_FILENAME,
    open_saver,
    store_path_for,
)

logger = logging.getLogger(__name__)

__all__ = [
    "ProjectCheckpoints",
    "STORE_FILENAME",
    "open_saver",
    "store_path_for",
]


class ProjectCheckpoints:
    """按项目持有 saver 与任务表：同一项目内复用，跨项目各自一个库。"""

    def __init__(
        self, projects: ProjectService, backend: ProjectStoreBackend | None = None
    ) -> None:
        self._projects = projects
        # 默认后端 = 现行为（每项目 store.db）；生产装配由 main.py 注入
        # build_checkpoint_backend(s.checkpoint_dsn)，测试可不传零改动。
        self._backend = backend or build_checkpoint_backend("")
        self._savers: dict[str, BaseCheckpointSaver] = {}
        self._tasks: dict[str, TaskStoreProtocol] = {}
        self._lock = threading.Lock()

    def saver_for(self, project_id: str) -> BaseCheckpointSaver:
        """该项目的检查点 saver：同一项目内复用，跨项目各自一个库。

        saver 必须跨请求活着（pending→resume 是两个请求，重启恢复也要读同一个库），
        所以不能 per-build 新建；线程安全由后端实现负责（SQLite saver 自带锁）。
        """
        with self._lock:
            saver = self._savers.get(project_id)
            if saver is not None:
                return saver
            saver = self._backend.open_saver(
                project_id, self._projects.get(project_id)["dir"])
            self._savers[project_id] = saver
            return saver

    def tasks_for(self, project_id: str) -> TaskStoreProtocol:
        """该项目的任务表：连接策略由后端实现自管（SQLite 版每次操作自开连接）。"""
        with self._lock:
            task = self._tasks.get(project_id)
            if task is not None:
                return task
            task = self._backend.open_tasks(
                project_id, self._projects.get(project_id)["dir"])
            self._tasks[project_id] = task
            return task

    def pending_checkpoint(self, project_id: str, thread_id: str) -> tuple[bool, list[dict]]:
        """该线程是否还有中断载荷，以及那些载荷本身。

        启动恢复靠它区分两种 unfinished：真挂着等批（有中断）与跑到一半被杀（没有）——
        后者没法续，只能标 abandoned。载荷返回出去是为了把待批队列也恢复出来：
        没有队列，`resume_stream` 会判成「无决策可喂」而永远 400。
        只用 LangGraph 公共 API（setup/get_tuple），留在服务层。
        """
        saver = self.saver_for(project_id)
        saver.setup()
        tuple_ = saver.get_tuple({"configurable": {"thread_id": thread_id}})
        if tuple_ is None:
            return False, []
        values: list[dict] = []
        for _, channel, value in (getattr(tuple_, "pending_writes", None) or []):
            if channel != "__interrupt__":
                continue
            for item in value if isinstance(value, list) else [value]:
                payload = getattr(item, "value", None)
                if isinstance(payload, dict):
                    values.append(payload)
        return bool(values), values

    def prune_orphan_threads(self, project_id: str, keep: set[str]) -> int:
        """删掉没有未完成任务认领的检查点线程。

        终态收尾会删线程，但进程在收尾前被杀、或旧版本留下的线程会残留；
        启动时以任务表的未完成任务为白名单，其余一律清掉。
        「列出全部线程」是引擎方言（表名/连接方式），走后端端口。
        """
        saver = self.saver_for(project_id)
        saver.setup()
        project_dir = self._projects.get(project_id)["dir"]
        stale = [
            t for t in self._backend.list_thread_ids(project_id, project_dir)
            if t not in keep
        ]
        for thread_id in stale:
            saver.delete_thread(thread_id)
        return len(stale)

    def close_all(self) -> None:
        """进程退出前关连接。连接关闭失败只留日志：退出路径上已无补救手段。"""
        with self._lock:
            savers = list(self._savers.values())
            self._savers.clear()
            self._tasks.clear()
        for saver in savers:
            self._backend.close_saver(saver)
        self._backend.close()
```

- [ ] **Step 6: main.py 注入检查点后端**

`backend/src/aitester/main.py`：

1. import 区补 `from aitester.storage import build_checkpoint_backend`（与现有 `from aitester.storage import build_platform_storage` 合并为一行）。
2. 构造行替换：

```python
    checkpoints = ProjectCheckpoints(project_config)
```

改为：

```python
    # 检查点轴独立装配：CHECKPOINT_DSN 留空 = 每项目 store.db（现行为）
    checkpoints = ProjectCheckpoints(
        project_config, backend=build_checkpoint_backend(s.checkpoint_dsn)
    )
```

- [ ] **Step 7: 运行检查点后端测试**

Run: `cd backend && uv run pytest tests/test_checkpoint_backend.py -v`
Expected: PASS（6 个用例）

- [ ] **Step 8: 现有检查点测试零改动通过（搬家等价性关口）**

Run: `cd backend && uv run pytest tests/test_checkpointer_scope.py tests/test_sqlite_saver.py tests/test_task_store.py -v`
Expected: 全部 PASS——`open_saver` / `ProjectCheckpoints` 经兼容 re-export 与默认后端零改动通过，`prune_orphan_threads` 端到端行为不变。

- [ ] **Step 9: 全量回归**

Run: `cd backend && uv run pytest -q`
Expected: 全部通过（MySQL 门控用例 skip）。

- [ ] **Step 10: 架构约束校验（检查点轴的去硬编码验收）**

用 Grep 工具搜 `backend/src/aitester/services` 下 `storage\.engines|pymysql|sqlite3|SqliteSaver|langgraph\.checkpoint\.sqlite`，期望零匹配（`checkpoint_registry` 的 re-export 行只含 `storage.checkpoints`，不命中任何模式；`langgraph.checkpoint.base` 的 `BaseCheckpointSaver` 是引擎中立类型，允许）。

- [ ] **Step 11: Commit**

```bash
git add backend/src/aitester/storage/checkpoints.py backend/src/aitester/storage/__init__.py backend/src/aitester/services/checkpoint_registry.py backend/src/aitester/main.py backend/tests/test_checkpoint_backend.py
git commit -m "refactor(storage): 检查点轴端口化——SqliteProjectBackend 落地，ProjectCheckpoints 去引擎硬编码，行为零变化"
```

---

## 存储扩展指南（新引擎接入 playbook）

> 本节是「低成本甚至零改动换引擎」的验收说明：一期完成后，下述接入均**不动服务层与 main.py 的任何业务行**。

### A. 平台轴：新增 PostgreSQL 引擎（`STORAGE_DSN=postgresql://...`）

1. `backend/pyproject.toml`：dependencies 加 `psycopg[binary]>=3.2`（同步驱动，与现有同步端口匹配）。
2. 新建 `backend/src/aitester/storage/engines/postgres/`（三个文件，与 `mysql/` 逐一同构）：
   - `connection.py`：`parse_dsn`（`postgresql://user:pass@host:5432/db`，密码同样 URL 编码）+ 连接 + DDL。`doc`/`content` 列用 `TEXT` 或 `JSONB`——`JSONB` 顺带校验 JSON 合法性并支持将来索引，但整文档读回仍走 `json.loads`/`json.dumps`，端口实现零差异；
   - `repos.py`：`PostgresConfigRepository` / `PostgresLogStore`——配置 upsert 用 `INSERT ... ON CONFLICT (namespace) DO UPDATE SET doc = EXCLUDED.doc`（与 SQLite 版同形）；**日志同样用分块行**（`chunk_id BIGSERIAL PRIMARY KEY`，append = 纯 INSERT，read 按 `chunk_id` 拼接）；
   - `__init__.py`：`postgres_engine` bundle 工厂 + `register_engine("postgresql", postgres_engine)` + 复用 `migrate_json_store`（零改动）。
3. `backend/src/aitester/storage/engines/__init__.py` 注册区追加一行 import。
4. `backend/.env.example` 的 `STORAGE_DSN` 注释补 postgresql 示例。
5. 测试镜像 `test_mysql_integration.py` 的门控模式（`AITESTER_PG_DSN`）。

改动清单到此为止——`main.py`、`services/`、`storage/ports.py`、迁移器、现有测试零改动。这就是端口-适配器的验收标准。

### B. 检查点轴：切 PG 检查点（`CHECKPOINT_DSN=postgresql://...`）

1. 依赖：`langgraph-checkpoint-postgres`。
2. `storage/checkpoints.py` 新增 `PostgresProjectBackend`：
   - `open_saver(project_id, project_dir)`：官方 PG saver。`langgraph-checkpoint-postgres` **原生同时提供同步 `PostgresSaver` 与异步 `AsyncPostgresSaver`**，直接取同步版即可，不存在「同步调用需评估事件循环策略」的接入障碍；端口已为此预留（`list_thread_ids`/`close_saver` 由后端自实现，不依赖 saver 公共 API 之外的内部结构）；
   - 隔离策略：按 `project_id` 建 schema（`CREATE SCHEMA IF NOT EXISTS` + `SET search_path`）——这正是端口同时收 `project_id` 与 `project_dir` 的原因；
   - `list_thread_ids`：PG 方言查 `checkpoints` / `checkpoint_writes` 表；
   - `open_tasks`：`TaskStore` 的 PG 版（SQL 方言逐条替换），实现同一 `TaskStoreProtocol`。
3. `build_checkpoint_backend` 加 `postgresql` 分支。
4. `ProjectCheckpoints`、chat 服务、启动恢复逻辑零改动。

### C. 何时把「文档行」升级为「拆列表」

- 触发条件：某槽位需要 SQL 级查询/聚合/分页（如测试执行记录超 10 万条、要按状态/项目出报表）。
- 演进路径：只升级该槽位的仓库实现（如 `test_run_records` 换成拆表的仓库类），`PlatformStorage` 字段类型仍是 `ConfigRepository` 协议——服务层的 `load()/save()` 调用点不变；确需查询语义时为该服务定义专属端口（如 `TestRunQueryPort`），仍是「换实现、不改消费方」。
- 引擎注册表与其他槽位零影响——局部演进，不掀屋顶。

---

## Verification（全量验证清单）

1. **全量测试**：`cd backend && uv run pytest -v`
   - 预期：全部通过；`test_mysql_integration.py` / `test_mysql_wiring.py` 在未设置 `AITESTER_MYSQL_DSN` 时显示 skip（`s`），不装 MySQL 的 CI 不红。
2. **MySQL 真库验证**（有库时执行）：

   ```powershell
   docker run --rm -e MYSQL_ROOT_PASSWORD=root -e MYSQL_DATABASE=aitester_test -p 3306:3306 mysql:8
   cd backend
   $env:AITESTER_MYSQL_DSN = 'mysql://root:root@127.0.0.1:3306/aitester_test'
   uv run pytest tests/test_mysql_infra.py tests/test_mysql_integration.py tests/test_mysql_wiring.py -v
   ```

   - 预期：基础设施 5 + 集成 6 + 接线 1 全部 PASS。
3. **架构约束**（用 Grep 工具校验）：
   - `backend/src/aitester/services`、`backend/src/aitester/interaction`、`backend/src/aitester/knowledge` 下搜 `storage\.engines|pymysql|sqlite3|SqliteSaver|langgraph\.checkpoint\.sqlite` → 零匹配；
   - `backend/src/aitester/main.py` 的存储相关符号只有 `build_platform_storage` / `build_checkpoint_backend` / `StoragePaths`，无任何引擎类名。
4. **引擎切换演练**（手动，真实 `~/.AiTester`）：
   - `STORAGE_DSN` 留空启动 → `~/.AiTester/platform.db` 生成、存量 JSON 已导入（原 JSON 文件保留不删）；
   - `STORAGE_DSN=mysql://...` 启动 → MySQL 建表、同一批存量导入；API 增删改查正常；
   - 切回 `STORAGE_DSN=json://` → 旧 JSON 数据原样可读（注意：无反向同步——库→JSON 不回写，切回看到的是离开 JSON 模式时的旧数据，属预期）；
   - `CHECKPOINT_DSN` 留空 → 每项目 `store.db` 与改造前逐字节一致。
5. **冒烟**：`cd backend && uv run python -c "from aitester.main import app"` 无异常（模块级 app 构造走默认 SQLite 引擎，首次会在真实 `~/.AiTester` 建 `platform.db` 并幂等导入存量）。
6. **清理评审取证脚本**：删除仓库根下的 `_bench_logs_tmp.py` / `_bench_logs_review_tmp.py`（只用于本次评审的性能实测，不入库）；`git status` 确认无残留。

---

## 二期扩展预留（借鉴 WeKnora 生产实践）

> 本节**只做架构预留说明，不改动一期 Task 1~6 的落地路径**。以下 9 项来自 `D:\code\github\WeKnora` 存储链路的生产验证经验，与 AiTester 现有「端口-适配器 + 引擎注册表」设计同源，均可在不破坏现有接口的前提下增量接入。每条标注「触发条件」，避免过度设计——只有真出现该场景才落地。

### 总览

| # | WeKnora 设计 | 解决的问题 | AiTester 接入位点 | 触发条件 |
|---|---|---|---|---|
| 1 | 双路径注册（env store + DB store 多实例） | 同一引擎类型注册多个独立实例 | `storage/engines/__init__.py` 注册表 | 多数据源 / 多租户分库 |
| 2 | `EngineFactory` 闭包注入 | 工厂需 DB、审计等外部依赖且不能循环导入 | `build_platform_storage` 内部 | 引擎构造需要运行时依赖 |
| 3 | generation 计数器 + singleflight + 失败冷却 | 引擎重建与并发注册互相覆盖、惊群 | 注册表缓存重建 | 支持热切换 / 热重载 |
| 4 | SSRF 地址白名单前置校验 | 用户填写的连接地址可探测内网 | DSN 解析后、任何 I/O 前 | DSN 可由终端用户配置 |
| 5 | 敏感字段 AES-GCM 加密 + 掩码输出 | 密码/APIKey 明文入库、API 回显泄露 | 引擎连接配置持久化 | 引入「可管理连接配置」功能 |
| 6 | 引擎绑定删除保护（活跃绑定计数） | 删除仍被业务引用的引擎导致悬空 | 注册表 unregister | 引擎删除走 API |
| 7 | `DB_DRIVER` 顶层单开关切换 | 单进程一键切方言、schema 全量分离 | 已有 `STORAGE_DSN` scheme 分发即可覆盖 | 无需单独引入 |
| 8 | 连接测试自动探测引擎版本（ES v7/v8） | 后端版本差异导致协议不兼容 | `test_connection` 端口 | 接入版本敏感引擎（ES/OpenSearch） |
| 9 | SQLite / PG 独立 migrations 目录 | 运行时拼接 DDL 方言易错 | 各引擎子包内自带 DDL | 引入第二种关系库时 |

### 与一期设计的关系（取舍说明）

- **第 7 项已被一期覆盖**：AiTester 用 `STORAGE_DSN` 的 URL scheme 直接分发到注册表，等价于 WeKnora 的 `DB_DRIVER` 顶层开关，且粒度更细（两条轴各自独立）。**无需引入额外开关**，仅作为「设计已被验证」的佐证。
- **第 9 项与一期一致**：一期已把 DDL 下沉到各引擎子包（`engines/sqlite/`、`engines/mysql/`），未来 `engines/postgres/` 自带迁移文件——这正是 WeKnora 独立 migrations 目录的同一种做法。**无需额外动作**。
- **第 1、3 项属同一演进方向**：一期注册表是「scheme → 单例 bundle」；WeKnora 的 `RetrieveEngineRegistry` 支持「同一 scheme 多个按 ID 区分的实例 + generation 防覆盖」。当 AiTester 出现多数据源需求时，把注册表键从 `scheme` 扩为 `(scheme, instance_id)` 即可，`PlatformStorage` 端口不变。

### 落地时的关键约束（避免踩 WeKnora 踩过的坑）

1. **SSRF 校验必须在任何网络 I/O 之前**：`parse_dsn` 完成后立即校验 host/port，禁止先 `connect()` 再校验（否则已发生探测）。内网网段、回环、云元数据地址（`169.254.169.254`）统一拒绝。
2. **敏感字段「写加密、读解密、序列化掩码」三态分离**：持久化层存密文，运行时内存存明文，API 响应永远返回掩码占位符（如 `****`）——三者不可混用，避免掩码值被误当作真实密码回写。
3. **删除保护用「先计数后删」的原子序**：先 `COUNT(*)` 活跃绑定，为 0 才执行删除；并发下用事务或 CAS 兜底，杜绝「计数为 0 后被并发绑定、再删除」的窗口。
4. **失败冷却区分 sentinel 错误**：工厂需区分 `NotFound`（配置不存在，立即失败）/ `Unavailable`（引擎暂时不可达，可重试）/ `Forbidden`（鉴权失败，不重试），据此决定异步任务的重试策略，避免无意义重试放大故障。
5. **singleflight + generation 组合**：重建期间到达的注册请求应「丢弃本次重建结果、保留新注册」，WeKnora 用 `storeGen` 计数器比对实现——AI 侧若做热重载，务必保留这个比对，否则会覆盖并发写入的新实例。

> 以上均为**二期按需增量**，一期交付不含这些实现；本文档保留此章节以保证后续接入时接口演进的连续性，不引入任何一期代码改动。