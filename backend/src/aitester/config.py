from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# 应用级配置与运行期数据的唯一家目录：跨项目共享，不进代码仓库。
# 唯一定义点在这里；main.py 与 memory/ 都经 app_data_dir() 现取（测试可改本模块常量）。
APP_DATA_DIR = Path.home() / ".AiTester"


def app_data_dir() -> Path:
    """``~/.AiTester``：现取模块常量，测试改 ``APP_DATA_DIR`` 即可整体改道。"""
    return APP_DATA_DIR


DEFAULT_EMBEDDING_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_EMBEDDING_MODEL = "text-embedding-v4"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 8000

    # 设备连接探测：SSH 建连/认证超时（秒）
    device_probe_timeout: float = 5.0

    # 仅首次启动生成 ~/.AiTester/model_config.json 时作为种子读取
    deepseek_api_key: str = ""
    dashscope_api_key: str = ""

    # 记忆层 Embedding（DashScope 兼容接口）
    embedding_api_key: str = ""
    embedding_base_url: str = DEFAULT_EMBEDDING_BASE_URL
    embedding_model: str = DEFAULT_EMBEDDING_MODEL
    embedding_dimensions: int = 1024

    # WeKnora 安全嵌入：发布密钥只由服务端用于交换短效会话令牌
    weknora_base_url: str = "http://localhost"
    weknora_channel_id: str = "bcf00efd-4b68-41ab-9de8-2222becc246b"
    weknora_publish_token: SecretStr = SecretStr("")
    weknora_host_origin: str = "http://localhost:5173"

    # WeKnora 机器身份：空间级 scoped API Key，供智能体后端调检索/文档接口
    weknora_api_key: SecretStr = SecretStr("")

    # 平台数据存储引擎 DSN（设备/项目/测试/部署/日志/四类配置）：
    # 留空 = SQLite（默认，~/.AiTester/platform.db；首次启动时自动建表并幂等导入现有 JSON 存量）；
    # json:// = 旧 JSON 文件模式（~/.AiTester/*.json，兼容回退）；
    # mariadb://user:password@host:3306/aitester = MariaDB；
    # postgresql://user:password@host:5432/aitester = PostgreSQL。
    # 密码含特殊字符时需 URL 编码（例如 @ 写成 %40）
    storage_dsn: str = ""

    # 智能体存储引擎 DSN（LangGraph 检查点 + 任务表）：
    # 留空 = 每项目一个 {project.dir}/.AiTester/store.db（SQLite，项目自包含）；
    # postgresql://user:password@host:5432/aitester = PG 集中库（按 project_id 建 schema 隔离）
    checkpoint_dsn: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()