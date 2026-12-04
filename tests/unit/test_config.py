from wechat_ops.config import Settings


def test_settings_load_infrastructure_values_from_environment(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("SESSION_SECRET", "environment-session-secret-at-least-32")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://app:secret@db.example:5432/wechat_ops",
    )
    monkeypatch.setenv("REDIS_URL", "redis://redis.example:6379/2")
    monkeypatch.setenv("MINIO_ENDPOINT", "https://objects.example")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "access")
    monkeypatch.setenv("MINIO_SECRET_KEY", "secret")
    monkeypatch.setenv("MINIO_BUCKET", "article-assets")

    settings = Settings(_env_file=None)

    assert settings.environment == "test"
    assert str(settings.database_url) == "postgresql+psycopg://app:secret@db.example:5432/wechat_ops"
    assert str(settings.redis_url) == "redis://redis.example:6379/2"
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
