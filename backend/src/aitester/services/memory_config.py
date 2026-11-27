"""记忆层运行期配置：``~/.AiTester/memory_config.json`` 是唯一真相。

形态与 services/capability_config.py 一致（目录常量 + 种子 + 自愈归一 + 视图 + 变更即存），
但内容只服务记忆底座：
- 出厂关闭：没配 Embedding Key 时绝不宣称可用（Hy Memory 构造即预热，会真连 API）。
- LLM 抽取可显式回落全局默认模型（uid 为空）——避免让用户重复填一份 Key。
- Embedding 缺省复用 DashScope 配置（用户已有一份 Key，两处不必各存一遍）。
"""

from __future__ import annotations

import copy
from typing import Any

from aitester.config import Settings
from aitester.services.model_config import ModelConfigService, mask_key
from aitester.storage import JsonConfigRepository

VERSION = 1

# hy-memory 的合法处理模式（与 HyMemoryClient.VALID_MODES 对齐；这里不 import 库，
# 以免配置层把记忆底座的导入成本带进每一条启动路径）
VALID_MODES = ("lite", "pro", "ultra")

MODE_NOTES: dict[str, str] = {
    "lite": "纯向量写入与检索，不调 LLM：最快、零抽取成本，记忆是原始片段。",
    "pro": "向量 + LLM 事实抽取（reconcile）：质量好，写入有额外耗时与 token 成本。",
    "ultra": "pro + System 2 认知层，需要图数据库（Kuzu）：能力最全，启动与开销最重。",
}


class MemoryConfigError(RuntimeError):
    """记忆配置校验失败，交互层映射 400，detail 面向用户且可照做。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def _default_config(settings: Settings) -> dict[str, Any]:
    """出厂配置：关闭态 + 默认 DashScope embedding（Key 回落到 .env 种子）。"""
    return {
        "version": VERSION,
        "enabled": False,
        "mode": "ultra",
        "llm": {
            "uid": "",          # 空 = 跟随全局默认模型
            "base_url": "",
            "api_key": "",
            "model": "",
            "max_tokens": 2000,
        },
        "embedding": {
            "base_url": settings.embedding_base_url,
            "api_key": settings.embedding_api_key or settings.dashscope_api_key,
            "model": settings.embedding_model,
            "dimensions": settings.embedding_dimensions,
        },
        "recall": {"limit": 6, "min_score": 0.4},
        "write": {"enabled": True},
    }


def _str(raw: dict[str, Any], key: str, default: str) -> str:
    value = raw.get(key, default)
    return str(value).strip() if value is not None else default


def _int(raw: dict[str, Any], key: str, default: int, *, low: int, high: int) -> int:
    try:
        value = int(raw.get(key, default))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


def _float(raw: dict[str, Any], key: str, default: float, *, low: float, high: float) -> float:
    try:
        value = float(raw.get(key, default))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


def _normalized(config: dict[str, Any], seed: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """按种子重建配置形状，返回 (归一结果, 是否与磁盘现状不同)。"""

    def section(name: str) -> dict[str, Any]:
        raw = config.get(name)
        return raw if isinstance(raw, dict) else {}

    llm_raw = section("llm")
    emb_raw = section("embedding")
    recall_raw = section("recall")
    write_raw = section("write")

    mode = _str(config, "mode", seed["mode"]).lower()
    if mode not in VALID_MODES:
        mode = seed["mode"]

    normalized = {
        "version": VERSION,
        "enabled": bool(config.get("enabled", seed["enabled"])),
        "mode": mode,
        "llm": {
            "uid": _str(llm_raw, "uid", seed["llm"]["uid"]),
            "base_url": _str(llm_raw, "base_url", seed["llm"]["base_url"]),
            "api_key": _str(llm_raw, "api_key", seed["llm"]["api_key"]),
            "model": _str(llm_raw, "model", seed["llm"]["model"]),
            "max_tokens": _int(llm_raw, "max_tokens", seed["llm"]["max_tokens"],
                               low=256, high=8192),
        },
        "embedding": {
            "base_url": _str(emb_raw, "base_url", seed["embedding"]["base_url"]),
            "api_key": _str(emb_raw, "api_key", seed["embedding"]["api_key"]),
            "model": _str(emb_raw, "model", seed["embedding"]["model"]),
            "dimensions": _int(emb_raw, "dimensions", seed["embedding"]["dimensions"],
                               low=64, high=4096),
        },
        "recall": {
            "limit": _int(recall_raw, "limit", seed["recall"]["limit"], low=1, high=50),
            "min_score": _float(recall_raw, "min_score", seed["recall"]["min_score"],
                                low=0.0, high=1.0),
        },
        "write": {"enabled": bool(write_raw.get("enabled", seed["write"]["enabled"]))},
    }
    return normalized, normalized != config


class MemoryConfigService:
    """记忆配置真相：构造时 load（缺则种子并落盘），每次变更立即 save。"""

    def __init__(
        self,
        repo: JsonConfigRepository,
        model_config: ModelConfigService,
        settings: Settings,
    ) -> None:
        self._repo = repo
        self._model_config = model_config
        self._settings = settings
        raw = repo.load()
        if raw is None:
            config = _default_config(settings)
            repo.save(config)
        else:
            config, drifted = _normalized(raw, _default_config(settings))
            if drifted:
                repo.save(config)
        self._config = config

    # ── 读 ──────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return bool(self._config["enabled"])

    @property
    def mode(self) -> str:
        return str(self._config["mode"])

    @property
    def write_enabled(self) -> bool:
        return bool(self._config["write"]["enabled"])

    @property
    def recall_limit(self) -> int:
        return int(self._config["recall"]["limit"])

    @property
    def recall_min_score(self) -> float:
        return float(self._config["recall"]["min_score"])

    def effective_embedding_key(self) -> str:
        """Embedding Key：配置优先，其次回落到 .env 种子（不写回）。"""
        return self._config["embedding"]["api_key"] or (
            self._settings.embedding_api_key or self._settings.dashscope_api_key
        )

    def embedding_settings(self) -> dict[str, Any]:
        """构造 client 用的 embedding 四元组（Key 已含回落）。"""
        emb = self._config["embedding"]
        return {
            "api_key": self.effective_embedding_key(),
            "base_url": emb["base_url"],
            "model": emb["model"],
            "dimensions": int(emb["dimensions"]),
        }

    def llm_credentials(self) -> dict[str, Any]:
        """LLM 抽取凭据：uid 为空或不可用时回落全局默认模型（读侧回落，不写回）。"""
        llm = self._config["llm"]
        api_key = llm["api_key"]
        base_url = llm["base_url"]
        model = llm["model"]
        if not (api_key and base_url and model):
            fallback = self._model_config.model_credentials(llm["uid"])
            api_key = api_key or fallback["api_key"]
            base_url = base_url or fallback["base_url"]
            model = model or fallback["model"]
        return {
            "api_key": api_key,
            "base_url": base_url,
            "model": model,
            "max_tokens": int(llm["max_tokens"]),
        }

    def get_view(self) -> dict[str, Any]:
        """前端视图：Key 一律打星，绝不回传明文。"""
        llm = self._config["llm"]
        emb = self._config["embedding"]
        return {
            "enabled": self._config["enabled"],
            "mode": self._config["mode"],
            "mode_notes": copy.deepcopy(MODE_NOTES),
            "llm": {
                "uid": llm["uid"],
                "base_url": llm["base_url"],
                "model": llm["model"],
                "max_tokens": llm["max_tokens"],
                "has_key": bool(llm["api_key"]),
                "key_masked": mask_key(llm["api_key"]),
            },
            "embedding": {
                "base_url": emb["base_url"],
                "model": emb["model"],
                "dimensions": emb["dimensions"],
                "has_key": bool(self.effective_embedding_key()),
                "key_masked": mask_key(self.effective_embedding_key()),
            },
            "recall": dict(self._config["recall"]),
            "write": dict(self._config["write"]),
        }

    # ── 写 ──────────────────────────────────────────────────────────

    def set_enabled(self, enabled: bool) -> None:
        if enabled and not self.effective_embedding_key():
            raise MemoryConfigError(
                "启用记忆前请先填写 Embedding API Key：记忆库要先能向量化才谈得上检索"
            )
        self._config["enabled"] = bool(enabled)
        self._repo.save(self._config)

    def set_mode(self, mode: str) -> None:
        value = (mode or "").strip().lower()
        if value not in VALID_MODES:
            raise MemoryConfigError(
                f"未知记忆模式「{mode}」：可选 {'、'.join(VALID_MODES)}"
            )
        self._config["mode"] = value
        self._repo.save(self._config)

    def set_llm(
        self,
        *,
        uid: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> None:
        llm = self._config["llm"]
        if uid is not None:
            value = uid.strip()
            # 空 = 跟随全局默认；非空必须是当前可用模型，否则抽取必然失败
            if value and not self._model_config.is_usable_uid(value):
                raise MemoryConfigError(
                    f"模型「{value}」当前不可用（未启用或提供商未配置 API Key）："
                    "请先在 设置 · 模型设置 处理，或留空跟随全局默认"
                )
            llm["uid"] = value
        if base_url is not None:
            llm["base_url"] = base_url.strip()
        # 空串 = 不改（前端不回传明文 Key）
        if api_key is not None and api_key.strip():
            llm["api_key"] = api_key.strip()
        if model is not None:
            llm["model"] = model.strip()
        if max_tokens is not None:
            llm["max_tokens"] = max(256, min(8192, int(max_tokens)))
        self._repo.save(self._config)

    def set_embedding(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        dimensions: int | None = None,
    ) -> None:
        emb = self._config["embedding"]
        if base_url is not None:
            emb["base_url"] = base_url.strip()
        if api_key is not None and api_key.strip():
            emb["api_key"] = api_key.strip()
        if model is not None:
            emb["model"] = model.strip()
        if dimensions is not None:
            value = int(dimensions)
            if value < 64 or value > 4096:
                raise MemoryConfigError("Embedding 维度应在 64–4096 之间")
            # 维度一旦变更，已有向量全部失效：记忆库需要重建（UI 会提示 reload）
            emb["dimensions"] = value
        self._repo.save(self._config)

    def set_recall(self, *, limit: int | None = None, min_score: float | None = None) -> None:
        recall = self._config["recall"]
        if limit is not None:
            recall["limit"] = max(1, min(50, int(limit)))
        if min_score is not None:
            recall["min_score"] = max(0.0, min(1.0, float(min_score)))
        self._repo.save(self._config)

    def set_write_enabled(self, enabled: bool) -> None:
        self._config["write"]["enabled"] = bool(enabled)
        self._repo.save(self._config)
