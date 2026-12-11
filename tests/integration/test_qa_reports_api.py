import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest_asyncio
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
from wechat_ops.model_providers.fake import FakeBehavior, FakeModelProvider
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import Article, ArticleVersion, ArticleVersionSource
from wechat_ops.models.source import SourceDocument, SourceTier
from wechat_ops.publication.service import PublicationEligibilityService
from wechat_ops.qa.service import ArticleQAService
from wechat_ops.rendering.service import ArticleRenderService
from wechat_ops.review.service import ReviewService
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService
from wechat_ops.versions.service import RevisionService

REVIEWER_TOKEN = "qa-reports-reviewer-token-at-least-32-characters"


class MutableClock:
    def __init__(self) -> None:
        self.value = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += timedelta(seconds=seconds)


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


async def _create_version(
    session_factory,
    *,
    body: str,
    sources: list[tuple[str, SourceTier]],
) -> tuple:
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"宠物行为研究所-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            source_rows: list[SourceDocument] = []
            for index, (raw_text, tier) in enumerate(sources, start=1):
                source = SourceDocument(
                    article_id=article.id,
                    title=f"来源 {index}",
                    publisher="研究机构",
                    source_url=f"https://example.com/source-{index}",
                    canonical_url=f"https://example.com/source-{index}",
                    published_at=datetime(2025, 1, index, tzinfo=UTC),
                    fetched_at=datetime.now(UTC),
                    source_tier=tier,
                    raw_text=raw_text,
                    content_hash=hashlib.sha256(raw_text.encode()).hexdigest(),
                )
                session.add(source)
                source_rows.append(source)
            await session.flush()
            snapshot = ArticleSnapshot(
                title="QA 报告 API",
                summary="质量报告",
                markdown_body=body,
                disclosure="",
                image_hashes=(),
                source_snapshot_hashes=tuple(source.content_hash for source in source_rows),
            )
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                title="QA 报告 API",
                summary="质量报告",
                markdown_body=body,
                rendered_html="",
                disclosure="",
                snapshot_hash=compute_snapshot_hash(snapshot),
                render_hash=compute_render_hash("", "t04-unrendered"),
                renderer_version="t04-unrendered",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="test",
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
        return article.id, version.id


@pytest_asyncio.fixture
async def qa_api_environment(migrated_database: str):
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    storage = MemoryObjectStorage()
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
            job_type=f"qa-reports-{uuid4()}",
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
            reviewer_api_token=REVIEWER_TOKEN,
            reviewer_identity="QA 报告测试审核人",
        ),
        health_service=StubHealthService(),
        application_services=services,
    )
    transport = httpx.ASGITransport(app=app)
    clock = MutableClock()
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers={"Authorization": f"Bearer {REVIEWER_TOKEN}"},
        ) as client:
            yield client, session_factory, clock
    finally:
        await engine.dispose()


async def test_qa_reports_api_returns_real_report_and_findings(
    qa_api_environment,
) -> None:
    client, session_factory, clock = qa_api_environment
    body = "研究显示，60%的猫会踩奶。"
    article_id, version_id = await _create_version(
        session_factory,
        body=body,
        sources=[
            ("研究显示，60%的猫会踩奶。", SourceTier.RESEARCH),
            ("另一项研究记录60%的猫出现踩奶行为。", SourceTier.PROFESSIONAL),
        ],
    )
    service = ArticleQAService(
        session_factory=session_factory,
        provider=FakeModelProvider(
            structured_responses=[
                {
                    "claims": [
                        {
                            "text": body,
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
        ),
        job_type=f"qa-api-{uuid4()}",
        clock=clock,
    )
    await service.enqueue(article_id, version_id)
    claim = await service.claim_next("qa-api-worker")
    assert claim is not None
    await service.execute(claim)

    response = await client.get(f"/api/articles/{article_id}/versions/{version_id}/qa-reports")

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    assert payload[0]["status"] == "passed"
    assert payload[0]["article_id"] == str(article_id)
    assert payload[0]["article_version_id"] == str(version_id)
    assert payload[0]["findings"] == []


async def test_qa_reports_api_keeps_failed_history_and_enforces_version_scope(
    qa_api_environment,
) -> None:
    client, session_factory, clock = qa_api_environment
    body = "猫在柔软表面踩奶。"
    article_id, version_id = await _create_version(
        session_factory,
        body=body,
        sources=[
            ("猫在柔软表面踩奶。", SourceTier.PROFESSIONAL),
            ("观察记录显示猫会在柔软表面踩奶。", SourceTier.RESEARCH),
        ],
    )
    _, other_version_id = await _create_version(
        session_factory,
        body="另一篇文章。",
        sources=[],
    )
    service = ArticleQAService(
        session_factory=session_factory,
        provider=FakeModelProvider(
            behaviors=[FakeBehavior.RETRYABLE_FAILURE, FakeBehavior.SUCCESS],
            structured_responses=[
                {
                    "claims": [
                        {
                            "text": body,
                            "claim_type": "fact",
                            "risk_level": "low",
                        }
                    ]
                },
                {
                    "matches": [
                        {
                            "claim_index": 0,
                            "source_index": 0,
                            "relation": "supports",
                            "evidence_quote": "猫在柔软表面踩奶",
                            "reason": "直接支持",
                        },
                        {
                            "claim_index": 0,
                            "source_index": 1,
                            "relation": "supports",
                            "evidence_quote": "猫会在柔软表面踩奶",
                            "reason": "独立来源支持",
                        },
                    ]
                },
            ],
        ),
        job_type=f"qa-api-{uuid4()}",
        retry_base_seconds=1,
        clock=clock,
    )
    await service.enqueue(article_id, version_id)
    first_claim = await service.claim_next("worker-1")
    assert first_claim is not None
    failed = await service.execute(first_claim)
    assert failed.status.value == "failed"
    clock.advance(2)
    retry_claim = await service.claim_next("worker-2")
    assert retry_claim is not None
    await service.execute(retry_claim)

    response = await client.get(f"/api/articles/{article_id}/versions/{version_id}/qa-reports")
    assert response.status_code == 200
    payload = response.json()
    assert [item["status"] for item in payload] == ["passed", "failed"]
    assert payload[0]["run_no"] == 2
    assert payload[1]["error_message"] is not None

    mismatch = await client.get(
        f"/api/articles/{article_id}/versions/{other_version_id}/qa-reports"
    )
    assert mismatch.status_code == 404
    assert mismatch.json()["detail"] == "文章版本不存在"
