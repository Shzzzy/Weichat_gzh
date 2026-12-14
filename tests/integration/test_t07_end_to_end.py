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
from wechat_ops.models.audit import AuditEvent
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
from wechat_ops.qa.worker import QAWorker
from wechat_ops.rendering.service import ArticleRenderService
from wechat_ops.review.service import ReviewService
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService
from wechat_ops.versions.service import RevisionService

TEST_TOKEN = "t07-end-to-end-reviewer-token-at-least-32-characters"
TEST_IDENTITY = "T07 端到端审核人"
ARTICLE_BODY = "研究显示，60%的猫会踩奶。"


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


def _qa_provider() -> FakeModelProvider:
    responses: list[dict[str, object]] = []
    for _ in range(2):
        responses.extend(
            [
                {
                    "claims": [
                        {
                            "text": ARTICLE_BODY,
                            "claim_type": "numeric",
                            "risk_level": "high",
                        }
                    ]
                },
                {
                    "matches": [
                        {
                            "claim_index": 0,
                            "source_index": 0,
                            "relation": "supports",
                            "evidence_quote": "60%的猫会踩奶",
                            "reason": "数字和主体一致",
                        },
                        {
                            "claim_index": 0,
                            "source_index": 1,
                            "relation": "supports",
                            "evidence_quote": "60%的猫出现踩奶行为",
                            "reason": "独立来源一致",
                        },
                    ]
                },
            ]
        )
    return FakeModelProvider(structured_responses=responses)


async def _create_article_version(
    session_factory,
    *,
    title: str = "T07 端到端文章",
) -> tuple:
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"T07 端到端账号-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            source_rows: list[SourceDocument] = []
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
                    source_url=f"https://example.com/t07-e2e-{index}",
                    canonical_url=f"https://example.com/t07-e2e-{index}",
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
                title=title,
                summary="端到端验收摘要",
                markdown_body=ARTICLE_BODY,
                disclosure="本文用于端到端验收。",
                image_hashes=(),
                source_snapshot_hashes=tuple(
                    source.content_hash for source in source_rows
                ),
            )
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                title=title,
                summary="端到端验收摘要",
                markdown_body=ARTICLE_BODY,
                rendered_html="",
                disclosure="本文用于端到端验收。",
                snapshot_hash=compute_snapshot_hash(snapshot),
                render_hash=compute_render_hash("", "t04-unrendered"),
                renderer_version="t04-unrendered",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="t07-e2e",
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
            article.current_version_id = version.id
            await session.flush()
        return article.id, version.id, version.snapshot_hash


@pytest_asyncio.fixture
async def t07_e2e_environment(migrated_database: str):
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    file_service = StoredFileService(
        repository=SqlAlchemyStoredFileRepository(session_factory),
        storage=MemoryObjectStorage(),
        max_upload_bytes=2 * 1024 * 1024,
    )
    qa_service = ArticleQAService(
        session_factory=session_factory,
        provider=_qa_provider(),
        job_type=f"t07-e2e-qa-{uuid4()}",
    )
    services = ApplicationServices(
        session_factory=session_factory,
        file_service=file_service,
        render_service=ArticleRenderService(session_factory=session_factory),
        qa_service=qa_service,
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
            reviewer_identity=TEST_IDENTITY,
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
                async with httpx.AsyncClient(
                    transport=transport,
                    base_url="http://test",
                    headers={"Authorization": "Bearer wrong-token"},
                ) as wrong_token:
                    yield (
                        client,
                        anonymous,
                        wrong_token,
                        session_factory,
                        qa_service,
                    )
    finally:
        await engine.dispose()


async def _run_qa_and_submit_review(
    client,
    session_factory,
    qa_service: ArticleQAService,
    *,
    article_id,
    version_id,
    snapshot_hash: str,
) -> tuple:
    qa_response = await client.post(
        f"/api/articles/{article_id}/versions/{version_id}/qa-jobs",
        json={"snapshot_hash": snapshot_hash, "max_attempts": 3},
    )
    assert qa_response.status_code == 202
    job_id = qa_response.json()["job_id"]

    result = await QAWorker(qa_service, worker_id=f"e2e-worker-{uuid4()}").run_once()
    assert result is not None
    assert result.job_id == UUID(job_id)

    reports_response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/qa-reports"
    )
    assert reports_response.status_code == 200
    reports = reports_response.json()
    assert reports
    report = reports[0]
    assert report["snapshot_hash"] == snapshot_hash

    review_response = await client.post(
        f"/api/articles/{article_id}/versions/{version_id}/reviews",
        json={
            "decision": "approved",
            "reason": "端到端审核通过",
            "quality_report_id": report["id"],
            "acknowledged_finding_ids": [],
        },
    )
    assert review_response.status_code == 201
    return report, review_response.json()


async def test_scenario_a_qa_review_and_publication_gate(
    t07_e2e_environment,
) -> None:
    client, _, _, session_factory, qa_service = t07_e2e_environment
    article_id, version_id, snapshot_hash = await _create_article_version(
        session_factory
    )
    report, review = await _run_qa_and_submit_review(
        client,
        session_factory,
        qa_service,
        article_id=article_id,
        version_id=version_id,
        snapshot_hash=snapshot_hash,
    )

    history = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/reviews"
    )
    assert history.status_code == 200
    assert history.json()["audit_status"] == "approved"
    assert history.json()["reviews"][0]["review_id"] == review["review_id"]
    assert history.json()["reviews"][0]["quality_report_id"] == report["id"]

    async with session_factory() as session:
        version = await session.get(ArticleVersion, version_id)
        audit_event = await session.scalar(
            select(AuditEvent).where(
                AuditEvent.entity_type == "article_version",
                AuditEvent.entity_id == version_id,
                AuditEvent.action == "review.approved",
            )
        )
    assert version is not None
    assert version.audit_status is AuditStatus.APPROVED
    assert audit_event is not None
    assert audit_event.details["review_id"] == review["review_id"]
    assert audit_event.details["quality_report_id"] == report["id"]
    assert audit_event.details["snapshot_hash"] == snapshot_hash

    eligibility = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}"
        "/publication-eligibility"
    )
    assert eligibility.status_code == 200
    assert eligibility.json()["eligible"] is True
    assert eligibility.json()["latest_quality_report_id"] == report["id"]
    assert eligibility.json()["matched_review_id"] == review["review_id"]

    async with session_factory() as session:
        async with session.begin():
            version = await session.get(ArticleVersion, version_id)
            assert version is not None
            version.publication_status = PublicationStatus.SCHEDULED
    async with session_factory() as session:
        async with session.begin():
            version = await session.get(ArticleVersion, version_id)
            assert version is not None
            version.publication_status = PublicationStatus.PUBLISHING
    async with session_factory() as session:
        status = await session.scalar(
            select(ArticleVersion.publication_status).where(
                ArticleVersion.id == version_id
            )
        )
    assert status is PublicationStatus.PUBLISHING


async def test_scenario_b_conditional_review_requires_every_warning(
    t07_e2e_environment,
) -> None:
    client, _, _, session_factory, _ = t07_e2e_environment
    article_id, version_id, snapshot_hash = await _create_article_version(
        session_factory,
        title="条件审核端到端",
    )
    async with session_factory() as session:
        async with session.begin():
            report = QualityReport(
                article_id=article_id,
                article_version_id=version_id,
                run_no=1,
                snapshot_hash=snapshot_hash,
                status=QualityReportStatus.CONDITIONAL,
                rule_version="qa-v1",
                summary="条件通过",
                started_at=datetime.now(UTC),
                completed_at=datetime.now(UTC),
                model_metadata={},
            )
            session.add(report)
            await session.flush()
            warning_ids = []
            for index in range(2):
                warning = QualityFinding(
                    article_id=article_id,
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
                session.add(warning)
                await session.flush()
                warning_ids.append(str(warning.id))

    incomplete = await client.post(
        f"/api/articles/{article_id}/versions/{version_id}/reviews",
        json={
            "decision": "approved",
            "reason": "少确认一个警告",
            "quality_report_id": str(report.id),
            "acknowledged_finding_ids": warning_ids[:1],
        },
    )
    assert incomplete.status_code == 422
    assert "WARNING Finding" in incomplete.json()["detail"]

    with pytest.raises(
        DBAPIError,
        match="approved conditional review must acknowledge every WARNING Finding",
    ):
        async with session_factory() as session:
            async with session.begin():
                session.add(
                    Review(
                        article_id=article_id,
                        article_version_id=version_id,
                        snapshot_hash=snapshot_hash,
                        quality_report_id=report.id,
                        decision=ReviewDecision.APPROVED,
                        reviewer="直接 SQL 审核人",
                        reason="直接 SQL 漏确认",
                        acknowledged_finding_ids=warning_ids[:1],
                    )
                )

    with pytest.raises(DBAPIError):
        async with session_factory() as session:
            async with session.begin():
                version = await session.get(ArticleVersion, version_id)
                assert version is not None
                version.publication_status = PublicationStatus.SCHEDULED

    approved = await client.post(
        f"/api/articles/{article_id}/versions/{version_id}/reviews",
        json={
            "decision": "approved",
            "reason": "完整确认全部警告",
            "quality_report_id": str(report.id),
            "acknowledged_finding_ids": warning_ids,
        },
    )
    assert approved.status_code == 201
    assert approved.json()["acknowledged_finding_ids"] == warning_ids

    eligibility = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}"
        "/publication-eligibility"
    )
    assert eligibility.status_code == 200
    assert eligibility.json()["eligible"] is True


async def test_scenario_c_new_failed_qa_invalidates_previous_review(
    t07_e2e_environment,
) -> None:
    client, _, _, session_factory, qa_service = t07_e2e_environment
    article_id, version_id, snapshot_hash = await _create_article_version(
        session_factory,
        title="最新 QA 失效旧审核",
    )
    report, review = await _run_qa_and_submit_review(
        client,
        session_factory,
        qa_service,
        article_id=article_id,
        version_id=version_id,
        snapshot_hash=snapshot_hash,
    )
    async with session_factory() as session:
        async with session.begin():
            session.add(
                QualityReport(
                    article_id=article_id,
                    article_version_id=version_id,
                    run_no=2,
                    snapshot_hash=snapshot_hash,
                    status=QualityReportStatus.FAILED,
                    rule_version="qa-v1",
                    summary="后续 QA 失败",
                    started_at=datetime.now(UTC),
                    completed_at=datetime.now(UTC),
                    model_metadata={},
                )
            )

    eligibility = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}"
        "/publication-eligibility"
    )
    assert eligibility.status_code == 200
    payload = eligibility.json()
    assert payload["eligible"] is False
    assert payload["latest_quality_report_run_no"] == 2
    assert payload["latest_quality_report_status"] == "failed"
    assert payload["matched_review_id"] == review["review_id"]
    assert "qa_not_passed" in payload["blockers"]
    assert "review_qa_mismatch" in payload["blockers"]

    with pytest.raises(DBAPIError):
        async with session_factory() as session:
            async with session.begin():
                version = await session.get(ArticleVersion, version_id)
                assert version is not None
                version.publication_status = PublicationStatus.SCHEDULED

    async with session_factory() as session:
        old_report = await session.get(QualityReport, report["id"])
        old_review = await session.get(Review, review["review_id"])
        status = await session.scalar(
            select(ArticleVersion.publication_status).where(
                ArticleVersion.id == version_id
            )
        )
    assert old_report is not None
    assert old_report.status is QualityReportStatus.PASSED
    assert old_review is not None
    assert old_review.decision is ReviewDecision.APPROVED
    assert status is PublicationStatus.NOT_ENTERED


async def test_scenario_d_revision_requalification_full_chain(
    t07_e2e_environment,
) -> None:
    client, _, _, session_factory, qa_service = t07_e2e_environment
    article_id, old_version_id, old_snapshot_hash = await _create_article_version(
        session_factory,
        title="修订前标题",
    )
    old_report, old_review = await _run_qa_and_submit_review(
        client,
        session_factory,
        qa_service,
        article_id=article_id,
        version_id=old_version_id,
        snapshot_hash=old_snapshot_hash,
    )

    revision = await client.post(
        f"/api/articles/{article_id}/versions/{old_version_id}/revisions",
        json={
            "expected_snapshot_hash": old_snapshot_hash,
            "title": "修订后标题",
        },
    )
    assert revision.status_code == 201
    new_version_id = revision.json()["new_version_id"]
    new_version_uuid = UUID(new_version_id)
    new_snapshot_hash = revision.json()["snapshot_hash"]
    assert new_version_id != old_version_id
    assert new_snapshot_hash != old_snapshot_hash

    async with session_factory() as session:
        article = await session.get(Article, article_id)
        new_version = await session.get(ArticleVersion, new_version_uuid)
        old_report_count = await session.scalar(
            select(func.count(QualityReport.id)).where(
                QualityReport.article_version_id == old_version_id
            )
        )
        old_review_count = await session.scalar(
            select(func.count(Review.id)).where(
                Review.article_version_id == old_version_id
            )
        )
        new_report_count = await session.scalar(
            select(func.count(QualityReport.id)).where(
                QualityReport.article_version_id == new_version_uuid
            )
        )
        new_review_count = await session.scalar(
            select(func.count(Review.id)).where(
                Review.article_version_id == new_version_uuid
            )
        )
    assert article is not None and article.current_version_id == new_version_uuid
    assert new_version is not None
    assert new_version.audit_status is AuditStatus.NOT_SUBMITTED
    assert new_version.publication_status is PublicationStatus.NOT_ENTERED
    assert old_report_count == 1
    assert old_review_count == 1
    assert new_report_count == 0
    assert new_review_count == 0

    old_eligibility = await client.get(
        f"/api/articles/{article_id}/versions/{old_version_id}"
        "/publication-eligibility"
    )
    assert old_eligibility.status_code == 200
    assert old_eligibility.json()["eligible"] is False
    assert "version_not_current" in old_eligibility.json()["blockers"]

    new_eligibility = await client.get(
        f"/api/articles/{article_id}/versions/{new_version_id}"
        "/publication-eligibility"
    )
    assert new_eligibility.status_code == 200
    assert new_eligibility.json()["eligible"] is False
    assert "qa_report_missing" in new_eligibility.json()["blockers"]
    assert "review_missing" in new_eligibility.json()["blockers"]

    new_report, new_review = await _run_qa_and_submit_review(
        client,
        session_factory,
        qa_service,
        article_id=article_id,
        version_id=new_version_id,
        snapshot_hash=new_snapshot_hash,
    )
    requalified = await client.get(
        f"/api/articles/{article_id}/versions/{new_version_id}"
        "/publication-eligibility"
    )
    assert requalified.status_code == 200
    assert requalified.json()["eligible"] is True
    assert requalified.json()["latest_quality_report_id"] == new_report["id"]
    assert requalified.json()["matched_review_id"] == new_review["review_id"]

    async with session_factory() as session:
        preserved_old_report = await session.get(QualityReport, old_report["id"])
        preserved_old_review = await session.get(Review, old_review["review_id"])
    assert preserved_old_report is not None
    assert preserved_old_review is not None


async def test_scenario_e_authentication_matrix(
    t07_e2e_environment,
) -> None:
    client, anonymous, wrong_token, session_factory, _ = t07_e2e_environment
    article_id, version_id, snapshot_hash = await _create_article_version(
        session_factory,
        title="认证矩阵",
    )
    requests = [
        (
            "post",
            f"/api/articles/{article_id}/versions/{version_id}/qa-jobs",
            {"snapshot_hash": snapshot_hash, "max_attempts": 1},
        ),
        (
            "post",
            f"/api/articles/{article_id}/versions/{version_id}/reviews",
            {
                "decision": "approved",
                "reason": "",
                "quality_report_id": str(uuid4()),
                "acknowledged_finding_ids": [],
            },
        ),
        (
            "get",
            f"/api/articles/{article_id}/versions/{version_id}"
            "/publication-eligibility",
            None,
        ),
    ]
    for method, url, payload in requests:
        for attempt_client in (anonymous, wrong_token):
            if method == "get":
                response = await attempt_client.get(url)
            else:
                response = await attempt_client.post(url, json=payload)
            assert response.status_code == 401

    authorized = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}"
        "/publication-eligibility"
    )
    assert authorized.status_code == 200
