# AiTester · 测试智能体

面向测试设计的对话式工作台：按项目组织会话与产出，可配置模型与工具，支持知识库浏览与助手协作。

## 功能

- **项目**：绑定本地工作目录与启用的智能体；平台产物统一落在项目下的 `.AiTester/`（会话 `session_history/`、用例设计 `design/`、检查点与任务表 `store.db`、知识库 `knowledge/` 挂载），保持项目根干净
- **聊天**：多轮对话、会话列表与搜索、真实工具调用过程展示；可停止生成、对待执行操作做批准/拒绝
- **权限档位**：🛡 三档（自由 / 边界 / 严格）控制写文件、命令与知识库写入是否需确认
- **用例设计智能体**：围绕项目目录做测试设计；可委派只读子智能体并行检索，过程以折叠卡片展示
- **设置**：模型（Key 仅本机保存）、智能体默认模型与携带工具、本机可用工具启停（不可用的会标灰并说明原因）
- **知识库 `/kb`**：目录浏览与编辑；右侧助手只检索与起草，确认后才写入磁盘，索引随后自动更新

> 项目目录不可达时无法发送与落盘，请到项目页核对路径。

### 应用级配置：`~/.AiTester`

跨项目共享的运行期配置放在用户主目录下的 `~/.AiTester/`，不写进代码仓库：

| 文件 | 内容 |
|------|------|
| `model_config.json` | 模型服务商、模型清单与 API Key（明文，仅本机） |
| `capability_config.json` | 智能体默认模型与携带工具、本机工具启停 |
| `projects.json` | 项目注册表（名称、目录、启用的智能体、知识库别名） |

它属于「本机一次配置、所有项目共用」，删除即回到初始状态（需要重新配置模型与项目），备份时请一并带走。

### 项目目录里的 `store.db`

每个项目的 `.AiTester/store.db` 是 SQLite 库，存两样东西：LangGraph 的**检查点**（图状态）和业务**任务表**（`agent_task`，记录 run 的状态、用户原话、已投递前缀与待答队列）。

检查点只服务一次回答内的挂起与续跑：回答进行到一半（等人批、等作答）时，状态落在这里，批准或作答之后从同一个线程继续；跑完的检查点在收尾时删除。任务表是启动恢复的调度源：后端重启后会扫描未完成任务，检查点里有中断载荷的重新挂回待批表，刷新页面那张卡还在，可以继续批准/作答（之前的决策不跨重启保留，需要重新确认）；崩溃时正在执行、没有中断载荷的任务不会自动续跑，会标为 `abandoned` 保留历史，避免重复执行有副作用的工具。终态任务行保留 30 天供排查，之后自动清理。问答过程本身只走实时流，不落事件流水。

库跟着项目目录走：拷走目录即搬家，删掉目录即清空。它由程序自动创建，不需要手工维护，也不建议手工编辑。

### 项目目录里的会话与知识库

- **`session_history/<智能体 id>/`**：会话列表与逐轮对话正文（`index.json` + 每会话一个 `.jsonl`），是聊天历史的唯一真相。
- **`knowledge/`**：共享业务知识库的挂载点（指向 Reme 实体目录），由 `/kb` 页面浏览与维护。

> 记忆层（个人记忆、核心记忆 `MEMORY.md`、每日/长期记忆）已下线，等新的记忆底座接入后再补。

## 环境要求

| 组件 | 要求 | 说明 |
|------|------|------|
| Python | ≥ 3.11 | 可由 `uv` 自动下载，不必本机预装 |
| [uv](https://docs.astral.sh/uv/) | 最新版 | 后端依赖与虚拟环境管理 |
| Node.js | LTS（含 npm） | 前端构建与开发服务器 |
| 操作系统 | Windows / macOS / Linux | 一键脚本见下 |

一键脚本在缺少 `uv` / Node.js 时会**先自动安装再启动**（Windows 优先 winget/choco；Unix 优先 brew/apt/dnf 等）。

## 安装与启动

### 一键安装并启动（推荐）

**Windows（PowerShell）**

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dev.ps1
# 5173 被占用时换端口：
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dev.ps1 -FrontendPort 5175
```

**macOS / Linux / WSL / Git Bash**

```bash
bash scripts/dev.sh
# 5173 被占用时换端口：
FRONTEND_PORT=5175 bash scripts/dev.sh
```

脚本会依次：检查并安装运行环境 → `uv sync` / `npm install` → 同时拉起前后端；就绪后打开提示地址（默认 http://localhost:5173 ）。  
Ctrl+C（或 Windows 下按任意键）停止，并清理相关进程。

首次运行若尚无 `backend/.env`，会从 `backend/.env.example` 自动复制一份（可选种子 Key）；模型与能力也可在启动后于「⚙ 设置」中配置。

### 手动安装依赖（可选）

若不想用一键脚本装工具链，可先自行安装：

```bash
# uv：https://docs.astral.sh/uv/getting-started/installation/
# Node.js LTS：https://nodejs.org/

cd backend && uv sync
cd ../frontend && npm install
# 可选：cp backend/.env.example backend/.env
```

### 分别启动

**后端**

```bash
cd backend
uv sync
uv run uvicorn aitester.main:app --host 127.0.0.1 --port 8000 --reload
```

**前端**

```bash
cd frontend
npm install
npm run dev          # http://localhost:5173
```
