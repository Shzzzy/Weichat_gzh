import pytest

from wechat_ops.config import Settings


def test_development_database_default_uses_ipv4_loopback() -> None:
    settings = Settings(_env_file=None)

    assert (
        settings.database_url.get_secret_value()
        == "postgresql+psycopg://wechat_ops:wechat_ops_dev@127.0.0.1:5432/wechat_ops"
    )


def test_settings_load_infrastructure_values_from_environment(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("SESSION_SECRET", "environment-session-secret-at-least-32")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://app:secret@db.example:5432/wechat_ops",
    )
    monkeypatch.setenv("REDIS_URL", "redis://default:redis-secret@redis.example:6379/2")
    monkeypatch.setenv("MINIO_ENDPOINT", "https://objects.example")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "access")
    monkeypatch.setenv("MINIO_SECRET_KEY", "secret")
    monkeypatch.setenv("MINIO_BUCKET", "article-assets")

    settings = Settings(_env_file=None)

    assert settings.environment == "test"
    assert (
        settings.database_url.get_secret_value()
        == "postgresql+psycopg://app:secret@db.example:5432/wechat_ops"
    )
    assert (
        settings.redis_url.get_secret_value()
        == "redis://default:redis-secret@redis.example:6379/2"
    )
    assert str(settings.minio_endpoint) == "https://objects.example/"
    assert settings.minio_access_key.get_secret_value() == "access"
    assert settings.minio_secret_key.get_secret_value() == "secret"
    assert settings.minio_bucket == "article-assets"


def test_settings_rejects_short_session_secret(monkeypatch) -> None:
    monkeypatch.setenv("SESSION_SECRET", "too-short")

    try:
        Settings(_env_file=None)
    except ValueError as exc:
        assert "session_secret" in str(exc).lower()
    else:
        raise AssertionError("短会话密钥应被拒绝")


def test_production_rejects_default_session_secret(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(
        "SESSION_SECRET",
        "dev-only-change-me-session-secret-at-least-32-chars",
    )

    with pytest.raises(ValueError, match="session_secret"):
        Settings(_env_file=None)


def test_production_rejects_default_database_credentials(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SESSION_SECRET", "production-session-secret-at-least-32-chars")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://wechat_ops:wechat_ops_dev@localhost:5432/wechat_ops",
    )
    monkeypatch.setenv("MINIO_ACCESS_KEY", "production-access")
    monkeypatch.setenv("MINIO_SECRET_KEY", "production-minio-secret")

    with pytest.raises(ValueError, match="database_url"):
        Settings(_env_file=None)


def test_production_rejects_default_minio_credentials(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SESSION_SECRET", "production-session-secret-at-least-32-chars")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://production:strong-secret@db.example:5432/wechat_ops",
    )
    monkeypatch.setenv("MINIO_ACCESS_KEY", "wechat_ops")
    monkeypatch.setenv("MINIO_SECRET_KEY", "wechat_ops_minio_dev")

    with pytest.raises(ValueError, match="minio_secret_key"):
        Settings(_env_file=None)


def test_production_rejects_fake_model_provider(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SESSION_SECRET", "production-session-secret-at-least-32-chars")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://production:strong-secret@db.example:5432/wechat_ops",
    )
    monkeypatch.setenv("MINIO_ACCESS_KEY", "production-access")
    monkeypatch.setenv("MINIO_SECRET_KEY", "production-minio-secret")
    monkeypatch.setenv("MODEL_PROVIDER", "fake")

    with pytest.raises(ValueError, match="model_provider"):
        Settings(_env_file=None)


def test_production_requires_model_api_key_and_text_model(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SESSION_SECRET", "production-session-secret-at-least-32-chars")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://production:strong-secret@db.example:5432/wechat_ops",
    )
    monkeypatch.setenv("MINIO_ACCESS_KEY", "production-access")
    monkeypatch.setenv("MINIO_SECRET_KEY", "production-minio-secret")
    monkeypatch.setenv("MODEL_PROVIDER", "openai_compatible")

    with pytest.raises(ValueError, match="model_api_key.*model_text_model"):
        Settings(_env_file=None)


def test_production_rejects_default_reviewer_credentials(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SESSION_SECRET", "production-session-secret-at-least-32-chars")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://production:strong-secret@db.example:5432/wechat_ops",
    )
    monkeypatch.setenv("MINIO_ACCESS_KEY", "production-access")
    monkeypatch.setenv("MINIO_SECRET_KEY", "production-minio-secret")
    monkeypatch.setenv("MODEL_PROVIDER", "openai_compatible")
    monkeypatch.setenv("MODEL_API_KEY", "production-model-key")
    monkeypatch.setenv("MODEL_TEXT_MODEL", "production-text-model")

    with pytest.raises(ValueError, match="reviewer_api_token.*reviewer_identity"):
        Settings(_env_file=None)


def test_production_accepts_explicit_reviewer_credentials(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SESSION_SECRET", "production-session-secret-at-least-32-chars")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://production:strong-secret@db.example:5432/wechat_ops",
    )
    monkeypatch.setenv("MINIO_ACCESS_KEY", "production-access")
    monkeypatch.setenv("MINIO_SECRET_KEY", "production-minio-secret")
    monkeypatch.setenv("MODEL_PROVIDER", "openai_compatible")
    monkeypatch.setenv("MODEL_API_KEY", "production-model-key")
    monkeypatch.setenv("MODEL_TEXT_MODEL", "production-text-model")
    monkeypatch.setenv(
        "REVIEWER_API_TOKEN",
        "production-reviewer-api-token-at-least-32-chars",
    )
    monkeypatch.setenv("REVIEWER_IDENTITY", "正式审核人")

    settings = Settings(_env_file=None)

    assert settings.reviewer_identity == "正式审核人"
    assert (
        settings.reviewer_api_token.get_secret_value()
        == "production-reviewer-api-token-at-least-32-chars"
    )
