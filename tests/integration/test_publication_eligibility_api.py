import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.support.storage import MemoryObjectStorage
from wechat_ops.api.dependencies import ApplicationServices
from wechat_ops.config import Settings
from wechat_ops.domain.statuses import AuditStatus, ProductionStatus, PublicationStatus
from wechat_ops.health import DependencyStatus, HealthReport
from wechat_ops.main import create_app
from wechat_ops.model_providers.fake import FakeModelProvider
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import Article, ArticleVersion
from wechat_ops.models.quality import QualityReport, QualityReportStatus
from wechat_ops.models.review import Review, ReviewDecision
from wechat_ops.publication.service import PublicationEligibilityService
from wechat_ops.qa.service import ArticleQAService
from wechat_ops.rendering.service import ArticleRenderService
from wechat_ops.review.service import ReviewService
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService
from wechat_ops.versions.service import RevisionService

TEST_TOKEN = "publication-eligibility-token-at-least-32-characters"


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


async def _create_publication_data(session_factory) -> tuple:
    body = "研究显示，约60%的猫会踩奶。"
    snapshot_hash = hashlib.sha256(body.encode()).hexdigest()
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"发布资格 API 账号-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                title="发布资格 API",
                summary="摘要",
                markdown_body=body,
                rendered_html="",
                disclosure="",
                snapshot_hash=snapshot_hash,
                render_hash=hashlib.sha256(b"render").hexdigest(),
                renderer_version="t04-unrendered",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="publication-api-test",
            )
            session.add(version)
            await session.flush()
            article.current_version_id = version.id
            report = QualityReport(
                article_id=article.id,
                article_version_id=version.id,
                run_no=1,
                snapshot_hash=snapshot_hash,
                status=QualityReportStatus.PASSED,
                rule_version="qa-v1",
                summary="通过",
                started_at=datetime.now(UTC),
                completed_at=datetime.now(UTC),
                model_metadata={},
            )
            session.add(report)
            await session.flush()
            review = Review(
                article_id=article.id,
                article_version_id=version.id,
                snapshot_hash=snapshot_hash,
                quality_report_id=report.id,
                decision=ReviewDecision.APPROVED,
                reviewer="发布资格审核人",
                reason="通过",
                acknowledged_finding_ids=[],
            )
            session.add(review)
            await session.flush()
            version.audit_status = AuditStatus.PENDING_REVIEW
            await session.flush()
            version.audit_status = AuditStatus.APPROVED
            await session.flush()
        return article.id, version.id, report.id, review.id


@pytest_asyncio.fixture
async def publication_api_environment(migrated_database: str):
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    file_service = StoredFileService(
        repository=SqlAlchemyStoredFileRepository(session_factory),
        storage=MemoryObjectStorage(),
        max_upload_bytes=2 * 1024 * 1024,
    )
    services = ApplicationServices(
        session_factory=session_factory,
        file_service=file_service,
        render_service=ArticleRenderService(session_factory=session_factory),
        qa_service=ArticleQAService(
            session_factory=session_factory,
            provider=FakeModelProvider(),
            job_type=f"publication-api-qa-{uuid4()}",
        ),
        review_service=ReviewService(session_factory=session_factory),
        revision_service=RevisionService(session_factory=session_factory),
        publication_eligibility_service=PublicationEligibilityService(
            session_factory=session_factory
        ),
    )
    app = create_app(
        settings=Settings(
            _env_file=None,
            environment="test",
            reviewer_api_token=TEST_TOKEN,
            reviewer_identity="发布资格审核人",
        ),
        health_service=StubHealthService(),
        application_services=services,
    )
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers={"Authorization": f"Bearer {TEST_TOKEN}"},
        ) as client:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as anonymous:
                yield client, anonymous, session_factory
    finally:
        await engine.dispose()


async def test_publication_eligibility_api_returns_complete_result(
    publication_api_environment,
) -> None:
    client, _, session_factory = publication_api_environment
    article_id, version_id, report_id, review_id = await _create_publication_data(
        session_factory
    )

    response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}"
        "/publication-eligibility"
    )

    assert response.status_code == 200
    assert response.json() == {
        "article_id": str(article_id),
        "version_id": str(version_id),
        "is_current_version": True,
        "production_status": "generated",
        "audit_status": "approved",
        "publication_status": "not_entered",
        "latest_quality_report_id": str(report_id),
        "latest_quality_report_run_no": 1,
        "latest_quality_report_status": "passed",
        "matched_review_id": str(review_id),
        "eligible": True,
        "blockers": [],
    }


async def test_publication_eligibility_api_requires_authentication(
    publication_api_environment,
) -> None:
    _, anonymous, session_factory = publication_api_environment
    article_id, version_id, _, _ = await _create_publication_data(session_factory)

    response = await anonymous.get(
        f"/api/articles/{article_id}/versions/{version_id}"
        "/publication-eligibility"
    )

    assert response.status_code == 401


async def test_publication_eligibility_api_returns_404_for_unknown_version(
    publication_api_environment,
) -> None:
    client, _, session_factory = publication_api_environment
    article_id, _, _, _ = await _create_publication_data(session_factory)

    response = await client.get(
        f"/api/articles/{article_id}/versions/{uuid4()}/publication-eligibility"
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "文章版本不存在"
