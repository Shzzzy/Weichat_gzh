import asyncio
import hashlib
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.support.storage import MemoryObjectStorage
from wechat_ops.api.auth import ReviewerIdentity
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
from wechat_ops.models.article import Article, ArticleVersion, ArticleVersionSource
from wechat_ops.models.quality import (
    QualityFinding,
    QualityReport,
    QualityReportStatus,
    QualitySeverity,
)
from wechat_ops.models.review import Review, ReviewDecision
from wechat_ops.models.source import SourceDocument, SourceTier
from wechat_ops.publication.service import PublicationEligibilityService
from wechat_ops.qa.service import ArticleQAService
from wechat_ops.rendering.service import ArticleRenderService
from wechat_ops.review.schemas import ReviewDecisionRequest
from wechat_ops.review.service import ReviewService, ReviewValidationError
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService
from wechat_ops.versions.service import RevisionService

TEST_TOKEN = "test-reviewer-api-token-at-least-32-characters"
TEST_IDENTITY = "测试审核人"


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


class FailingStatusReviewService(ReviewService):
    async def _apply_audit_status(self, session, version, decision) -> AuditStatus:
        raise RuntimeError("模拟审核状态更新失败")


class BypassValidationReviewService(ReviewService):
    async def _validate_decision_request(self, session, **kwargs) -> None:
        return None


class ReviewDataSet:
    def __init__(self, article_id, version_id, report_id, warning_ids=()) -> None:
        self.article_id = article_id
        self.version_id = version_id
        self.report_id = report_id
        self.warning_ids = tuple(warning_ids)


async def _create_review_data(
    session_factory,
    *,
    status: QualityReportStatus = QualityReportStatus.PASSED,
    warning_count: int = 0,
    run_no: int = 1,
    report_snapshot_hash: str | None = None,
    version_no: int = 1,
) -> ReviewDataSet:
    body = "研究显示，60%的猫会踩奶。"
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"审核 API 账号-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            source_rows = []
            for index, raw_text in enumerate(
                (
                    "研究显示，60%的猫会踩奶。",
                    "另一项研究记录60%的猫出现踩奶行为。",
                ),
                start=1,
            ):
                source = SourceDocument(
                    article_id=article.id,
                    title=f"来源 {index}",
                    publisher="研究机构",
                    source_url=f"https://example.com/review-{index}",
                    canonical_url=f"https://example.com/review-{index}",
                    published_at=datetime(2025, 1, index, tzinfo=UTC),
                    fetched_at=datetime.now(UTC),
                    source_tier=SourceTier.RESEARCH,
                    raw_text=raw_text,
                    content_hash=hashlib.sha256(raw_text.encode()).hexdigest(),
                )
                session.add(source)
                source_rows.append(source)
            await session.flush()
            snapshot = ArticleSnapshot(
                title=f"审核 API {version_no}",
                summary="摘要",
                markdown_body=body,
                disclosure="",
                image_hashes=(),
                source_snapshot_hashes=tuple(
                    source.content_hash for source in source_rows
                ),
            )
            version_snapshot_hash = compute_snapshot_hash(snapshot)
            version = ArticleVersion(
                article_id=article.id,
                version_no=version_no,
                parent_version_id=None,
                title=f"审核 API {version_no}",
                summary="摘要",
                markdown_body=body,
                rendered_html="",
                disclosure="",
                snapshot_hash=version_snapshot_hash,
                render_hash=compute_render_hash("", "t04-unrendered"),
                renderer_version="t04-unrendered",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="review-api-test",
            )
            session.add(version)
            await session.flush()
            for index, source in enumerate(source_rows, start=1):
                session.add(
                    ArticleVersionSource(
                        article_id=article.id,
                        article_version_id=version.id,
                        source_document_id=source.id,
                        ordinal=index,
                    )
                )
            report = QualityReport(
                article_id=article.id,
                article_version_id=version.id,
                run_no=run_no,
                snapshot_hash=report_snapshot_hash or version_snapshot_hash,
                status=status,
                rule_version="qa-v1",
                summary=status.value,
                started_at=datetime.now(UTC),
                completed_at=(
                    datetime.now(UTC)
                    if status is not QualityReportStatus.RUNNING
                    else None
                ),
                model_metadata={},
            )
            session.add(report)
            await session.flush()
            warning_ids = []
            for index in range(warning_count):
                finding = QualityFinding(
                    article_id=article.id,
                    quality_report_id=report.id,
                    claim_id=None,
                    claim_evidence_id=None,
                    location={"paragraph": index + 1},
                    details={},
                    category=f"warning-{index}",
                    severity=QualitySeverity.WARNING,
                    message="需要人工确认",
                    recommended_action="确认",
                )
                session.add(finding)
                await session.flush()
                warning_ids.append(finding.id)
            article.current_version_id = version.id
            await session.flush()
        return ReviewDataSet(
            article_id=article.id,
            version_id=version.id,
            report_id=report.id,
            warning_ids=warning_ids,
        )


@pytest_asyncio.fixture
async def review_api_environment(migrated_database: str):
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    file_service = StoredFileService(
        repository=SqlAlchemyStoredFileRepository(session_factory),
        storage=MemoryObjectStorage(),
        max_upload_bytes=2 * 1024 * 1024,
    )
    review_service = ReviewService(session_factory=session_factory)
    services = ApplicationServices(
        session_factory=session_factory,
        file_service=file_service,
        render_service=ArticleRenderService(session_factory=session_factory),
        qa_service=ArticleQAService(
            session_factory=session_factory,
            provider=FakeModelProvider(),
            job_type=f"review-api-qa-{uuid4()}",
        ),
        review_service=review_service,
        revision_service=RevisionService(session_factory=session_factory),
        publication_eligibility_service=PublicationEligibilityService(
            session_factory=session_factory
        ),
    )
    settings = Settings(
        _env_file=None,
        environment="test",
        reviewer_api_token=TEST_TOKEN,
        reviewer_identity=TEST_IDENTITY,
    )
    app = create_app(
        settings=settings,
        health_service=StubHealthService(),
        application_services=services,
    )
    transport = httpx.ASGITransport(app=app)
    headers = {"Authorization": f"Bearer {TEST_TOKEN}"}
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers=headers,
        ) as client:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as anonymous_client:
                yield (
                    client,
                    anonymous_client,
                    session_factory,
                    review_service,
                )
    finally:
        await engine.dispose()


def _review_request(
    dataset: ReviewDataSet,
    *,
    decision: ReviewDecision = ReviewDecision.APPROVED,
    reason: str = "审核完成",
    acknowledged: list[UUID] | None = None,
) -> dict[str, object]:
    return {
        "decision": decision.value,
        "reason": reason,
        "quality_report_id": str(dataset.report_id),
        "acknowledged_finding_ids": [
            str(item) for item in (acknowledged or [])
        ],
    }


async def test_qa_and_review_routes_require_bearer_token(
    review_api_environment,
) -> None:
    _, anonymous, session_factory, _ = review_api_environment
    dataset = await _create_review_data(session_factory)
    urls = [
        (
            "post",
            f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/qa-jobs",
            {"snapshot_hash": "a" * 64, "max_attempts": 1},
        ),
        (
            "get",
            f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/qa-jobs/{uuid4()}",
            None,
        ),
        (
            "get",
            f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/qa-reports",
            None,
        ),
        (
            "post",
            f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
            _review_request(dataset),
        ),
        (
            "get",
            f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
            None,
        ),
    ]

    for method, url, body in urls:
        response = await anonymous.request(method, url, json=body)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"

    wrong_token = await anonymous.get(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert wrong_token.status_code == 401


async def test_wrong_token_is_not_logged(
    review_api_environment,
    caplog,
) -> None:
    _, anonymous, _, _ = review_api_environment
    secret = "wrong-reviewer-token-that-must-not-be-logged"
    response = await anonymous.get(
        f"/api/articles/{uuid4()}/versions/{uuid4()}/qa-reports",
        headers={"Authorization": f"Bearer {secret}"},
    )

    assert response.status_code == 401
    assert secret not in caplog.text
    assert TEST_TOKEN not in caplog.text


async def test_passed_report_can_be_approved(review_api_environment) -> None:
    client, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(session_factory)

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
        json=_review_request(dataset),
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["decision"] == "approved"
    assert payload["audit_status"] == "approved"
    assert payload["reviewer"] == TEST_IDENTITY
    assert payload["created"] is True
    async with session_factory() as session:
        version = await session.get(ArticleVersion, dataset.version_id)
        review = await session.get(Review, UUID(payload["review_id"]))
    assert version is not None and version.audit_status is AuditStatus.APPROVED
    assert review is not None and review.quality_report_id == dataset.report_id


async def test_conditional_report_requires_all_warning_findings(
    review_api_environment,
) -> None:
    client, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(
        session_factory,
        status=QualityReportStatus.CONDITIONAL,
        warning_count=2,
    )

    incomplete = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
        json=_review_request(dataset, acknowledged=[dataset.warning_ids[0]]),
    )
    assert incomplete.status_code == 422

    approved = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
        json=_review_request(dataset, acknowledged=list(dataset.warning_ids)),
    )
    assert approved.status_code == 201
    assert approved.json()["audit_status"] == "approved"


async def test_conditional_review_rejects_finding_from_other_report(
    review_api_environment,
) -> None:
    client, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(
        session_factory,
        status=QualityReportStatus.CONDITIONAL,
        warning_count=1,
    )
    other = await _create_review_data(
        session_factory,
        status=QualityReportStatus.CONDITIONAL,
        warning_count=1,
    )

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
        json=_review_request(
            dataset,
            acknowledged=[*dataset.warning_ids, *other.warning_ids],
        ),
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "report_status",
    [
        QualityReportStatus.FAILED,
        QualityReportStatus.BLOCKED,
        QualityReportStatus.RUNNING,
    ],
)
async def test_non_approvable_qa_status_is_rejected(
    review_api_environment,
    report_status: QualityReportStatus,
) -> None:
    client, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(session_factory, status=report_status)

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
        json=_review_request(dataset),
    )

    assert response.status_code == 409


async def test_review_rejects_snapshot_mismatch(
    review_api_environment,
) -> None:
    client, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(
        session_factory,
        report_snapshot_hash="b" * 64,
    )

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
        json=_review_request(dataset),
    )

    assert response.status_code == 409


async def test_review_rejects_non_current_version(
    review_api_environment,
) -> None:
    client, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(session_factory)
    second = await _create_review_data(session_factory)
    async with session_factory() as session:
        async with session.begin():
            article = await session.get(Article, dataset.article_id)
            second_version = await session.get(ArticleVersion, second.version_id)
            assert article is not None and second_version is not None
            assert second_version.article_id != dataset.article_id

            # 创建同文章第二版并设成当前版本。
            first_version = await session.get(ArticleVersion, dataset.version_id)
            assert first_version is not None
            new_version = ArticleVersion(
                article_id=dataset.article_id,
                version_no=2,
                parent_version_id=first_version.id,
                title="第二版",
                summary="摘要",
                markdown_body="第二版正文",
                rendered_html="",
                disclosure="",
                snapshot_hash="c" * 64,
                render_hash=compute_render_hash("", "t04-unrendered"),
                renderer_version="t04-unrendered",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="review-api-test",
            )
            session.add(new_version)
            await session.flush()
            article.current_version_id = new_version.id

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
        json=_review_request(dataset),
    )
    assert response.status_code == 409


async def test_review_rejects_old_qa_report(review_api_environment) -> None:
    client, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(session_factory)
    async with session_factory() as session:
        async with session.begin():
            report = await session.get(QualityReport, dataset.report_id)
            assert report is not None
            newer = QualityReport(
                article_id=report.article_id,
                article_version_id=report.article_version_id,
                run_no=2,
                snapshot_hash=report.snapshot_hash,
                status=QualityReportStatus.PASSED,
                rule_version="qa-v1",
                summary="newer",
                started_at=datetime.now(UTC),
                completed_at=datetime.now(UTC),
                model_metadata={},
            )
            session.add(newer)

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
        json=_review_request(dataset),
    )
    assert response.status_code == 409


async def test_repeated_review_is_idempotent(review_api_environment) -> None:
    client, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(session_factory)
    url = f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews"
    first = await client.post(url, json=_review_request(dataset))
    second = await client.post(url, json=_review_request(dataset))

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["review_id"] == first.json()["review_id"]
    assert second.json()["created"] is False
    async with session_factory() as session:
        count = await session.scalar(
            select(func.count(Review.id)).where(
                Review.article_version_id == dataset.version_id
            )
        )
    assert count == 1


@pytest.mark.parametrize(
    ("decision", "audit_status"),
    [
        (ReviewDecision.RETURNED, AuditStatus.RETURNED),
        (ReviewDecision.REJECTED, AuditStatus.REJECTED),
    ],
)
async def test_returned_and_rejected_reviews_update_audit_status(
    review_api_environment,
    decision: ReviewDecision,
    audit_status: AuditStatus,
) -> None:
    client, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(session_factory)

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
        json=_review_request(dataset, decision=decision, reason="需要修改"),
    )

    assert response.status_code == 201
    async with session_factory() as session:
        version = await session.get(ArticleVersion, dataset.version_id)
    assert version is not None and version.audit_status is audit_status


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("reviewer", "伪造审核人"),
        ("snapshot_hash", "c" * 64),
        ("audit_status", "approved"),
        ("created_at", "2026-12-11T00:00:00Z"),
    ],
)
async def test_client_cannot_control_review_metadata(
    review_api_environment,
    field: str,
    value: str,
) -> None:
    client, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(session_factory)
    payload = _review_request(dataset)
    payload[field] = value

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/reviews",
        json=payload,
    )

    assert response.status_code == 422


async def test_status_update_failure_rolls_back_review(
    review_api_environment,
) -> None:
    _, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(session_factory)
    service = FailingStatusReviewService(session_factory=session_factory)

    with pytest.raises(RuntimeError, match="审核状态更新失败"):
        await service.submit_review(
            dataset.article_id,
            dataset.version_id,
            reviewer=ReviewerIdentity(identity=TEST_IDENTITY),
            request=ReviewDecisionRequest.model_validate(_review_request(dataset)),
        )

    async with session_factory() as session:
        version = await session.get(ArticleVersion, dataset.version_id)
        review_count = await session.scalar(
            select(func.count(Review.id)).where(
                Review.article_version_id == dataset.version_id
            )
        )
    assert version is not None
    assert version.audit_status is AuditStatus.NOT_SUBMITTED
    assert review_count == 0


async def test_validation_failure_leaves_status_unchanged(
    review_api_environment,
) -> None:
    _, _, session_factory, review_service = review_api_environment
    dataset = await _create_review_data(
        session_factory,
        status=QualityReportStatus.CONDITIONAL,
        warning_count=1,
    )

    with pytest.raises(ReviewValidationError, match="完整确认"):
        await review_service.submit_review(
            dataset.article_id,
            dataset.version_id,
            reviewer=ReviewerIdentity(identity=TEST_IDENTITY),
            request=ReviewDecisionRequest.model_validate(_review_request(dataset)),
        )

    async with session_factory() as session:
        version = await session.get(ArticleVersion, dataset.version_id)
        review_count = await session.scalar(
            select(func.count(Review.id)).where(
                Review.article_version_id == dataset.version_id
            )
        )
    assert version is not None
    assert version.audit_status is AuditStatus.NOT_SUBMITTED
    assert review_count == 0


async def test_database_review_insert_failure_rolls_back_status(
    review_api_environment,
) -> None:
    _, _, session_factory, _ = review_api_environment
    dataset = await _create_review_data(
        session_factory,
        status=QualityReportStatus.CONDITIONAL,
        warning_count=1,
    )
    service = BypassValidationReviewService(session_factory=session_factory)

    with pytest.raises(DBAPIError, match="WARNING Finding"):
        await service.submit_review(
            dataset.article_id,
            dataset.version_id,
            reviewer=ReviewerIdentity(identity=TEST_IDENTITY),
            request=ReviewDecisionRequest.model_validate(_review_request(dataset)),
        )

    async with session_factory() as session:
        version = await session.get(ArticleVersion, dataset.version_id)
        review_count = await session.scalar(
            select(func.count(Review.id)).where(
                Review.article_version_id == dataset.version_id
            )
        )
    assert version is not None
    assert version.audit_status is AuditStatus.NOT_SUBMITTED
    assert review_count == 0


async def test_concurrent_duplicate_reviews_are_idempotent(
    review_api_environment,
) -> None:
    _, _, session_factory, review_service = review_api_environment
    dataset = await _create_review_data(session_factory)
    request_model = ReviewDecisionRequest.model_validate(_review_request(dataset))
    reviewer = ReviewerIdentity(identity=TEST_IDENTITY)

    first, second = await asyncio.gather(
        review_service.submit_review(
            dataset.article_id,
            dataset.version_id,
            reviewer=reviewer,
            request=request_model,
        ),
        review_service.submit_review(
            dataset.article_id,
            dataset.version_id,
            reviewer=reviewer,
            request=request_model,
        ),
    )

    assert first.review.id == second.review.id
    assert {first.created, second.created} == {True, False}
    async with session_factory() as session:
        count = await session.scalar(
            select(func.count(Review.id)).where(
                Review.article_version_id == dataset.version_id
            )
        )
    assert count == 1
