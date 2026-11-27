"""WeKnora 知识库服务客户端：统一承载知识库 REST 调用与安全嵌入令牌交换。

配置不从 Settings 静态快照，而是每次调用现读 ``KnowledgeConfigService``：
设置页改完地址/渠道/密钥后无需重启，下一次请求就用新值。

鉴权分两套：
- 嵌入端（embed_config / exchange_embed_token）：用发布密钥换 ems_ 短效令牌；
- 机器身份（search / list_kbs / list_documents / download_file）：用空间级 scoped
  API Key（``X-API-Key``），仅持有 ``retrieve`` 等最小 capability。
"""

import httpx

from aitester.knowledge.config import KnowledgeConfigService

_EXCHANGE_TIMEOUT_SECONDS = 5.0
_SEARCH_TIMEOUT_SECONDS = 30.0
_LIST_TIMEOUT_SECONDS = 10.0
_DOWNLOAD_TIMEOUT_SECONDS = 60.0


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
    def default_kb_ids(self) -> list[str]:
        return self._config.default_kb_ids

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

    # ── 机器身份（API Key）：检索 / KB / 文档 / 下载 ──────────────────

    @property
    def has_api_key(self) -> bool:
        return bool(self.base_url and self._config.api_key)

    def _api_headers(self) -> dict[str, str]:
        if not self.has_api_key:
            raise KnowledgeNotConfigured()
        return {
            "X-API-Key": self._config.api_key,
            "Accept": "application/json",
        }

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        timeout: float,
        params: dict | None = None,
        json_body: dict | None = None,
    ) -> dict:
        """API Key 鉴权的 JSON 请求/响应。错误一律映射到 KnowledgeError 家族。"""
        try:
            async with httpx.AsyncClient(
                timeout=timeout, follow_redirects=False
            ) as client:
                resp = await client.request(
                    method,
                    f"{self.base_url}{path}",
                    headers=self._api_headers(),
                    params=params,
                    json=json_body,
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
            raise KnowledgeRejected() from None
        if not isinstance(body, dict):
            raise KnowledgeRejected()
        return body

    async def search(
        self,
        query: str,
        knowledge_base_ids: list[str] | None = None,
        *,
        match_count: int = 10,
        knowledge_ids: list[str] | None = None,
        tag_ids: list[str] | None = None,
    ) -> dict:
        """``POST /knowledge-search``：与产品问答同一条召回+rerank 流程。

        不传 knowledge_base_ids 时回落到 ``KnowledgeConfigService.default_kb_ids``；
        两者都为空表示「不限定 KB」（由 WeKnora 服务端按权限兜底）。
        """
        text = (query or "").strip()
        if not text:
            raise KnowledgeRejected()
        kb_ids = (
            [k for k in (knowledge_base_ids or []) if k]
            or self._config.default_kb_ids
        )
        payload: dict = {"query": text, "match_count": max(1, int(match_count))}
        if kb_ids:
            payload["knowledge_base_ids"] = kb_ids
        if knowledge_ids:
            payload["knowledge_ids"] = [k for k in knowledge_ids if k]
        if tag_ids:
            payload["tag_ids"] = [t for t in tag_ids if t]
        return await self._request_json(
            "POST", "/api/v1/knowledge-search",
            timeout=_SEARCH_TIMEOUT_SECONDS, json_body=payload,
        )

    async def list_kbs(self, *, page: int = 1, page_size: int = 50) -> dict:
        """``GET /knowledge-bases``：分页列出本空间可见的知识库。"""
        return await self._request_json(
            "GET", "/api/v1/knowledge-bases",
            timeout=_LIST_TIMEOUT_SECONDS,
            params={"page": page, "page_size": page_size},
        )

    async def list_documents(
        self, kb_id: str, *, page: int = 1, page_size: int = 50
    ) -> dict:
        """``GET /knowledge-bases/{id}/knowledges``：列出指定 KB 下的文档。"""
        kb = (kb_id or "").strip()
        if not kb:
            raise KnowledgeRejected()
        return await self._request_json(
            "GET", f"/api/v1/knowledge-bases/{kb}/knowledges",
            timeout=_LIST_TIMEOUT_SECONDS,
            params={"page": page, "page_size": page_size},
        )

    async def download_file(self, file_id: str) -> tuple[bytes, str]:
        """``GET /files?file_id=…``：拿原始文件字节与 content-type。

        由调用方决定落盘位置；本方法只负责鉴权与取流。
        """
        fid = (file_id or "").strip()
        if not fid:
            raise KnowledgeRejected()
        try:
            async with httpx.AsyncClient(
                timeout=_DOWNLOAD_TIMEOUT_SECONDS, follow_redirects=False
            ) as client:
                resp = await client.get(
                    f"{self.base_url}/api/v1/files",
                    headers=self._api_headers(),
                    params={"file_id": fid},
                )
        except httpx.TimeoutException:
            raise KnowledgeTimeout() from None
        except httpx.RequestError:
            raise KnowledgeUnavailable() from None
        if resp.status_code == 429:
            raise KnowledgeRateLimited()
        if not 200 <= resp.status_code < 300:
            raise KnowledgeRejected()
        return resp.content, resp.headers.get("content-type", "")
