"""知识库层对外接口：嵌入配置与短效令牌，密钥始终留在服务端。"""

import logging

from fastapi import APIRouter, HTTPException, Request, Response

from aitester.knowledge.client import (
    KnowledgeNotConfigured,
    KnowledgeRateLimited,
    KnowledgeRejected,
    KnowledgeTimeout,
    KnowledgeUnavailable,
    WeKnoraClient,
)
from aitester.knowledge.config import KnowledgeConfigError, KnowledgeConfigService
from aitester.knowledge.schemas import (
    EmbedConfigResponse,
    EmbedTokenResponse,
    KnowledgeConfigResponse,
    KnowledgeConfigUpdate,
)

router = APIRouter(prefix="/api/kb")
logger = logging.getLogger(__name__)

_NO_STORE = {"Cache-Control": "no-store"}


def _error(status_code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=detail, headers=_NO_STORE)


def _client(request: Request) -> WeKnoraClient:
    return request.app.state.knowledge


def _config(request: Request) -> KnowledgeConfigService:
    return request.app.state.knowledge_config


def _config_view(request: Request) -> KnowledgeConfigResponse:
    return KnowledgeConfigResponse(**_config(request).get_view())


@router.get("/config", response_model=KnowledgeConfigResponse)
def get_config(request: Request, response: Response) -> KnowledgeConfigResponse:
    response.headers["Cache-Control"] = "no-store"
    return _config_view(request)


@router.put("/config", response_model=KnowledgeConfigResponse)
def put_config(
    req: KnowledgeConfigUpdate, request: Request, response: Response
) -> KnowledgeConfigResponse:
    """保存即生效：client 每次调用现读配置，无需重启后端。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        _config(request).update(
            base_url=req.base_url,
            channel_id=req.channel_id,
            host_origin=req.host_origin,
            publish_token=req.publish_token,
            api_key=req.api_key,
            default_kb_ids=req.default_kb_ids,
        )
    except KnowledgeConfigError as exc:
        raise _error(400, exc.detail) from exc
    return _config_view(request)


@router.get("/embed-config", response_model=EmbedConfigResponse)
def embed_config(request: Request, response: Response) -> EmbedConfigResponse:
    response.headers["Cache-Control"] = "no-store"
    client = _client(request)
    if not client.has_embed_config:
        raise _error(503, "知识库尚未配置")
    base_url, channel_id = client.embed_config()
    return EmbedConfigResponse(baseUrl=base_url, channelId=channel_id)


@router.get("/embed-token", response_model=EmbedTokenResponse)
async def embed_token(request: Request, response: Response) -> EmbedTokenResponse:
    response.headers["Cache-Control"] = "no-store"
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        raise _error(403, "拒绝跨站请求")

    try:
        token, expires_in = await _client(request).exchange_embed_token()
    except KnowledgeNotConfigured:
        raise _error(503, "知识库尚未配置") from None
    except KnowledgeTimeout:
        logger.warning("知识库令牌交换超时")
        raise _error(504, "知识库服务响应超时") from None
    except KnowledgeUnavailable:
        logger.warning("知识库服务连接失败")
        raise _error(502, "知识库服务未启动或无法连接") from None
    except KnowledgeRateLimited:
        raise _error(429, "知识库请求过于频繁") from None
    except KnowledgeRejected:
        logger.warning("知识库拒绝令牌交换或返回了非法响应")
        raise _error(502, "知识库令牌交换失败") from None

    return EmbedTokenResponse(token=token, expiresIn=expires_in)
