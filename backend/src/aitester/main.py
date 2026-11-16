from contextlib import asynccontextmanager
import logging
from pathlib import Path
import time

from fastapi import FastAPI

from aitester.adapters.tools import FileObservationStore
from aitester.config import Settings, get_settings
from aitester.interaction.kb_browse import router as kb_browse_router
from aitester.interaction.pick_dir import router as pick_dir_router
from aitester.interaction.project_browse import router as project_browse_router
from aitester.interaction.projects import router as projects_router
from aitester.interaction.router import router
from aitester.interaction.sessions import router as sessions_router
from aitester.interaction.sessions import run_router
from aitester.services import CapabilityConfigService, ChatService
from aitester.services.agent_runtime import AgentRuntime
from aitester.memory.reme import PersonalMemory, RemeMemoryManager
from aitester.services.journal_registry import ProjectJournals
from aitester.services.model_config import ModelConfigService
from aitester.services.pending import PendingRegistry
from aitester.services.project_config import ProjectService
from aitester.services.run_registry import RunRegistry
from aitester.services.session_locator import SessionLocator
from aitester.storage import FileJsonConfigRepository

DATA_DIR = Path(__file__).resolve().parents[2] / "data"

logger = logging.getLogger(__name__)


def _recover_unfinished_runs(
    journals: ProjectJournals,
    projects: ProjectService,
    chat_service: ChatService,
) -> None:
    """启动重建：把上次进程留下的 run 收个尾，让重启后仍能续上等人批的那张卡。

    两种 unfinished 分开处理：
    - **检查点里有中断载荷** → 真的挂在等人批。重新 prepare 出 `PreparedRun`，
      以原地条目补进待批表；用户刷新页面就能看到那张卡并作答。
    - **没有中断载荷** → 跑到一半进程被杀。图状态已不完整，续不了，标 `abandoned`，
      免得每轮启动都白试一次。

    任何一个项目/run 出错都只留日志：启动阶段不能让一条坏记录把整个服务拦下。
    """
    for project in projects.list_projects():
        pid = str(project.get("id") or "")
        if not pid:
            continue
        try:
            journal = journals.journal_for(pid)
            unfinished = journal.unfinished_runs()
        except Exception:
            logger.warning("启动重建：项目 %s 的日志不可读，跳过", pid, exc_info=True)
            continue
        for row in unfinished:
            run_id = str(row.get("run_id") or "")
            try:
                interrupted, waiting = journals.pending_checkpoint(pid, run_id)
                if not interrupted:
                    journal.close_run(run_id, "abandoned", int(time.time() * 1000))
                    continue
                prepared = chat_service.prepare(
                    str(row.get("session_id") or ""),
                    str(row.get("request") or ""),
                    str(row.get("agent_id") or ""),
                    pid,
                )
                chat_service.rebuild_pending(
                    run_id=run_id, prepared=prepared,
                    prefix=str(row.get("request") or ""),
                    waiting=waiting,
                )
            except Exception:
                logger.warning("启动重建：run %s 无法恢复，标为 abandoned", run_id, exc_info=True)
                try:
                    journal.close_run(run_id, "abandoned", int(time.time() * 1000))
                except Exception:
                    pass


def create_app(
    model_config_path: Path | None = None,
    capability_config_path: Path | None = None,
    projects_path: Path | None = None,
    settings: Settings | None = None,
    memory_manager=None,
) -> FastAPI:
    s = settings or get_settings()
    model_config = ModelConfigService(
        FileJsonConfigRepository(model_config_path or DATA_DIR / "model_config.json"), s
    )
    capability_config = CapabilityConfigService(
        FileJsonConfigRepository(
            capability_config_path or DATA_DIR / "capability_config.json"
        ),
        model_config,
    )
    project_config = ProjectService(
        FileJsonConfigRepository(projects_path or DATA_DIR / "projects.json")
    )

    def _project_dir(pid: str) -> str:
        return project_config.get(pid)["dir"]

    memory = (
        memory_manager
        if memory_manager is not None
        else RemeMemoryManager(
            settings=s,
            project_dir_resolver=_project_dir,
        )
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        memory.start()
        try:
            _recover_unfinished_runs(
                journals, project_config, application.state.chat_service)
            yield
        finally:
            memory.close_all()

    application = FastAPI(title="AiTester backend", lifespan=lifespan)
    application.state.memory_manager = memory
    application.state.settings = s
    application.state.model_config = model_config
    application.state.capability_config = capability_config
    application.state.project_config = project_config
    application.state.file_observations = FileObservationStore()
    application.state.agent_runtime = AgentRuntime(
        capability_config, model_config, application.state.file_observations, kb=memory
    )
    sessions = SessionLocator(project_config)
    application.state.sessions = sessions
    # 运行日志：每项目一个 store.db，跟着项目目录走（项目自包含）
    journals = ProjectJournals(project_config)
    application.state.journals = journals
    # 在途回合注册表：路由持它（stream_turn 只收 RunControl 形参，服务不认识 run_id）
    application.state.run_registry = RunRegistry()
    # 待批注册表：与 run_registry 同层同风格，只挂 app.state（裁定 2：内存挂起，重启即丢）
    application.state.pending_registry = PendingRegistry()
    personal = PersonalMemory(
        memory, s, model_config, capability=capability_config,
    )
    application.state.personal_memory = personal
    application.state.chat_service = ChatService(
        agent_runtime=application.state.agent_runtime,
        sessions=sessions,
        projects=project_config,
        pending=application.state.pending_registry,
        personal=personal,
        journals=journals,
    )
    application.include_router(router)
    application.include_router(pick_dir_router)
    application.include_router(kb_browse_router)
    application.include_router(projects_router)
    application.include_router(project_browse_router)
    application.include_router(sessions_router)
    application.include_router(run_router)
    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    s = get_settings()
    uvicorn.run("aitester.main:app", host=s.host, port=s.port)
