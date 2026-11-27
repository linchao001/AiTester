"""记忆层配置与运行态：``/api/memory``。

约定与 ``/api/capabilities`` 完全一致：GET 与每个 PUT 都返回**整份**视图，前端直接
替换 state 即可；错误经 ``MemoryConfigError`` / ``ConfigNotFoundError`` 映射成
400 / 404，``detail`` 是可直接照做的中文。
"""

from fastapi import APIRouter, HTTPException, Request

from aitester.interaction.schemas import (
    MemoryConfigResponse,
    MemoryEmbeddingUpdate,
    MemoryEnabledUpdate,
    MemoryLlmUpdate,
    MemoryModeUpdate,
    MemoryRecallUpdate,
    MemoryRuntimeInfo,
    MemoryWriteUpdate,
)
from aitester.services.memory_config import MemoryConfigError, MemoryConfigService
from aitester.services.model_config import ConfigNotFoundError

router = APIRouter(prefix="/api/memory")


def _services(request: Request) -> tuple[MemoryConfigService, object]:
    return request.app.state.memory_config, request.app.state.memory


def _view(request: Request) -> MemoryConfigResponse:
    config, memory = _services(request)
    return MemoryConfigResponse(
        **config.get_view(),
        runtime=MemoryRuntimeInfo(**memory.status()),
    )


@router.get("", response_model=MemoryConfigResponse)
def memory_config(request: Request) -> MemoryConfigResponse:
    return _view(request)


@router.put("/enabled", response_model=MemoryConfigResponse)
def memory_enabled(req: MemoryEnabledUpdate, request: Request) -> MemoryConfigResponse:
    config, memory = _services(request)
    try:
        config.set_enabled(req.enabled)
    except MemoryConfigError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    # 关闭立即释放：client 自持两个事件循环线程与若干 DB 句柄
    if not req.enabled:
        memory.close()
    return _view(request)


@router.put("/mode", response_model=MemoryConfigResponse)
def memory_mode(req: MemoryModeUpdate, request: Request) -> MemoryConfigResponse:
    """换模式要重建 client：lite/pro/ultra 决定了整条 pipeline 的形状。"""
    config, memory = _services(request)
    try:
        config.set_mode(req.mode)
    except MemoryConfigError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    memory.reload()
    return _view(request)


@router.put("/llm", response_model=MemoryConfigResponse)
def memory_llm(req: MemoryLlmUpdate, request: Request) -> MemoryConfigResponse:
    config, memory = _services(request)
    try:
        config.set_llm(
            uid=req.uid,
            base_url=req.base_url,
            api_key=req.api_key,
            model=req.model,
            max_tokens=req.max_tokens,
        )
    except (MemoryConfigError, ConfigNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    memory.reload()
    return _view(request)


@router.put("/embedding", response_model=MemoryConfigResponse)
def memory_embedding(
    req: MemoryEmbeddingUpdate, request: Request
) -> MemoryConfigResponse:
    config, memory = _services(request)
    try:
        config.set_embedding(
            base_url=req.base_url,
            api_key=req.api_key,
            model=req.model,
            dimensions=req.dimensions,
        )
    except MemoryConfigError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    memory.reload()
    return _view(request)


@router.put("/recall", response_model=MemoryConfigResponse)
def memory_recall(req: MemoryRecallUpdate, request: Request) -> MemoryConfigResponse:
    """召回条数与阈值每轮现读，改完不需要重建 client。"""
    config, _ = _services(request)
    config.set_recall(limit=req.limit, min_score=req.min_score)
    return _view(request)


@router.put("/write", response_model=MemoryConfigResponse)
def memory_write(req: MemoryWriteUpdate, request: Request) -> MemoryConfigResponse:
    config, _ = _services(request)
    config.set_write_enabled(req.enabled)
    return _view(request)


@router.post("/reload", response_model=MemoryConfigResponse)
def memory_reload(request: Request) -> MemoryConfigResponse:
    """显式重建：换过 Embedding 维度/模型后必须重来一次（旧向量已失效）。"""
    config, memory = _services(request)
    memory.reload()
    return _view(request)
