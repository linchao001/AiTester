"""会话管理三端点：只服务已落盘的 sess_* 会话。

临时键（kb-console 等）在此一律 404——它们的真相在项目 session_history（spec 兼容裁定）。
detail 中文且可照做；不泄露项目目录以外的任何绝对路径。
"""

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import ValidationError

from aitester.interaction.schemas import (
    ChatMessageInfo,
    JournalResponse,
    RunEventInfo,
    RunsResponse,
    RunInfo,
    SessionInfo,
    SessionMessagesResponse,
    SessionsResponse,
    StepInfo,
)
from aitester.services.journal_registry import ProjectJournals
from aitester.services.model_config import ConfigNotFoundError
from aitester.services.session_locator import SessionLocator
from aitester.services.session_store import (
    MISSING_SESSION_DETAIL,
    ChatMessage,
)
from aitester.storage.sqlite import StoreError


def _locator(request: Request) -> SessionLocator:
    return request.app.state.sessions  # type: ignore[return-value]


def _journals(request: Request) -> ProjectJournals:
    return request.app.state.journals  # type: ignore[return-value]


def _missing() -> HTTPException:
    return HTTPException(status_code=404, detail=MISSING_SESSION_DETAIL)


router = APIRouter(prefix="/api/chat/sessions")


@router.get("", response_model=SessionsResponse)
def sessions_list(
    request: Request,
    agent_id: str = Query(min_length=1),
    project_id: str = Query(min_length=1),
) -> SessionsResponse:
    # 未知或平台智能体 → 空列表 200：列表是「此处没有会话」，不是错误。
    # project_id 必填不砸 /kb：三端点按第 1 片口径只服务已落盘的 sess_* 会话，临时键一律 404/空表
    try:
        store = _locator(request).for_agent(project_id, agent_id)
    except ConfigNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.detail) from exc
    return SessionsResponse(
        sessions=[
            SessionInfo.model_validate(vars(s)) for s in store.list(agent_id, project_id)
        ]
    )


def _to_message(m: ChatMessage) -> ChatMessageInfo:
    # 只读路径容错（裁定 3）：手工编辑或旧格式的落盘行逐条丢弃畸形 steps，不整响应 500，
    # 其余合法消息照常返回；与 drafts 同款 model_validate 口径——非 dict 元素也归 ValidationError
    # StepInfo 无 result 字段：Pydantic 默认忽略多余键，磁盘全量 result 不会进 API
    steps: list[StepInfo] = []
    for s in m.steps or []:
        try:
            steps.append(StepInfo.model_validate(s))
        except ValidationError:
            continue
    return ChatMessageInfo(
        role=m.role, content=m.content, ts=m.ts, steps=steps or None,
        stopped=m.stopped,
    )


@router.get("/{session_id}/messages", response_model=SessionMessagesResponse)
def sessions_messages(
    request: Request,
    session_id: str,
    agent_id: str = Query(min_length=1),
    project_id: str = Query(min_length=1),
) -> SessionMessagesResponse:
    try:
        store = _locator(request).for_agent(project_id, agent_id)
    except ConfigNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.detail) from exc
    if store.get(session_id) is None:
        raise _missing()
    return SessionMessagesResponse(
        session_id=session_id,
        messages=[_to_message(m) for m in store.messages(session_id)],
    )


@router.delete("/{session_id}", status_code=204)
def sessions_delete(
    request: Request,
    session_id: str,
    agent_id: str = Query(min_length=1),
    project_id: str = Query(min_length=1),
) -> None:
    try:
        store = _locator(request).for_agent(project_id, agent_id)
    except ConfigNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.detail) from exc
    if not store.delete(session_id):
        raise _missing()
    # 级联（裁定 10 第三条）：会话没了，挂在它上面的待批与检查点线程一起收摊
    request.app.state.chat_service.drop_session(session_id)
    # 运行日志同属该会话的产物：留着就是谁也读不到、也删不掉的孤儿事件
    try:
        _journals(request).journal_for(project_id).delete_session(session_id)
    except Exception:
        # 日志清理失败不影响删除本身：会话已从索引消失，孤儿事件只占空间
        pass


@router.get("/{session_id}/runs", response_model=RunsResponse)
def sessions_runs(
    request: Request,
    session_id: str,
    agent_id: str = Query(min_length=1),
    project_id: str = Query(min_length=1),
) -> RunsResponse:
    """该会话的所有 run（新到旧）：前端据此列出「每一次回答」，点开回放其过程。"""
    try:
        journal = _journals(request).journal_for(project_id)
    except ConfigNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.detail) from exc
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"项目不存在：{project_id}") from exc
    return RunsResponse(runs=[RunInfo(**row) for row in journal.runs_for_session(session_id)])


# run 回放不属于 /chat/sessions 前缀：run_id 全局唯一，不需要再带会话与项目。
run_router = APIRouter(prefix="/api/chat/runs")


@run_router.get("/{run_id}/journal", response_model=JournalResponse)
def run_journal(request: Request, run_id: str) -> JournalResponse:
    """一次 run 的完整事件流（按 seq）：实时 SSE 与它吃同一套六词事件，前端只写一个 reducer。

    run 在任何项目里都找不到时回 404 且 detail 含 run_id——「查不到」和「日志坏了」
    是两种不同的用户处置（换一条看 vs 报障），不能都回一个泛化文案。
    """
    journals = _journals(request)
    for project in request.app.state.project_config.list_projects():
        pid = str(project.get("id") or "")
        try:
            journal = journals.journal_for(pid)
            row = journal.get_run(run_id)
        except Exception:
            continue
        if row is None:
            continue
        events = journal.events(run_id)
        return JournalResponse(
            run_id=run_id,
            events=[RunEventInfo(seq=e["seq"], stage=e["stage"], type=e["type"],
                                 payload=e["payload"]) for e in events],
        )
    raise HTTPException(status_code=404, detail=f"运行记录不存在：{run_id}")
