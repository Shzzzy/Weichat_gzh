import asyncio
import os
import sys
from collections.abc import AsyncIterator, Iterator

import pytest
import pytest_asyncio
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from alembic import command
from wechat_ops.config import Settings

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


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


@pytest.fixture(scope="session")
def database_url() -> str:
    return os.getenv(
        "TEST_DATABASE_URL",
        "postgresql+psycopg://wechat_ops:wechat_ops_dev@127.0.0.1:5432/wechat_ops",
    )


@pytest.fixture(scope="session")
def migrated_database(database_url: str) -> str:
    previous_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = database_url
    try:
        command.upgrade(Config("alembic.ini"), "head")
    finally:
        if previous_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_url
    return database_url


@pytest_asyncio.fixture
async def db_session(migrated_database: str) -> AsyncIterator[AsyncSession]:
    engine: AsyncEngine = create_async_engine(migrated_database)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(bind=connection, expire_on_commit=False)
        try:
            yield session
        finally:
            await session.close()
            if transaction.is_active:
                await transaction.rollback()
    await engine.dispose()
