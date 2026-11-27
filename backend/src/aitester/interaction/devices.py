"""设备接口：CRUD 四端点 + 读侧实时 SSH 连接探测。

连接状态不进配置：GET 时用每台设备登记的 SSH 账号并发登录一次，认证成功才算已连接，
失败时回 probe_reason（认证失败/超时/未配置账号/网络不可达）供前端提示。校验失败 400、
未知 id 404，detail 中文且可照做。
"""

import asyncio

from fastapi import APIRouter, HTTPException, Request

from aitester.interaction.schemas import (
    DeviceCreateRequest,
    DeviceInfo,
    DevicesResponse,
    DeviceUpdateRequest,
)
from aitester.services.device_config import (
    DEVICE_SSH_DEFAULTS,
    SSH_PORT,
    DeviceConfigError,
    DeviceService,
)
from aitester.services.device_probe import DeviceProbe, ProbeResult, host_of
from aitester.services.model_config import ConfigNotFoundError

router = APIRouter(prefix="/api/devices")


def _svc(request: Request) -> DeviceService:
    return request.app.state.device_config  # type: ignore[return-value]


def _probe(request: Request) -> DeviceProbe:
    return request.app.state.device_probe  # type: ignore[return-value]


def _info(row: dict, result: ProbeResult) -> DeviceInfo:
    """设备真相 + 探测结果；SSH 账号按类型取默认值，不对外暴露。"""
    return DeviceInfo(
        id=row["id"],
        name=row["name"],
        kind=row["kind"],
        addr=row["addr"],
        connected=result.connected,
        latency_ms=result.latency_ms,
        probe_reason=result.reason,
        updated=row["updated"],
    )


async def _probe_row(probe: DeviceProbe, row: dict) -> ProbeResult:
    user, password = DEVICE_SSH_DEFAULTS.get(row["kind"], ("", ""))
    return await probe.probe(
        host_of(row["addr"]), SSH_PORT, user, password
    )


@router.get("", response_model=DevicesResponse)
async def devices(request: Request) -> DevicesResponse:
    rows = _svc(request).list_devices()
    probe = _probe(request)
    # 单台探测异常只折成「未连接」，不能把整张设备列表打成 500
    results = await asyncio.gather(
        *(_probe_row(probe, row) for row in rows), return_exceptions=True
    )
    return DevicesResponse(devices=[
        _info(row, result if isinstance(result, ProbeResult) else ProbeResult(
            connected=False, reason="探测异常，请稍后重试"))
        for row, result in zip(rows, results)
    ])


@router.post("", response_model=DeviceInfo, status_code=201)
async def devices_create(req: DeviceCreateRequest, request: Request) -> DeviceInfo:
    try:
        created = _svc(request).create(
            name=req.name,
            kind=req.kind,
            addr=req.addr,
        )
    except DeviceConfigError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    # 新建即探一次：前端保存后直接拿到真实连接状态，不用再点刷新
    return _info(created, await _probe_row(_probe(request), created))


@router.put("/{device_id}", response_model=DeviceInfo)
async def devices_update(
    device_id: str, req: DeviceUpdateRequest, request: Request
) -> DeviceInfo:
    try:
        updated = _svc(request).update(
            device_id,
            name=req.name,
            kind=req.kind,
            addr=req.addr,
        )
    except ConfigNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.detail) from exc
    except DeviceConfigError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    return _info(updated, await _probe_row(_probe(request), updated))


@router.delete("/{device_id}", status_code=204)
def devices_delete(device_id: str, request: Request) -> None:
    try:
        _svc(request).delete(device_id)
    except ConfigNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.detail) from exc
