from functools import lru_cache
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_SESSION_SECRET = "dev-only-change-me-session-secret-at-least-32-chars"


class Settings(BaseSettings):
    """应用运行配置，敏感值使用 SecretStr 避免意外写入日志。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "AI 微信公众号自动化运营系统"
    app_version: str = "0.1.0"
    environment: Literal["development", "test", "production"] = "development"

    session_secret: SecretStr = Field(
        default=SecretStr(_DEV_SESSION_SECRET),
        min_length=32,
    )

    database_url: str = (
        "postgresql+psycopg://wechat_ops:wechat_ops_dev@localhost:5432/wechat_ops"
    )
    redis_url: str = "redis://localhost:6379/0"

    minio_endpoint: AnyHttpUrl = AnyHttpUrl("http://localhost:9000")
    minio_access_key: SecretStr = SecretStr("wechat_ops")
    minio_secret_key: SecretStr = SecretStr("wechat_ops_minio_dev")
    minio_bucket: str = "wechat-ops"

    healthcheck_timeout_seconds: float = Field(default=3.0, gt=0, le=30)

    @model_validator(mode="after")
    def reject_insecure_production_secret(self) -> "Settings":
        if (
            self.environment == "production"
            and self.session_secret.get_secret_value() == _DEV_SESSION_SECRET
        ):
            raise ValueError("生产环境必须设置独立的 session_secret")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
