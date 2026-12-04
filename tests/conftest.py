from collections.abc import Iterator

import pytest

from wechat_ops.config import Settings


@pytest.fixture
def test_settings() -> Iterator[Settings]:
    yield Settings(
        _env_file=None,
        environment="test",
        session_secret="test-session-secret-at-least-32-characters",
        database_url="postgresql+psycopg://wechat_ops:test@localhost:5432/wechat_ops_test",
        redis_url="redis://localhost:6379/15",
        minio_endpoint="http://localhost:9000",
        minio_access_key="test-access-key",
        minio_secret_key="test-secret-key",
        minio_bucket="wechat-ops-test",
    )
