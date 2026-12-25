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

    database_dsn: str = Field(
        default="postgresql://postgres:postgres@127.0.0.1:5432/zimeitiai",
        alias="DATABASE_URL",
    )
    storage_path: Path = Field(default=Path("var/storage"), alias="STORAGE_PATH")
    card_template_path: Path | None = Field(default=None, alias="CARD_TEMPLATE_PATH")
    font_path: Path = Field(default=Path(r"C:\Windows\Fonts\msyh.ttc"), alias="FONT_PATH")
    api_key: str | None = Field(default=None, alias="API_KEY")
    operator_keys: dict[str, OperatorCredential] = Field(default_factory=dict, alias="OPERATOR_KEYS")
    @field_validator("operator_keys")
    @classmethod
    def distinct_personal_keys(cls, operators):
        """找出不应被重复配置的个人访问密钥。"""
        keys = [operator.key.get_secret_value() for operator in operators.values()]
        if any(not key.strip() for key in keys) or len(set(keys)) != len(keys):
            raise ValueError("每个操作人都需要独立且非空的密钥")
        return operators

    llm_provider: str = Field(default="local", alias="LLM_PROVIDER")
    llm_base_url: str = Field(default="https://api.openai.com/v1", alias="LLM_BASE_URL")
    llm_api_key: str | None = Field(default=None, alias="LLM_API_KEY")
    llm_model: str = Field(default="gpt-4.1-mini", alias="LLM_MODEL")
    wechat_accounts: dict[str, WechatAccount] = Field(default_factory=dict, alias="WECHAT_ACCOUNTS")
    publisher_provider: str = Field(default="test", alias="PUBLISHER_PROVIDER")
    worker_poll_seconds: float = Field(default=0.5, alias="WORKER_POLL_SECONDS")
    job_lease_seconds: int = Field(default=300, alias="JOB_LEASE_SECONDS")


@lru_cache
def get_settings() -> Settings:
    """读取并缓存环境配置，供各模块共用。"""
    return Settings()

"""从环境变量读取服务配置，并集中保存默认值。"""


