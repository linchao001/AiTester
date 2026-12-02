from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import FastAPI

from aitester.adapters.tools import FileObservationStore
from aitester.config import Settings, app_data_dir, get_settings
from aitester.interaction.autotest_projects import router as test_projects_router
from aitester.interaction.autotest_runs import router as test_runs_router
from aitester.interaction.deploy import router as deploy_router
from aitester.interaction.devices import router as devices_router
from aitester.interaction.memory import router as memory_router
from aitester.interaction.pick_dir import router as pick_dir_router
from aitester.interaction.project_browse import router as project_browse_router
from aitester.interaction.projects import router as projects_router
from aitester.interaction.router import router
from aitester.knowledge import WeKnoraClient, router as knowledge_router
from aitester.knowledge.config import KnowledgeConfigService
from aitester.interaction.sessions import router as sessions_router
from aitester.services import CapabilityConfigService, ChatService
from aitester.services.agent_runtime import AgentRuntime
from aitester.services.autotest_project_config import TestProjectService
from aitester.services.autotest_run import TestRunService
from aitester.services.autotest_workspace import WorkspaceService
from aitester.memory.service import MemoryService
from aitester.services.checkpoint_registry import ProjectCheckpoints
from aitester.services.device_config import DeviceService
from aitester.services.device_probe import SshDeviceProbe
from aitester.services.deploy import DeployService
from aitester.services.memory_config import MemoryConfigService
from aitester.services.model_config import ModelConfigService
from aitester.services.pending import PendingRegistry
from aitester.services.project_config import ProjectService, dir_exists
from aitester.services.run_registry import RunRegistry
from aitester.services.session_locator import SessionLocator
from aitester.storage import (
    StoragePaths,
    build_checkpoint_backend,
    build_platform_storage,
)

logger = logging.getLogger(__name__)


def _recover_unfinished_runs(
    checkpoints: ProjectCheckpoints,
    projects: ProjectService,
    chat_service: ChatService,
) -> None:
    """启动恢复：任务表是调度源，检查点只提供图状态。

    两种 unfinished 分开处理：
    - **检查点里有中断载荷** → 真挂在等人批。用任务行重新 `prepare`，把条目补回
      内存待批表；用户刷新页面就能看到那张卡并继续批准/作答。
    - **没有中断载荷** → 跑到一半进程被杀。图状态不完整，不能自动续跑（会重复执行
      有副作用的工具），标 `abandoned` 保留历史，并删掉检查点线程。

    单个项目/任务出错只留日志：启动阶段不能让一条坏记录把整个服务拦下。
    """
    for project in projects.list_projects():
        pid = str(project.get("id") or "")
        if not pid:
            continue
        if not dir_exists(project.get("dir") or ""):
            # 打开项目库会 mkdir `.AiTester`：目录不可达时先跳过，避免把幽灵目录造回来。
            # 任务行与检查点原样保留，等目录恢复后的下一次启动再处理。
            logger.warning("启动恢复：项目 %s 的目录不可达，跳过", pid)
            continue
        try:
            tasks = checkpoints.tasks_for(pid)
            unfinished = tasks.unfinished(pid)
        except Exception:
            logger.warning("启动恢复：项目 %s 的任务表不可读，跳过", pid, exc_info=True)
            continue

        keep: set[str] = set()
        for task in unfinished:
            try:
                interrupted, waiting = checkpoints.pending_checkpoint(pid, task.task_id)
                if not interrupted:
                    tasks.abandon(task.task_id, "进程重启时不在可恢复的中断点")
                    checkpoints.saver_for(pid).delete_thread(task.task_id)
                    continue
                chat_service.rebuild_pending(task, waiting)
                entry = chat_service.pending.peek(task.task_id)
                tasks.mark_waiting(
                    task.task_id, prefix_text=task.prefix_text,
                    steps=task.steps,
                    queue=list(entry.queue) if entry is not None else waiting,
                )
                keep.add(task.task_id)
            except Exception:
                logger.warning("启动恢复：任务 %s 无法恢复，标为 abandoned",
                               task.task_id, exc_info=True)
                try:
                    tasks.abandon(task.task_id, "启动恢复失败")
                    checkpoints.saver_for(pid).delete_thread(task.task_id)
                except Exception:
                    logger.warning("启动恢复：任务 %s 清理失败", task.task_id,
                                   exc_info=True)

        try:
            removed = checkpoints.prune_orphan_threads(pid, keep)
            if removed:
                logger.info("启动清理：项目 %s 删除 %d 条孤儿检查点线程", pid, removed)
            tasks.prune_finished(pid)
        except Exception:
            logger.warning("启动清理：项目 %s 的检查点不可读，跳过", pid, exc_info=True)


def create_app(
    model_config_path: Path | None = None,
    capability_config_path: Path | None = None,
    projects_path: Path | None = None,
    devices_path: Path | None = None,
    deploy_dir: Path | None = None,
    test_projects_path: Path | None = None,
    test_runs_dir: Path | None = None,
    automation_root: Path | None = None,
    memory_config_path: Path | None = None,
    knowledge_config_path: Path | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    s = settings or get_settings()
    root = app_data_dir()      # 现取：测试改 config.APP_DATA_DIR 即可整体改道
    # 平台存储：一个 DSN 切换 JSON / SQLite / MariaDB / PostgreSQL，服务层只认端口、不认引擎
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
    model_config = ModelConfigService(storage.model_config, s)
    capability_config = CapabilityConfigService(
        storage.capability_config, model_config
    )
    project_config = ProjectService(storage.projects)
    # 设备台账：在线状态是读侧现探测，不落盘
    device_config = DeviceService(storage.devices)
    # 部署记录持久化走存储引擎；任务线程本身仍在内存
    deploy_service = DeployService(
        device_config,
        repo=storage.deploy_records,
        log_store=storage.deploy_logs,
    )
    test_projects = TestProjectService(storage.test_projects)
    automation_workspace = WorkspaceService(automation_root or root / "automation")
    test_runs = TestRunService(
        test_projects,
        device_config,
        workspace=automation_workspace,
        repo=storage.test_run_records,
        log_store=storage.test_run_logs,
    )
    # 记忆层配置走存储引擎；记忆库本身落 ~/.AiTester/mem
    memory_config = MemoryConfigService(storage.memory_config, model_config, s)
    memory_service = MemoryService(memory_config, s, model_config)
    # 知识库层配置：缺文件时以 .env 为种子且不落盘
    knowledge_config = KnowledgeConfigService(storage.knowledge_config, s)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # 记忆层：后台线程预热（构造即预热 writer/reader，不能阻塞启动）
        memory_service.warm()
        try:
            _recover_unfinished_runs(
                checkpoints, project_config, application.state.chat_service)
            yield
        finally:
            memory_service.shutdown()
            checkpoints.close_all()
            storage.close()

    application = FastAPI(title="AiTester backend", lifespan=lifespan)
    application.state.settings = s
    application.state.storage = storage
    application.state.model_config = model_config
    application.state.capability_config = capability_config
    application.state.project_config = project_config
    application.state.device_config = device_config
    application.state.device_probe = SshDeviceProbe(timeout=s.device_probe_timeout)
    application.state.deploy_service = deploy_service
    application.state.test_projects = test_projects
    application.state.test_runs = test_runs
    application.state.automation_workspace = automation_workspace
    application.state.memory_config = memory_config
    application.state.memory = memory_service
    application.state.file_observations = FileObservationStore()
    # 知识库层：所有 WeKnora REST 调用共用同一份可配置的服务地址
    application.state.knowledge_config = knowledge_config
    application.state.knowledge = WeKnoraClient(knowledge_config)
    application.state.agent_runtime = AgentRuntime(
        capability_config,
        model_config,
        application.state.file_observations,
        kb_client=application.state.knowledge,
    )
    sessions = SessionLocator(project_config)
    application.state.sessions = sessions
    # 检查点轴独立装配：CHECKPOINT_DSN 留空 = 每项目 store.db（现行为）
    checkpoints = ProjectCheckpoints(
        project_config, backend=build_checkpoint_backend(s.checkpoint_dsn)
    )
    application.state.checkpoints = checkpoints
    # 在途回合注册表：路由持它（stream_turn 只收 RunControl 形参，服务不认识 run_id）
    application.state.run_registry = RunRegistry()
    # 待批注册表：运行期内存态；启动时由任务表 + 检查点重建
    application.state.pending_registry = PendingRegistry()
    application.state.chat_service = ChatService(
        agent_runtime=application.state.agent_runtime,
        sessions=sessions,
        projects=project_config,
        pending=application.state.pending_registry,
        checkpoints=checkpoints,
        memory=memory_service,
    )
    application.include_router(router)
    application.include_router(pick_dir_router)
    application.include_router(memory_router)
    application.include_router(projects_router)
    application.include_router(devices_router)
    application.include_router(deploy_router)
    application.include_router(test_projects_router)
    application.include_router(test_runs_router)
    application.include_router(project_browse_router)
    application.include_router(sessions_router)
    application.include_router(knowledge_router)
    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    s = get_settings()
    uvicorn.run("aitester.main:app", host=s.host, port=s.port)