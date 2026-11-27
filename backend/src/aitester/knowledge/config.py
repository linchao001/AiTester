"""知识库层运行期配置：``~/.AiTester/knowledge_config.json`` 是唯一真相。

形态与 ``services/memory_config.py`` 一致（种子 + 自愈归一 + 视图 + 变更即存），
但刻意**不在文件缺失时落盘**：默认值本身就是 ``.env`` 里的种子，构造期写盘会让
测试进程在真实 ``~/.AiTester`` 里留下空密钥配置，反而盖掉用户的本地配置。

发布密钥只在这里保存与服务端使用：视图只回掩码，前端永远拿不到明文。
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from aitester.config import Settings
from aitester.services.model_config import mask_key
from aitester.storage import JsonConfigRepository

VERSION = 1

# 渠道 ID 会直接拼进交换令牌的 URL 路径，出现这些字符只能说明用户填错了
_CHANNEL_FORBIDDEN = ("/", "?", "#", " ")


class KnowledgeConfigError(RuntimeError):
    """知识库配置校验失败，路由层映射 400，detail 面向用户且可照做。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def _default_config(settings: Settings) -> dict[str, Any]:
    return {
        "version": VERSION,
        "base_url": settings.weknora_base_url.strip().rstrip("/"),
        "channel_id": settings.weknora_channel_id.strip(),
        "host_origin": settings.weknora_host_origin.strip().rstrip("/"),
        "publish_token": settings.weknora_publish_token.get_secret_value().strip(),
        "api_key": settings.weknora_api_key.get_secret_value().strip(),
        "default_kb_ids": [],
    }


def _str(raw: dict[str, Any], key: str, default: str) -> str:
    value = raw.get(key, default)
    return str(value).strip() if value is not None else default


def _str_list(raw: dict[str, Any], key: str) -> list[str]:
    """KB id 列表：宽容接受任何可迭代的字符串项，逐项 strip 并去空去重。"""
    value = raw.get(key)
    if not isinstance(value, list):
        return []
    seen: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in seen:
            seen.append(text)
    return seen


def _normalized(config: dict[str, Any], seed: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """按种子重建配置形状，返回 (归一结果, 是否与磁盘现状不同)。"""
    normalized = {
        "version": VERSION,
        "base_url": _str(config, "base_url", seed["base_url"]).rstrip("/"),
        "channel_id": _str(config, "channel_id", seed["channel_id"]),
        "host_origin": _str(config, "host_origin", seed["host_origin"]).rstrip("/"),
        "publish_token": _str(config, "publish_token", seed["publish_token"]),
        "api_key": _str(config, "api_key", seed["api_key"]),
        "default_kb_ids": _str_list(config, "default_kb_ids"),
    }
    return normalized, normalized != config


def _check_base_url(value: str) -> str:
    """空串 = 暂不配置；非空必须是 http(s) 绝对地址。"""
    if not value:
        return ""
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise KnowledgeConfigError(
            "知识库服务地址需以 http:// 或 https:// 开头并包含主机名，"
            "例如 http://10.0.0.8:8080"
        )
    if parsed.query or parsed.fragment:
        raise KnowledgeConfigError("知识库服务地址不能带查询参数或锚点，只需协议、主机与端口")
    return value.rstrip("/")


def _check_host_origin(value: str) -> str:
    """Origin 就是浏览器地址栏的协议 + 主机 + 端口，不带路径。"""
    if not value:
        return ""
    parsed = urlparse(value)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise KnowledgeConfigError(
            "页面 Origin 只需协议、主机与端口，例如 http://localhost:5173（不要带路径）"
        )
    return f"{parsed.scheme}://{parsed.netloc}"


def _check_channel_id(value: str) -> str:
    for char in _CHANNEL_FORBIDDEN:
        if char in value:
            raise KnowledgeConfigError("渠道 ID 只需填写渠道标识本身，不能包含斜杠、问号或空格")
    return value


class KnowledgeConfigService:
    """知识库配置真相：构造时 load（缺则用种子，不落盘），每次变更立即 save。"""

    def __init__(self, repo: JsonConfigRepository, settings: Settings) -> None:
        self._repo = repo
        raw = repo.load()
        if raw is None:
            config = _default_config(settings)
        else:
            config, drifted = _normalized(raw, _default_config(settings))
            if drifted:
                repo.save(config)
        self._config = config

    # ── 读 ──────────────────────────────────────────────────────────

    @property
    def base_url(self) -> str:
        return str(self._config["base_url"])

    @property
    def channel_id(self) -> str:
        return str(self._config["channel_id"])

    @property
    def host_origin(self) -> str:
        return str(self._config["host_origin"])

    @property
    def publish_token(self) -> str:
        return str(self._config["publish_token"])

    @property
    def api_key(self) -> str:
        return str(self._config["api_key"])

    @property
    def default_kb_ids(self) -> list[str]:
        return list(self._config["default_kb_ids"])

    def get_view(self) -> dict[str, Any]:
        """前端视图：发布密钥与 API Key 只回掩码，绝不回传明文。"""
        token = self.publish_token
        api_key = self.api_key
        return {
            "base_url": self.base_url,
            "channel_id": self.channel_id,
            "host_origin": self.host_origin,
            "has_token": bool(token),
            "token_masked": mask_key(token),
            "has_api_key": bool(api_key),
            "api_key_masked": mask_key(api_key),
            "default_kb_ids": self.default_kb_ids,
        }

    # ── 写 ──────────────────────────────────────────────────────────

    def update(
        self,
        *,
        base_url: str | None = None,
        channel_id: str | None = None,
        host_origin: str | None = None,
        publish_token: str | None = None,
        api_key: str | None = None,
        default_kb_ids: list[str] | None = None,
    ) -> None:
        config = dict(self._config)
        if base_url is not None:
            config["base_url"] = _check_base_url(base_url.strip())
        if channel_id is not None:
            config["channel_id"] = _check_channel_id(channel_id.strip())
        if host_origin is not None:
            config["host_origin"] = _check_host_origin(host_origin.strip())
        # 空串 = 不改（前端不回传明文密钥）
        if publish_token is not None and publish_token.strip():
            config["publish_token"] = publish_token.strip()
        if api_key is not None and api_key.strip():
            config["api_key"] = api_key.strip()
        if default_kb_ids is not None:
            config["default_kb_ids"] = _str_list(
                {"default_kb_ids": default_kb_ids}, "default_kb_ids"
            )
        self._config = config
        self._repo.save(config)
