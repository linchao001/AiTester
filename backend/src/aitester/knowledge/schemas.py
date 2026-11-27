from pydantic import BaseModel, Field


class EmbedConfigResponse(BaseModel):
    """前端渲染知识库嵌入页所需的公开配置，不含发布密钥。"""

    baseUrl: str
    channelId: str


class EmbedTokenResponse(BaseModel):
    token: str
    expiresIn: int = Field(gt=0)


class KnowledgeConfigResponse(BaseModel):
    """设置页视图：发布密钥与 API Key 只回掩码。"""

    base_url: str
    channel_id: str
    host_origin: str
    has_token: bool
    token_masked: str
    has_api_key: bool
    api_key_masked: str
    default_kb_ids: list[str]


class KnowledgeConfigUpdate(BaseModel):
    """缺省字段 = 不改；publish_token / api_key 传空串同样表示保留旧密钥。"""

    base_url: str | None = None
    channel_id: str | None = None
    host_origin: str | None = None
    publish_token: str | None = None
    api_key: str | None = None
    default_kb_ids: list[str] | None = None
