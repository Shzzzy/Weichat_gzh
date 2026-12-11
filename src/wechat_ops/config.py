from functools import lru_cache
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

_DEV_SESSION_SECRET = "dev-only-change-me-session-secret-at-least-32-chars"
_DEV_DATABASE_URL = "postgresql+psycopg://wechat_ops:wechat_ops_dev@127.0.0.1:5432/wechat_ops"
_DEV_DATABASE_PASSWORD = "wechat_ops_dev"
_DEV_MINIO_SECRET_KEY = "wechat_ops_minio_dev"
_DEV_REVIEWER_API_TOKEN = "dev-only-reviewer-api-token-at-least-32-chars"
_DEV_REVIEWER_IDENTITY = "本地审核员"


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

    database_url: SecretStr = SecretStr(_DEV_DATABASE_URL)
    redis_url: SecretStr = SecretStr("redis://localhost:6379/0")

    minio_endpoint: AnyHttpUrl = AnyHttpUrl("http://localhost:9000")
    minio_access_key: SecretStr = SecretStr("wechat_ops")
    minio_secret_key: SecretStr = SecretStr(_DEV_MINIO_SECRET_KEY)
    minio_bucket: str = "wechat-ops"
    minio_presign_expiry_seconds: int = Field(default=300, ge=1, le=900)
    max_upload_bytes: int = Field(default=10 * 1024 * 1024, gt=0, le=100 * 1024 * 1024)
    image_max_pixels: int = Field(default=40_000_000, gt=0)
    image_max_side: int = Field(default=12_000, gt=0)
    image_max_width: int = Field(default=2048, gt=0)
    image_jpeg_quality: int = Field(default=85, ge=1, le=95)

    healthcheck_timeout_seconds: float = Field(default=3.0, gt=0, le=30)
    model_provider: Literal["fake", "openai_compatible"] = "fake"
    model_base_url: AnyHttpUrl = AnyHttpUrl("https://api.openai.com/v1/")
    model_api_key: SecretStr | None = None
    model_text_model: str | None = None
    model_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    qa_worker_id: str | None = None
    qa_worker_poll_seconds: float = Field(default=1.0, gt=0, le=60)
    reviewer_api_token: SecretStr = Field(
        default=SecretStr(_DEV_REVIEWER_API_TOKEN),
        min_length=32,
    )
    reviewer_identity: str = Field(default=_DEV_REVIEWER_IDENTITY, min_length=1)

    @model_validator(mode="after")
    def reject_insecure_production_credentials(self) -> "Settings":
        if self.environment != "production":
            return self

        problems: list[str] = []
        if self.session_secret.get_secret_value() == _DEV_SESSION_SECRET:
            problems.append("生产环境必须设置独立的 session_secret")
        if make_url(self.database_url.get_secret_value()).password == _DEV_DATABASE_PASSWORD:
            problems.append("生产环境必须替换开发默认的 database_url 凭据")
        if self.minio_secret_key.get_secret_value() == _DEV_MINIO_SECRET_KEY:
            problems.append("生产环境必须替换开发默认的 minio_secret_key")
        if self.model_provider == "fake":
            problems.append("生产环境禁止使用 fake model_provider")
        if self.model_provider == "openai_compatible" and (
            self.model_api_key is None or not self.model_text_model
        ):
            problems.append("生产环境必须配置 model_api_key 和 model_text_model")
        if (
            self.reviewer_api_token.get_secret_value() == _DEV_REVIEWER_API_TOKEN
            or self.reviewer_identity == _DEV_REVIEWER_IDENTITY
        ):
            problems.append(
                "生产环境必须配置独立的 reviewer_api_token 和 reviewer_identity"
            )

        if problems:
            raise ValueError("; ".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
