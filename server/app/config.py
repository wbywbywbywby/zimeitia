"""
服务配置模块。

Settings 从环境变量和 .env 读取配置。代码里的默认值供本地开发使用。
get_settings() 缓存当前进程的配置，模型和平台密钥由运行环境持有。
"""

from functools import lru_cache
from pathlib import Path

from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class WechatAccount(BaseModel):
    access_token: SecretStr
    thumb_media_id: str


class OperatorCredential(BaseModel):
    key: SecretStr
    role: Literal["operator", "veterinary", "admin"] = "operator"
    brand_ids: list[str] | None = None


class Settings(BaseSettings):
    """从环境变量读取配置，密钥不会进入 LangGraph 工作流状态。"""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True
    )

    # 数据库和文件位置。相对路径以启动时的工作目录为基准。
    database_dsn: str = Field(
        default="postgresql://postgres:postgres@127.0.0.1:5432/zimeitiai",
        alias="DATABASE_URL",
    )
    storage_path: Path = Field(default=Path("var/storage"), alias="STORAGE_PATH")
    card_template_path: Path | None = Field(default=None, alias="CARD_TEMPLATE_PATH")
    font_path: Path = Field(default=Path(r"C:\Windows\Fonts\msyh.ttc"), alias="FONT_PATH")
    # 接入层身份配置。配置个人密钥后优先按操作人编号验证。
    api_key: str | None = Field(default=None, alias="API_KEY")
    operator_keys: dict[str, OperatorCredential] = Field(default_factory=dict, alias="OPERATOR_KEYS")
    @field_validator("operator_keys")
    @classmethod
    def distinct_personal_keys(cls, operators):
        """
        校验个人访问密钥。

        Args:
            operators: 按操作人编号组织的个人凭据。

        Returns:
            每个操作人都使用独立且非空密钥时返回原配置，否则抛出 ValueError。
        """
        keys = [operator.key.get_secret_value() for operator in operators.values()]
        if any(not key.strip() for key in keys) or len(set(keys)) != len(keys):
            raise ValueError("每个操作人都需要独立且非空的密钥")
        return operators

    # auto 在密钥为空时使用本地模板，有密钥时调用配置的文本接口。
    llm_provider: Literal["local", "auto", "openai_compatible"] = Field(default="local", alias="LLM_PROVIDER")
    llm_base_url: str = Field(default="https://api.openai.com/v1", alias="LLM_BASE_URL")
    llm_api_key: SecretStr | None = Field(default=None, alias="LLM_API_KEY")
    llm_model: str = Field(default="gpt-4.1-mini", alias="LLM_MODEL")
    @property
    def use_local_llm(self) -> bool:
        """自动模式下空密钥保留离线体验，显式指定外部接口时必须提供密钥。"""
        return self.llm_provider == "local" or (self.llm_provider == "auto" and not self.llm_api_key)

    # 图片模型使用独立的阿里云密钥。留空时由 Pillow 单独制作卡片。
    image_provider: Literal["auto", "local", "dashscope"] = Field(default="auto", alias="IMAGE_PROVIDER")
    image_api_style: Literal["auto", "openai", "dashscope"] = Field(default="auto", alias="IMAGE_API_STYLE")
    image_timeout_seconds: float = Field(default=600, gt=0, alias="IMAGE_TIMEOUT_SECONDS")
    pet_appearances: dict[str, str] = Field(default_factory=dict, alias="PET_APPEARANCES")
    dashscope_api_key: SecretStr | None = Field(default=None, alias="DASHSCOPE_API_KEY")
    image_base_url: str = Field(
        default="https://llm-kwjgmfyzqyym6dpc.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        alias="IMAGE_BASE_URL",
    )
    image_model: str = Field(default="qwen-image-3.0", alias="IMAGE_MODEL")

    @property
    def active_image_model(self) -> str:
        """返回当前启用的配图模型名称，供启动脚本和健康检查使用。"""
        if self.image_provider != "local" and self.dashscope_api_key and self.dashscope_api_key.get_secret_value().strip():
            return self.image_model
        return "local"

    # 公众号配置按目标账号编号查找。发布器默认使用测试模式。
    wechat_accounts: dict[str, WechatAccount] = Field(default_factory=dict, alias="WECHAT_ACCOUNTS")
    publisher_provider: str = Field(default="test", alias="PUBLISHER_PROVIDER")
    worker_poll_seconds: float = Field(default=0.5, alias="WORKER_POLL_SECONDS")
    job_lease_seconds: int = Field(default=300, alias="JOB_LEASE_SECONDS")


@lru_cache
def get_settings() -> Settings:
    """
    读取并缓存当前进程的服务配置。

    Returns:
        供应用和后台 Worker 使用的 Settings 实例。
    """
    return Settings()
