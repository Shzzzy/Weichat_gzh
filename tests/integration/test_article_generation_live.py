import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from wechat_ops.config import Settings
from wechat_ops.generation.schemas import GenerationJobRequest
from wechat_ops.generation.service import ArticleGenerationService
from wechat_ops.media.image_processor import ImageProcessor
from wechat_ops.media.image_service import ImageIngestionService
from wechat_ops.model_providers.fake import FakeModelProvider
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import ArticleAsset
from wechat_ops.storage.minio import S3ObjectStorage
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LIVE_TESTS") != "1",
    reason="需要真实 MinIO 和 PostgreSQL 容器",
)


async def test_generation_persists_cover_to_real_minio(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    storage = S3ObjectStorage(
        endpoint_url=str(Settings(_env_file=None).minio_endpoint),
        access_key="wechat_ops",
        secret_key="wechat_ops_minio_dev",
        bucket="wechat-ops-t03-test",
        presign_expiry_seconds=300,
    )
    await storage.ensure_bucket()
    file_service = StoredFileService(
        repository=SqlAlchemyStoredFileRepository(session_factory),
        storage=storage,
        max_upload_bytes=2 * 1024 * 1024,
    )
    provider = FakeModelProvider(
        default_text_response="# 真实存储测试\n\n公众号正文。",
        structured_responses=[
            {
                "thesis": "测试真实对象存储。",
                "sections": [
                    {
                        "heading": "第一段",
                        "purpose": "说明背景",
                        "key_points": ["要点一"],
                    },
                    {
                        "heading": "第二段",
                        "purpose": "给出结论",
                        "key_points": ["要点二"],
                    },
                ],
            },
            {
                "title": "真实存储中的封面生成测试",
                "summary": "验证 T04 生成版本和封面可以写入真实 MinIO。",
                "cover_prompt": "一只猫咪在自然光下观察玩具，科普插画",
            },
        ],
    )
    service = ArticleGenerationService(
        session_factory=session_factory,
        provider=provider,
        image_service=ImageIngestionService(
            file_service=file_service,
            processor=ImageProcessor(max_width=64, max_height=64),
        ),
        job_type=f"article-generation-live-{uuid4()}",
    )
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(
                name=f"动物行为实验室-{uuid4()}",
                positioning="动物行为科普",
                style_guide="科学、清晰",
            )
            session.add(account)
        account_id = account.id

    await service.create_job(
        GenerationJobRequest(
            account_id=account_id,
            idempotency_key=f"live-{uuid4()}",
            topic="真实 MinIO 封面持久化",
            reader_problem="验证生成资产可读取",
            instructions="生成简短测试正文",
        )
    )
    result = await service.execute_next("live-worker", now=datetime.now(UTC))

    assert result is not None
    assert result.created_new_version is True
    async with session_factory() as session:
        asset = (
            await session.execute(
                select(ArticleAsset).where(
                    ArticleAsset.article_version_id == result.version_id
                )
            )
        ).scalar_one()
    stored_file, content = await file_service.read(asset.stored_file_id)
    assert stored_file.storage_state.value == "ready"
    assert content.startswith(b"\x89PNG\r\n\x1a\n")
    await engine.dispose()
