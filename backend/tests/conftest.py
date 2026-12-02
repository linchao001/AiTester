# OS 环境变量会直接灌进 Settings：`_env_file=None` 只挡 `.env` 文件，挡不住进程环境，
# 导出过 DEEPSEEK_API_KEY / DASHSCOPE_API_KEY 等变量的机器上「未配置模型 → 400」这类断言会翻红。
# autouse fixture 统一清掉 config.py 中由环境变量供值的字段，让测试起点一致。

import pytest

from aitester.services.project_config import ProjectService
from aitester.storage import FileJsonConfigRepository

# 对应 aitester/config.py 的 Settings 字段（pydantic-settings 默认按大写字段名读环境变量）。
_SETTINGS_ENV_VARS = (
    "HOST",
    "PORT",
    "DEEPSEEK_API_KEY",
    "DASHSCOPE_API_KEY",
    "WEKNORA_BASE_URL",
    "WEKNORA_CHANNEL_ID",
    "WEKNORA_PUBLISH_TOKEN",
    "WEKNORA_HOST_ORIGIN",
    "STORAGE_DSN",
    "CHECKPOINT_DSN",
)


@pytest.fixture
def project(tmp_path):
    """服务层共用夹具：真实 ProjectService + 临时需求目录，返回 (service, pid, root)。"""
    root = tmp_path / "reqs"
    root.mkdir()
    svc = ProjectService(FileJsonConfigRepository(tmp_path / "projects.json"))
    return svc, svc.create(name="订单系统", desc="", dir_=str(root), agents=["case_design"])["id"], root


@pytest.fixture(autouse=True)
def _clean_settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _SETTINGS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    # 启动期词表预热线程（main.lifespan）在测试进程里也会被拉起：warm() 拿到缓存词表只要
    # 0.22 秒，却会把 meter 的全局 _enc 翻成词表分支——test_context_meter 里那条「退字符
    # 兜底」的断言就在套件中途变红。置 0 让 warm() 只记因、不触网也不碰 _enc；
    # meter 自己的挂具（_isolated_meter）逐条删这个变量，C1 的用例口径不受影响。
    monkeypatch.setenv("AITESTER_TOKEN_WARM", "0")
