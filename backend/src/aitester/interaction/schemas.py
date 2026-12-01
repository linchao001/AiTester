from typing import Literal

from pydantic import BaseModel, Field, model_validator


class EchoRequest(BaseModel):
    session_id: str = "default"
    message: str = Field(min_length=1)


class EchoResponse(BaseModel):
    reply: str
    trace: list[str]


class SendRequest(BaseModel):
    # 空串 = 服务端新建会话；sess_* 续写；其余形态按临时键处理（chat.py 三态判据）
    session_id: str = ""
    message: str = Field(min_length=1)
    agent_id: str = "case_design"
    # 必填判据在 service 层：必须先选项目
    project_id: str = ""
    # 三档权限（第 5 片）：缺省 free = 零行为变化；合法性由 auth_rules.validate_perm_mode 判，
    # 这里不做 Literal——旧客户端不发这字段，而中文 detail 要过路由的 _GUARD_MAP
    perm_mode: str = "free"


class StreamStopRequest(BaseModel):
    # start 事件里下发的 uuid4().hex；已结束或不存在的 run 一律 404
    run_id: str


class StreamStopResponse(BaseModel):
    ok: bool


class StepInfo(BaseModel):
    tool: str
    ok: bool
    round: int
    detail: str


class ApproveRequest(BaseModel):
    """只登记决策；续跑是另一条请求，两步分开才好收敛重复提交与双弹层。"""

    run_id: str
    call_id: str
    decision: Literal["approve", "reject"]
    remember: bool = False


class AnswerRequest(BaseModel):
    """问答卡的作答：定位与 ApproveRequest 同键，值是逐题作答（键 = 问题 id）。"""

    run_id: str
    call_id: str
    answers: dict[str, str]

    @model_validator(mode="after")
    def _require_answers(self) -> "AnswerRequest":
        """空作答与错形状同罪（与 gate.answers_from 同一口径）：不把空串放进去写正文。"""
        if not self.answers:
            raise ValueError("answers must not be empty")
        return self


class ResumeRequest(BaseModel):
    # 与 StreamStopRequest 同键：续跑、停止、批准三者都以 run_id 定位同一条待批
    run_id: str


class AskQuestion(BaseModel):
    """问答卡里的一道题：`id` 是作答键，`default` 是用户跳过时直接写进正文的表述。"""

    id: str
    question: str
    default: str = ""


class PendingCallInfo(BaseModel):
    """一张待批卡：默认是授权卡，与后端 wait 事件六键逐字对齐（R11）。

    `kind="ask"` 时是整组问答卡：六键不适用，改由 `title` + `questions` 承载。
    两张卡共用一条 wait 通道与一条续跑路径，前端按 `kind` 分派渲染。
    """

    call_id: str
    kind: str = "auth"
    title: str = ""
    questions: list[AskQuestion] = Field(default_factory=list)
    tool: str = ""
    action: str = ""
    target: str = ""
    command: str = ""
    cwd: str = ""

    @model_validator(mode="after")
    def _require_per_kind(self) -> "PendingCallInfo":
        if self.kind == "ask" and not self.questions:
            raise ValueError("ask card requires at least one question")
        return self


class PendingDecidedCall(PendingCallInfo):
    """已答项：六键照给，多一个 decision——刷新后痕迹卡要能还原「批准/拒绝的是哪一次」。"""

    decision: str


class PendingRunInfo(BaseModel):
    run_id: str
    session_id: str         # 待批停止后这条会话才第一次落盘：前端按它判断要不要重拉正文
    perm_mode: str          # 锁档：卡片按挂起时那一档展示，不受用户事后切档影响
    prefix: str             # 已投递正文前缀：刷新后气泡照显示（裁定 8）
    steps: list[StepInfo]
    waiting: list[PendingCallInfo]
    decided: list[PendingDecidedCall]
    created_at: float


class PendingResponse(BaseModel):
    runs: list[PendingRunInfo]


class ModelInfo(BaseModel):
    id: str
    enabled: bool
    max_output: int
    context: int
    name: str | None = None
    caps: list[str] = []
    note: str | None = None
    recommended: bool = False


class ProviderUrlOption(BaseModel):
    label: str
    value: str


class ProviderInfo(BaseModel):
    id: str
    name: str
    base_url: str
    has_key: bool
    key_masked: str
    models: list[ModelInfo]
    proto: str | None = None
    key_prefix: str | None = None
    freeze_url: bool = False
    base_options: list[ProviderUrlOption] = []


class ModelsResponse(BaseModel):
    default_uid: str
    providers: list[ProviderInfo]


class KeyUpdate(BaseModel):
    api_key: str | None = None


class EnabledUpdate(BaseModel):
    enabled: bool


class ProviderTestRequest(BaseModel):
    api_key: str | None = None


class ProviderTestResponse(BaseModel):
    ok: bool
    latency_ms: int | None = None
    reason: str | None = None


class DefaultUpdate(BaseModel):
    uid: str


class ToolInfo(BaseModel):
    id: str
    group: str
    icon: str
    label: str
    os: str
    desc: str
    enabled: bool
    available: bool
    unavailable_reason: str | None
    carried_by: list[str]


class AgentInfo(BaseModel):
    id: str
    icon: str
    name: str
    desc: str
    prompt: str
    default_uid: str
    effective_uid: str
    tool_ids: list[str]


class CapabilityResponse(BaseModel):
    tools: list[ToolInfo]
    agents: list[AgentInfo]


class AgentDefaultUpdate(BaseModel):
    uid: str


class AgentToolsUpdate(BaseModel):
    tool_ids: list[str] = []


class ToolEnabledUpdate(BaseModel):
    enabled: bool


class MemoryRuntimeInfo(BaseModel):
    """记忆层运行态：state ∈ disabled/idle/starting/ready/failed。"""

    state: str
    error: str = ""
    mode: str = ""
    enabled: bool = False
    root: str = ""


class MemoryLlmView(BaseModel):
    uid: str = ""
    base_url: str = ""
    model: str = ""
    max_tokens: int = 2000
    has_key: bool = False
    key_masked: str = ""


class MemoryEmbeddingView(BaseModel):
    base_url: str = ""
    model: str = ""
    dimensions: int = 1024
    has_key: bool = False
    key_masked: str = ""


class MemoryRecallView(BaseModel):
    limit: int = 6
    min_score: float = 0.4


class MemoryWriteView(BaseModel):
    enabled: bool = True


class MemoryConfigResponse(BaseModel):
    enabled: bool
    mode: str
    mode_notes: dict[str, str] = {}
    llm: MemoryLlmView
    embedding: MemoryEmbeddingView
    recall: MemoryRecallView
    write: MemoryWriteView
    runtime: MemoryRuntimeInfo


class MemoryEnabledUpdate(BaseModel):
    enabled: bool


class MemoryModeUpdate(BaseModel):
    # 合法性由服务层判（中文 detail 要过路由），这里不做 Literal
    mode: str


class MemoryLlmUpdate(BaseModel):
    uid: str | None = None
    base_url: str | None = None
    # 空串 = 不改（前端不回传明文 Key）
    api_key: str | None = None
    model: str | None = None
    max_tokens: int | None = None


class MemoryEmbeddingUpdate(BaseModel):
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    dimensions: int | None = None


class MemoryRecallUpdate(BaseModel):
    limit: int | None = None
    min_score: float | None = None


class MemoryWriteUpdate(BaseModel):
    enabled: bool


class ProjectInfo(BaseModel):
    """项目条目。"""

    id: str
    name: str
    desc: str
    dir: str
    agents: list[str]
    session_count: int = 0
    # 无默认值：可达与否必须每次现探测，给个「可达」默认就等于把没探过的项目伪装成能写
    dir_exists: bool


class ProjectsResponse(BaseModel):
    projects: list[ProjectInfo]


class ProjectCreateRequest(BaseModel):
    name: str
    desc: str = ""
    dir: str
    agents: list[str]


class ProjectUpdateRequest(BaseModel):
    name: str
    desc: str = ""
    agents: list[str]
    # 不可改字段：不传即不改，传了必须与原值相同（判等在服务层）
    dir: str | None = None


class PickDirRequest(BaseModel):
    """`path` 非空且是本机真实目录时，作为选择器的初始位置；无效值静默回落。"""

    path: str = ""


class PickDirResponse(BaseModel):
    """`path` 为空串 = 用户取消了弹窗，不是错误。"""

    path: str


class SessionInfo(BaseModel):
    id: str
    agent_id: str
    project_id: str
    title: str
    created_at: int
    updated_at: int
    message_count: int


class SessionsResponse(BaseModel):
    sessions: list[SessionInfo]


class ChatMessageInfo(BaseModel):
    role: str
    content: str
    ts: int
    steps: list[StepInfo] | None = None
    stopped: bool = False      # 读侧字段只增不删：GET /{sid}/messages 向后兼容


class SessionMessagesResponse(BaseModel):
    session_id: str
    messages: list[ChatMessageInfo]


class DeviceInfo(BaseModel):
    """设备条目：connected / latency_ms / probe_reason 是读侧现探测的组合字段，不落盘。

    SSH 账号按设备类型取默认值，不作为设备字段对外暴露。
    """

    id: str
    name: str
    kind: str = ""
    addr: str
    connected: bool
    latency_ms: int | None = None
    probe_reason: str = ""
    updated: str


class DevicesResponse(BaseModel):
    devices: list[DeviceInfo]


class DeviceCreateRequest(BaseModel):
    name: str
    kind: str = ""
    addr: str


class DeviceUpdateRequest(BaseModel):
    name: str
    kind: str = ""
    addr: str


class DeployStartRequest(BaseModel):
    device_ids: list[str] = Field(default_factory=list)
    package_url: str


class DeployTaskInfo(BaseModel):
    """部署任务快照：log 只返回 offset 之后的增量，next_offset 供前端下次续读。"""

    task_id: str
    device_id: str
    device_name: str
    host: str
    status: str
    log: str = ""
    next_offset: int = 0
    error: str = ""
    started_at: float
    finished_at: float | None = None


class DeployTasksResponse(BaseModel):
    tasks: list[DeployTaskInfo]


class DeployRecordInfo(BaseModel):
    """部署记录摘要：刷新页面或重启进程后仍可回看。"""

    task_id: str
    device_id: str
    device_name: str
    host: str
    package_url: str
    status: str
    error: str = ""
    started_at: float
    finished_at: float | None = None


class DeployRecordsResponse(BaseModel):
    records: list[DeployRecordInfo]


class DeployRecordLogResponse(BaseModel):
    task_id: str
    status: str
    log: str = ""
    next_offset: int = 0
    error: str = ""


class TestProjectInfo(BaseModel):
    """自动化测试项目：登记仓库 SSH 链接与执行档案，指令本身随每次请求传入。"""

    id: str
    name: str
    desc: str = ""
    repo_ssh: str
    default_device_id: str = ""
    workdir: str = ""
    command: str = ""
    python_version: str = "3.12"
    install_command: str = ""
    env_vars: dict[str, str] = Field(default_factory=dict)
    timeout: int | None = None
    report_entry: str = ""
    junit_path: str = ""
    # 执行记录的「重跑失败用例」入口开关，默认关闭
    rerun_failed: bool = False
    updated: str


class TestProjectsResponse(BaseModel):
    projects: list[TestProjectInfo]


class TestProjectCreateRequest(BaseModel):
    name: str
    desc: str = ""
    repo_ssh: str
    default_device_id: str = ""
    workdir: str = ""
    command: str = ""
    python_version: str = "3.12"
    install_command: str = ""
    env_vars: dict[str, str] = Field(default_factory=dict)
    timeout: int | None = None
    report_entry: str = ""
    junit_path: str = ""
    rerun_failed: bool = False


class TestProjectUpdateRequest(BaseModel):
    name: str
    desc: str = ""
    repo_ssh: str
    default_device_id: str = ""
    workdir: str = ""
    command: str = ""
    python_version: str = "3.12"
    install_command: str = ""
    env_vars: dict[str, str] = Field(default_factory=dict)
    timeout: int | None = None
    report_entry: str = ""
    junit_path: str = ""
    rerun_failed: bool = False


class TestWorkspaceInfo(BaseModel):
    """自动化仓库工作区的只读状态（准备过程中可能短暂为未就绪）。"""

    repo_dir: str
    workdir: str = ""
    cloned: bool
    commit: str = ""
    env_ready: bool = False
    deps_hash: str = ""
    python_version: str = ""


class TestRunStartRequest(BaseModel):
    project_id: str
    device_id: str = ""
    # 留空则回退项目档案里的默认指令
    command: str = ""
    mode: str = "direct"


class TestRunInfo(BaseModel):
    """一次执行的快照：log 只返回 offset 之后的增量，next_offset 供前端下次续读。"""

    run_id: str
    project_id: str
    project_name: str
    device_id: str
    device_name: str
    host: str
    repo_ssh: str
    command: str
    mode: str = "direct"
    status: str
    log: str = ""
    next_offset: int = 0
    error: str = ""
    exit_code: int | None = None
    git_commit: str = ""
    report_path: str = ""
    total_cases: int = 0
    passed_cases: int = 0
    failed_cases: int = 0
    skipped_cases: int = 0
    started_at: float
    finished_at: float | None = None


class TestRunsResponse(BaseModel):
    runs: list[TestRunInfo]


class TestRunLogResponse(BaseModel):
    run_id: str
    status: str
    log: str = ""
    next_offset: int = 0
    error: str = ""
    exit_code: int | None = None
    report_path: str = ""


class TestRunStopResponse(BaseModel):
    ok: bool


class TestRunDeleteRequest(BaseModel):
    run_ids: list[str] = Field(default_factory=list)


class TestRunDeleteResponse(BaseModel):
    deleted: int
    skipped_unsettled: int
