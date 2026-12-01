"""自动化测试项目接口：CRUD 四端点，台账落 ``~/.AiTester/test_projects.json``。

校验失败 400、未知 id 404，detail 中文且可照做；仓库只登记 SSH 链接，不在这里克隆。
"""

from fastapi import APIRouter, HTTPException, Request

from aitester.interaction.schemas import (
    TestProjectCreateRequest,
    TestProjectInfo,
    TestProjectsResponse,
    TestProjectUpdateRequest,
    TestWorkspaceInfo,
)
from aitester.services.autotest_project_config import (
    TestProjectConfigError,
    TestProjectService,
)
from aitester.services.autotest_workspace import WorkspaceService
from aitester.services.model_config import ConfigNotFoundError

router = APIRouter(prefix="/api/test-projects")


def _svc(request: Request) -> TestProjectService:
    return request.app.state.test_projects  # type: ignore[return-value]


def _workspace(request: Request) -> WorkspaceService:
    return request.app.state.automation_workspace  # type: ignore[return-value]


def _ensure_default_device(request: Request, device_id: str) -> None:
    """默认关联设备必须真实存在；形态校验在服务层，存在性再查一次设备台账。"""
    value = (device_id or "").strip()
    if not value:
        return
    try:
        request.app.state.device_config.get(value)  # type: ignore[union-attr]
    except ConfigNotFoundError as exc:
        raise HTTPException(
            status_code=400, detail="默认关联设备不存在，请重新选择"
        ) from exc


@router.get("", response_model=TestProjectsResponse)
def test_projects(request: Request) -> TestProjectsResponse:
    rows = _svc(request).list_projects()
    return TestProjectsResponse(projects=[TestProjectInfo(**row) for row in rows])


@router.post("", response_model=TestProjectInfo, status_code=201)
def test_projects_create(
    req: TestProjectCreateRequest, request: Request
) -> TestProjectInfo:
    _ensure_default_device(request, req.default_device_id)
    try:
        created = _svc(request).create(
            name=req.name,
            desc=req.desc,
            repo_ssh=req.repo_ssh,
            default_device_id=req.default_device_id,
            workdir=req.workdir,
            command=req.command,
            python_version=req.python_version,
            install_command=req.install_command,
            env_vars=req.env_vars,
            timeout=req.timeout,
            report_entry=req.report_entry,
            junit_path=req.junit_path,
            rerun_failed=req.rerun_failed,
        )
    except TestProjectConfigError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    return TestProjectInfo(**created)


@router.put("/{project_id}", response_model=TestProjectInfo)
def test_projects_update(
    project_id: str, req: TestProjectUpdateRequest, request: Request
) -> TestProjectInfo:
    _ensure_default_device(request, req.default_device_id)
    try:
        updated = _svc(request).update(
            project_id,
            name=req.name,
            desc=req.desc,
            repo_ssh=req.repo_ssh,
            default_device_id=req.default_device_id,
            workdir=req.workdir,
            command=req.command,
            python_version=req.python_version,
            install_command=req.install_command,
            env_vars=req.env_vars,
            timeout=req.timeout,
            report_entry=req.report_entry,
            junit_path=req.junit_path,
            rerun_failed=req.rerun_failed,
        )
    except ConfigNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.detail) from exc
    except TestProjectConfigError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    return TestProjectInfo(**updated)


@router.get("/{project_id}/workspace", response_model=TestWorkspaceInfo)
def test_project_workspace(
    project_id: str, request: Request
) -> TestWorkspaceInfo:
    try:
        project = _svc(request).get(project_id)
    except ConfigNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.detail) from exc
    return TestWorkspaceInfo(**_workspace(request).status(project))


@router.delete("/{project_id}", status_code=204)
def test_projects_delete(project_id: str, request: Request) -> None:
    try:
        _svc(request).delete(project_id)
    except ConfigNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.detail) from exc
