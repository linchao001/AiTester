"""记忆配置服务：种子、自愈、Key 打星、校验与回落口径。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from aitester.config import Settings
from aitester.services.memory_config import (
    VALID_MODES,
    MemoryConfigError,
    MemoryConfigService,
)
from aitester.services.model_config import ModelConfigService
from aitester.storage import FileJsonConfigRepository


def _settings(**overrides) -> Settings:
    base = dict(
        embedding_api_key="",
        dashscope_api_key="",
        embedding_base_url="https://dashscope.example/v1",
        embedding_model="text-embedding-v4",
        embedding_dimensions=1024,
    )
    base.update(overrides)
    return Settings(**base)


def _service(tmp_path: Path, *, settings: Settings | None = None, config=None):
    s = settings or _settings()
    model_config = ModelConfigService(
        FileJsonConfigRepository(tmp_path / "model_config.json"), s
    )
    path = tmp_path / "memory_config.json"
    if config is not None:
        path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    return MemoryConfigService(
        FileJsonConfigRepository(path), model_config, s
    ), path


def test_seeds_disabled_config_on_first_boot(tmp_path):
    service, path = _service(tmp_path)

    assert path.exists()
    view = service.get_view()
    assert view["enabled"] is False
    assert view["mode"] == "ultra"
    assert view["recall"] == {"limit": 6, "min_score": 0.4}
    assert view["write"] == {"enabled": True}


def test_invalid_stored_values_are_normalized_and_saved(tmp_path):
    raw = {
        "version": 1,
        "enabled": False,
        "mode": "turbo",
        "llm": {"uid": None, "max_tokens": 99},
        "embedding": {"dimensions": 7},
        "recall": {"limit": 900, "min_score": 3},
    }
    service, path = _service(tmp_path, config=raw)

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["mode"] in VALID_MODES
    assert saved["llm"]["max_tokens"] == 256          # 下限夹紧
    assert saved["embedding"]["dimensions"] == 64     # 下限夹紧
    assert saved["recall"] == {"limit": 50, "min_score": 1.0}
    assert service.get_view()["mode"] == saved["mode"]


def test_view_masks_keys(tmp_path):
    settings = _settings(dashscope_api_key="sk-abcdefghijklmn")
    service, _ = _service(tmp_path, settings=settings)

    view = service.get_view()
    assert view["embedding"]["key_masked"] == "sk-a…klmn"
    assert "sk-abcdefghijklmn" not in json.dumps(view, ensure_ascii=False)


def test_enable_requires_embedding_key(tmp_path):
    service, _ = _service(tmp_path)          # 无任何 Key

    with pytest.raises(MemoryConfigError) as exc:
        service.set_enabled(True)
    assert "Embedding" in exc.value.detail

    service.set_embedding(api_key="sk-local")
    service.set_enabled(True)
    assert service.enabled is True


def test_embedding_key_falls_back_to_settings(tmp_path):
    settings = _settings(embedding_api_key="sk-from-env")
    service, _ = _service(tmp_path, settings=settings)

    assert service.effective_embedding_key() == "sk-from-env"
    assert service.embedding_settings()["api_key"] == "sk-from-env"


def test_mode_validation(tmp_path):
    service, _ = _service(tmp_path)

    with pytest.raises(MemoryConfigError):
        service.set_mode("turbo")
    service.set_mode("pro")
    assert service.mode == "pro"


def test_empty_api_key_does_not_clear_existing(tmp_path):
    service, path = _service(tmp_path)
    service.set_embedding(api_key="sk-keep")

    service.set_embedding(api_key="   ")     # 前端不回传明文 → 空串视为不改
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["embedding"]["api_key"] == "sk-keep"


def test_llm_credentials_fall_back_to_global_default(tmp_path):
    """uid/Key 都没填时，复用全局默认模型的接入三元组（不写回配置）。"""
    settings = _settings(deepseek_api_key="sk-deepseek")
    model_config = ModelConfigService(
        FileJsonConfigRepository(tmp_path / "model_config.json"), settings
    )
    model_config.set_default("deepseek/deepseek-flash")
    service = MemoryConfigService(
        FileJsonConfigRepository(tmp_path / "memory_config.json"),
        model_config,
        settings,
    )

    creds = service.llm_credentials()
    assert creds["api_key"] == "sk-deepseek"
    assert creds["base_url"] == "https://api.deepseek.com"
    assert creds["model"] == "deepseek-flash"
    # 回落是读侧的，配置里仍为空
    assert service.get_view()["llm"]["uid"] == ""


def test_llm_uid_must_be_usable_when_given(tmp_path):
    service, _ = _service(tmp_path)

    with pytest.raises(MemoryConfigError):
        service.set_llm(uid="deepseek/deepseek-flash")   # 无 Key → 不可用


def test_recall_and_write_updates_persist(tmp_path):
    service, path = _service(tmp_path)

    service.set_recall(limit=12, min_score=0.55)
    service.set_write_enabled(False)

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["recall"] == {"limit": 12, "min_score": 0.55}
    assert saved["write"] == {"enabled": False}
    assert service.write_enabled is False
