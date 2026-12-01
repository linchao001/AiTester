"""自动化测试执行接口：按「项目 × 设备」启动一次执行，轮询日志端点拿实时输出。

POST /api/test-runs            启动一次执行，返回 run_id 与起始日志；
GET  /api/test-runs            执行记录列表（可按 project_id 过滤）；
GET  /api/test-runs/{id}/log?offset=N  返回偏移后的日志增量与执行状态。
请求校验失败 400、未知记录 404，detail 中文且可照做。
"""

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse

from aitester.interaction.schemas import (
    TestRunDeleteRequest,
    TestRunDeleteResponse,
    TestRunInfo,
    TestRunLogResponse,
    TestRunsResponse,
    TestRunStartRequest,
    TestRunStopResponse,
)
from aitester.services.autotest_run import (
    TestRun,
    TestRunError,
    TestRunNotRunningError,
    TestRunRunningError,
    TestRunService,
)

router = APIRouter(prefix="/api/test-runs")


def _svc(request: Request) -> TestRunService:
    return request.app.state.test_runs  # type: ignore[return-value]


def _info(run: TestRun, chunk: str, offset: int) -> TestRunInfo:
    return TestRunInfo(
        run_id=run.run_id,
        project_id=run.project_id,
        project_name=run.project_name,
        device_id=run.device_id,
        device_name=run.device_name,
        host=run.host,
        repo_ssh=run.repo_ssh,
        command=run.command,
        mode=run.mode,
        status=run.status,
        log=chunk,
        next_offset=offset + len(chunk),
        error=run.error,
        exit_code=run.exit_code,
        git_commit=run.git_commit,
        report_path=run.report_path,
        total_cases=run.total_cases,
        passed_cases=run.passed_cases,
        failed_cases=run.failed_cases,
        skipped_cases=run.skipped_cases,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


@router.post("", response_model=TestRunInfo, status_code=202)
def test_runs_start(req: TestRunStartRequest, request: Request) -> TestRunInfo:
    service = _svc(request)
    try:
        created = service.start(
            req.project_id, req.device_id, req.command, req.mode
        )
    except TestRunError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    run, chunk = service.snapshot(created.run_id, 0)
    return _info(run, chunk, 0)


@router.get("", response_model=TestRunsResponse)
def test_runs(
    request: Request,
    project_id: str = Query(default=""),
) -> TestRunsResponse:
    rows = _svc(request).list_records(project_id or None)
    return TestRunsResponse(runs=[TestRunInfo(**row) for row in rows])


@router.get("/{run_id}/log", response_model=TestRunLogResponse)
def test_run_log(
    run_id: str,
    request: Request,
    offset: int = Query(default=0, ge=0),
) -> TestRunLogResponse:
    try:
        record, chunk, next_offset = _svc(request).read_log(run_id, offset)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未知执行记录") from exc
    return TestRunLogResponse(
        run_id=run_id,
        status=record["status"],
        log=chunk,
        next_offset=next_offset,
        error=record["error"],
        exit_code=record["exit_code"],
        report_path=record["report_path"],
    )


@router.post("/batch-delete", response_model=TestRunDeleteResponse)
def test_runs_batch_delete(
    req: TestRunDeleteRequest, request: Request
) -> TestRunDeleteResponse:
    try:
        deleted, skipped = _svc(request).delete_many(req.run_ids)
    except TestRunError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    return TestRunDeleteResponse(deleted=deleted, skipped_unsettled=skipped)


@router.delete("/{run_id}", status_code=204)
def test_run_delete(run_id: str, request: Request) -> None:
    try:
        _svc(request).delete(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未知执行记录") from exc
    except TestRunRunningError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc


@router.post("/{run_id}/stop", response_model=TestRunStopResponse)
def test_run_stop(run_id: str, request: Request) -> TestRunStopResponse:
    try:
        _svc(request).stop(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未知执行记录") from exc
    except TestRunNotRunningError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    return TestRunStopResponse(ok=True)


@router.post("/{run_id}/rerun-failed", response_model=TestRunInfo, status_code=202)
def test_run_rerun_failed(run_id: str, request: Request) -> TestRunInfo:
    """按该次执行的报告新增一条记录，只跑报告里的失败用例。"""
    service = _svc(request)
    try:
        created = service.rerun_failed(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未知执行记录") from exc
    except TestRunError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    run, chunk = service.snapshot(created.run_id, 0)
    return _info(run, chunk, 0)


def _serve_report(run_id: str, asset_path: str, request: Request) -> FileResponse:
    try:
        record = _svc(request).get_record(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未知执行记录") from exc
    report = str(record.get("report_path") or "")
    if not report:
        raise HTTPException(status_code=404, detail="该执行还没有生成报告")
    report_path = Path(report)
    root = report_path if report_path.is_dir() else report_path.parent
    target = (root / asset_path).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        raise HTTPException(status_code=404, detail="报告文件不存在")
    return FileResponse(target)


@router.get("/{run_id}/report")
def test_run_report_index(run_id: str, request: Request) -> RedirectResponse:
    """报告入口按实际生成的文件名跳转，不再假定叫 report.html。"""
    try:
        record = _svc(request).get_record(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未知执行记录") from exc
    report = str(record.get("report_path") or "")
    if not report:
        raise HTTPException(status_code=404, detail="该执行还没有生成报告")
    report_path = Path(report)
    entry = report_path.name if report_path.is_file() else "report.html"
    _serve_report(run_id, entry, request)
    return RedirectResponse(
        url=f"/api/test-runs/{run_id}/report/{quote(entry)}", status_code=307
    )


@router.get("/{run_id}/report/{asset_path:path}")
def test_run_report_asset(
    run_id: str, asset_path: str, request: Request
) -> FileResponse:
    return _serve_report(run_id, asset_path, request)
