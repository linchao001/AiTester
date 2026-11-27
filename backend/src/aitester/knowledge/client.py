"""WeKnora 知识库服务客户端：统一承载知识库 REST 调用与安全嵌入令牌交换。

配置不从 Settings 静态快照，而是每次调用现读 ``KnowledgeConfigService``：
设置页改完地址/渠道/密钥后无需重启，下一次请求就用新值。
"""

import httpx

from aitester.knowledge.config import KnowledgeConfigService

_EXCHANGE_TIMEOUT_SECONDS = 5.0


class KnowledgeError(Exception):
    """知识库调用失败的基类；路由层据此映射 HTTP 状态码。"""


class KnowledgeNotConfigured(KnowledgeError):
    """服务地址、渠道或发布密钥缺失。"""


class KnowledgeTimeout(KnowledgeError):
    """调用知识库超时。"""


class KnowledgeUnavailable(KnowledgeError):
    """无法连接知识库服务。"""


class KnowledgeRateLimited(KnowledgeError):
    """知识库限流。"""


class KnowledgeRejected(KnowledgeError):
    """知识库拒绝请求或返回了非法响应。"""


class WeKnoraClient:
    """知识库服务入口：所有 REST 调用都经这里复用同一份可配置的 base URL。"""

    def __init__(self, config: KnowledgeConfigService) -> None:
        self._config = config

    @property
    def base_url(self) -> str:
        return self._config.base_url

    @property
    def channel_id(self) -> str:
        return self._config.channel_id

    @property
    def host_origin(self) -> str:
        return self._config.host_origin

    @property
    def has_embed_config(self) -> bool:
        """嵌入页只需服务地址与渠道即可定位。"""
        return bool(self.base_url and self.channel_id)

    @property
    def configured(self) -> bool:
        return self.has_embed_config and bool(self.host_origin and self._config.publish_token)

    def embed_config(self) -> tuple[str, str]:
        return self.base_url, self.channel_id

    async def exchange_embed_token(self) -> tuple[str, int]:
        """用服务端发布密钥交换短效会话令牌，返回 (token, expires_in)。"""
        if not self.configured:
            raise KnowledgeNotConfigured()
        base_url = self.base_url
        channel_id = self.channel_id
        host_origin = self.host_origin
        publish_token = self._config.publish_token
        try:
            async with httpx.AsyncClient(
                timeout=_EXCHANGE_TIMEOUT_SECONDS,
                follow_redirects=False,
            ) as client:
                resp = await client.post(
                    f"{base_url}/api/v1/embed/{channel_id}/exchange",
                    headers={
                        "Authorization": f"Embed {publish_token}",
                        "Origin": host_origin,
                        "Accept": "application/json",
                    },
                )
        except httpx.TimeoutException:
            raise KnowledgeTimeout() from None
        except httpx.RequestError:
            raise KnowledgeUnavailable() from None

        if resp.status_code == 429:
            raise KnowledgeRateLimited()
        if not 200 <= resp.status_code < 300:
            raise KnowledgeRejected()

        try:
            body = resp.json()
        except ValueError:
            body = None
        data = body.get("data") if isinstance(body, dict) else None
        token = data.get("session_token") if isinstance(data, dict) else None
        expires_in = data.get("expires_in") if isinstance(data, dict) else None
        if (
            not isinstance(token, str)
            or not token.startswith("ems_")
            or isinstance(expires_in, bool)
            or not isinstance(expires_in, int)
            or expires_in <= 0
        ):
            raise KnowledgeRejected()
        return token, expires_in
