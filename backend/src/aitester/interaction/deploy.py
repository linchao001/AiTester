"""环境部署接口：按设备启动部署任务，轮询任务快照拿实时日志。

POST /api/deploy/tasks  一次可为多台设备建任务（批量部署），返回每台的任务 id；
GET  /api/deploy/tasks/{id}?offset=N  返回偏移后的日志增量与任务状态。
请求校验失败 400、未知任务 404，detail 中文且可照做。
"""

from fastapi import APIRouter, HTTPException, Query, Request

from aitester.interaction.schemas import (
    DeployRecordInfo,
    DeployRecordLogResponse,
    DeployRecordsResponse,
    DeployStartRequest,
    DeployTaskInfo,
    DeployTasksResponse,
)
from aitester.services.deploy import DeployError, DeployService, DeployTask

router = APIRouter(prefix="/api/deploy")


def _svc(request: Request) -> DeployService:
    return request.app.state.deploy_service  # type: ignore[return-value]


def _info(task: DeployTask, chunk: str, offset: int) -> DeployTaskInfo:
    return DeployTaskInfo(
        task_id=task.task_id,
        device_id=task.device_id,
        device_name=task.device_name,
        host=task.host,
        status=task.status,
        log=chunk,
        next_offset=offset + len(chunk),
        error=task.error,
        started_at=task.started_at,
        finished_at=task.finished_at,
    )


@router.post("/tasks", response_model=DeployTasksResponse, status_code=202)
def start(req: DeployStartRequest, request: Request) -> DeployTasksResponse:
    service = _svc(request)
    try:
        tasks = service.start(req.device_ids, req.package_url)
    except DeployError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    infos: list[DeployTaskInfo] = []
    for created in tasks:
        task, chunk = service.snapshot(created.task_id, 0)
        infos.append(_info(task, chunk, 0))
    return DeployTasksResponse(tasks=infos)


@router.get("/tasks/{task_id}", response_model=DeployTaskInfo)
def task_status(
    task_id: str,
    request: Request,
    offset: int = Query(default=0, ge=0),
) -> DeployTaskInfo:
    try:
        task, chunk = _svc(request).snapshot(task_id, offset)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未知部署任务") from exc
    return _info(task, chunk, offset)


@router.get("/records", response_model=DeployRecordsResponse)
def records(
    request: Request,
    device_id: str = Query(default=""),
) -> DeployRecordsResponse:
    rows = _svc(request).list_records(device_id or None)
    return DeployRecordsResponse(records=[DeployRecordInfo(**row) for row in rows])


@router.get("/records/{task_id}/log", response_model=DeployRecordLogResponse)
def record_log(
    task_id: str,
    request: Request,
    offset: int = Query(default=0, ge=0),
) -> DeployRecordLogResponse:
    try:
        record, chunk, next_offset = _svc(request).read_log(task_id, offset)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未知部署记录") from exc
    return DeployRecordLogResponse(
        task_id=task_id,
        status=record["status"],
        log=chunk,
        next_offset=next_offset,
        error=record["error"],
    )
