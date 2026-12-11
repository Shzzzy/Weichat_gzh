import io
import os
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from wechat_ops.api.dependencies import ApplicationServices
from wechat_ops.config import Settings
from wechat_ops.domain.statuses import AuditStatus, ProductionStatus, PublicationStatus
from wechat_ops.domain.versioning import (
    ArticleSnapshot,
    compute_render_hash,
    compute_snapshot_hash,
)
from wechat_ops.health import DependencyStatus, HealthReport
from wechat_ops.main import create_app
from wechat_ops.model_providers.fake import FakeModelProvider
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import (
    Article,
    ArticleAsset,
    ArticleVersion,
    AssetSourceType,
    AssetType,
)
from wechat_ops.publication.service import PublicationEligibilityService
from wechat_ops.qa.service import ArticleQAService
from wechat_ops.rendering.service import ArticleRenderService
from wechat_ops.review.service import ReviewService
from wechat_ops.storage.minio import S3ObjectStorage
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService
from wechat_ops.versions.service import RevisionService

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LIVE_TESTS") != "1",
    reason="需要真实 MinIO 和 PostgreSQL 容器",
)


class StubHealthService:
    async def check(self) -> HealthReport:
        return HealthReport(
            status="ok",
            checks={
                "app": DependencyStatus(status="ok"),
                "postgres": DependencyStatus(status="ok"),
                "redis": DependencyStatus(status="ok"),
                "minio": DependencyStatus(status="ok"),
            },
            checked_at=datetime.now(UTC),
        )


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (96, 64), color).save(buffer, format="PNG")
    return buffer.getvalue()


async def test_preview_api_serves_real_minio_assets(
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
    file_service = StoredFileService(
        repository=SqlAlchemyStoredFileRepository(session_factory),
        storage=storage,
        max_upload_bytes=2 * 1024 * 1024,
    )
    services = ApplicationServices(
        session_factory=session_factory,
        file_service=file_service,
        render_service=ArticleRenderService(session_factory=session_factory),
        qa_service=ArticleQAService(
            session_factory=session_factory,
            provider=FakeModelProvider(),
            job_type=f"preview-live-qa-{uuid4()}",
        ),
        review_service=ReviewService(session_factory=session_factory),
        revision_service=RevisionService(session_factory=session_factory),
        publication_eligibility_service=PublicationEligibilityService(
            session_factory=session_factory
        ),
    )
    app = create_app(
        health_service=StubHealthService(),
        application_services=services,
    )
    cover = await file_service.upload(
        content=_png_bytes((20, 100, 60)),
        original_name="live-cover.png",
        declared_mime_type="image/png",
    )
    inline = await file_service.upload(
        content=_png_bytes((130, 80, 30)),
        original_name="live-inline.png",
        declared_mime_type="image/png",
    )
    markdown_body = f"## 真实图片\n\n正文。\n\n![配图](asset:{inline.id})"
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"宠物行为研究所-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            snapshot = ArticleSnapshot(
                title="真实 MinIO 预览测试",
                summary="真实对象存储中的文章预览。",
                markdown_body=markdown_body,
                disclosure="本文不含商业推广。",
                image_hashes=(cover.sha256, inline.sha256),
                source_snapshot_hashes=(),
            )
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                title="真实 MinIO 预览测试",
                summary="真实对象存储中的文章预览。",
                markdown_body=markdown_body,
                rendered_html="",
                disclosure="本文不含商业推广。",
                snapshot_hash=compute_snapshot_hash(snapshot),
                render_hash=compute_render_hash("", "t04-unrendered"),
                renderer_version="t04-unrendered",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="live-test",
            )
            session.add(version)
            await session.flush()
            session.add_all(
                [
                    ArticleAsset(
                        article_version_id=version.id,
                        stored_file_id=cover.id,
                        asset_type=AssetType.COVER,
                        source_type=AssetSourceType.AI_GENERATED,
                        prompt="cover",
                        license_note="live test",
                        width=96,
                        height=64,
                        cost_amount=Decimal("0"),
                        currency="CNY",
                    ),
                    ArticleAsset(
                        article_version_id=version.id,
                        stored_file_id=inline.id,
                        asset_type=AssetType.INLINE,
                        source_type=AssetSourceType.AI_GENERATED,
                        prompt="inline",
                        license_note="live test",
                        width=96,
                        height=64,
                        cost_amount=Decimal("0"),
                        currency="CNY",
                    ),
                ]
            )
            article.current_version_id = version.id
            await session.flush()
        article_id = article.id
        version_id = version.id

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        page = await client.get(
            f"/preview/articles/{article_id}/versions/{version_id}"
        )
        cover_response = await client.get(
            f"/api/articles/{article_id}/versions/{version_id}/assets/{cover.id}"
        )
        inline_response = await client.get(
            f"/api/articles/{article_id}/versions/{version_id}/assets/{inline.id}"
        )

    assert page.status_code == 200
    assert "真实 MinIO 预览测试" in page.text
    assert cover_response.status_code == 200
    assert cover_response.content.startswith(b"\x89PNG")
    assert inline_response.status_code == 200
    assert inline_response.content.startswith(b"\x89PNG")
    await engine.dispose()
