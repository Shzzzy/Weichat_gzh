import asyncio
import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest_asyncio
from sqlalchemy import func, select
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
from wechat_ops.models.job import JobStatus
from wechat_ops.models.quality import QualityReport
from wechat_ops.models.source import SourceDocument, SourceTier
from wechat_ops.publication.service import PublicationEligibilityService
from wechat_ops.qa.service import ArticleQAService
from wechat_ops.qa.worker import QAWorker
from wechat_ops.rendering.service import ArticleRenderService
from wechat_ops.review.service import ReviewService
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService
from wechat_ops.versions.service import RevisionService

REVIEWER_TOKEN = "qa-runtime-reviewer-token-at-least-32-characters"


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


class BlockingStructuredProvider:
    def __init__(
        self,
        delegate: FakeModelProvider,
        *,
        started: asyncio.Event,
        release: asyncio.Event,
    ) -> None:
        self._delegate = delegate
        self._started = started
        self._release = release
        self._blocked_once = False

    async def generate_structured(self, request, output_model):
        if not self._blocked_once:
            self._blocked_once = True
            self._started.set()
            await self._release.wait()
        return await self._delegate.generate_structured(request, output_model)


def _qa_provider() -> FakeModelProvider:
    body = "研究显示，60%的猫会踩奶。"
    return FakeModelProvider(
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
    )


async def _create_version(
    session_factory,
) -> tuple:
    body = "研究显示，60%的猫会踩奶。"
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"宠物行为研究所-{uuid4()}")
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
                    source_url=f"https://example.com/source-{index}",
                    canonical_url=f"https://example.com/source-{index}",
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
                title="QA 运行时 API",
                summary="质量核查",
                markdown_body=body,
                disclosure="",
                image_hashes=(),
                source_snapshot_hashes=tuple(
                    source.content_hash for source in source_rows
                ),
            )
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                title="QA 运行时 API",
                summary="质量核查",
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
        return article.id, version.id, version.snapshot_hash


@pytest_asyncio.fixture
async def runtime_environment(migrated_database: str):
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
        job_type=f"qa-runtime-{uuid4()}",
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
            reviewer_api_token=REVIEWER_TOKEN,
            reviewer_identity="QA 测试审核人",
        ),
        health_service=StubHealthService(),
        application_services=services,
    )
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers={"Authorization": f"Bearer {REVIEWER_TOKEN}"},
        ) as client:
            yield client, session_factory, qa_service
    finally:
        await engine.dispose()


async def test_api_trigger_and_worker_execute_real_qa_flow(
    runtime_environment,
) -> None:
    client, session_factory, qa_service = runtime_environment
    article_id, version_id, snapshot_hash = await _create_version(session_factory)

    response = await client.post(
        f"/api/articles/{article_id}/versions/{version_id}/qa-jobs",
        json={"snapshot_hash": snapshot_hash, "max_attempts": 3},
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["created"] is True
    assert payload["status"] == "queued"
    job_id = payload["job_id"]
    async with session_factory() as session:
        report_count = await session.scalar(
            select(func.count(QualityReport.id)).where(
                QualityReport.article_version_id == version_id
            )
        )
    assert report_count == 0

    worker = QAWorker(qa_service, worker_id="runtime-worker")
    result = await worker.run_once()
    assert result is not None
    assert result.status.value == "passed"

    job_response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/qa-jobs/{job_id}"
    )
    assert job_response.status_code == 200
    assert job_response.json()["status"] == "succeeded"
    assert job_response.json()["report_id"] == str(result.report_id)

    report_response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/qa-reports"
    )
    assert report_response.status_code == 200
    assert report_response.json()[0]["status"] == "passed"

    duplicate = await client.post(
        f"/api/articles/{article_id}/versions/{version_id}/qa-jobs",
        json={"snapshot_hash": snapshot_hash, "max_attempts": 3},
    )
    assert duplicate.status_code == 202
    assert duplicate.json()["job_id"] == job_id
    assert duplicate.json()["created"] is False


async def test_qa_job_trigger_rejects_snapshot_mismatch(
    runtime_environment,
) -> None:
    client, session_factory, _ = runtime_environment
    article_id, version_id, _ = await _create_version(session_factory)

    response = await client.post(
        f"/api/articles/{article_id}/versions/{version_id}/qa-jobs",
        json={"snapshot_hash": "0" * 64, "max_attempts": 1},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "snapshot_hash 与文章版本不匹配"


async def test_duplicate_workers_do_not_execute_same_job_twice(
    runtime_environment,
) -> None:
    client, session_factory, qa_service = runtime_environment
    article_id, version_id, snapshot_hash = await _create_version(session_factory)
    await client.post(
        f"/api/articles/{article_id}/versions/{version_id}/qa-jobs",
        json={"snapshot_hash": snapshot_hash, "max_attempts": 2},
    )
    started = asyncio.Event()
    release = asyncio.Event()
    blocking_service = ArticleQAService(
        session_factory=session_factory,
        provider=BlockingStructuredProvider(
            _qa_provider(),
            started=started,
            release=release,
        ),
        job_type=qa_service.job_type,
    )
    first_worker = QAWorker(blocking_service, worker_id="worker-1")
    second_worker = QAWorker(blocking_service, worker_id="worker-2")

    first_execution = asyncio.create_task(first_worker.run_once())
    await asyncio.wait_for(started.wait(), timeout=2)
    second_result = await second_worker.run_once()
    release.set()
    first_result = await asyncio.wait_for(first_execution, timeout=2)

    assert second_result is None
    assert first_result is not None
    async with session_factory() as session:
        report_count = await session.scalar(
            select(func.count(QualityReport.id)).where(
                QualityReport.article_version_id == version_id
            )
        )
    assert report_count == 1


async def test_running_worker_drains_current_job_and_skips_next_after_stop(
    runtime_environment,
) -> None:
    client, session_factory, qa_service = runtime_environment
    article_id, version_id, snapshot_hash = await _create_version(session_factory)
    first_response = await client.post(
        f"/api/articles/{article_id}/versions/{version_id}/qa-jobs",
        json={"snapshot_hash": snapshot_hash, "max_attempts": 2},
    )
    first_job_id = first_response.json()["job_id"]
    started = asyncio.Event()
    release = asyncio.Event()
    blocking_service = ArticleQAService(
        session_factory=session_factory,
        provider=BlockingStructuredProvider(
            _qa_provider(),
            started=started,
            release=release,
        ),
        job_type=qa_service.job_type,
    )
    worker = QAWorker(
        blocking_service,
        worker_id="draining-worker",
        poll_interval_seconds=0.01,
    )
    stop_event = asyncio.Event()
    worker_task = asyncio.create_task(worker.run_forever(stop_event))
    await asyncio.wait_for(started.wait(), timeout=2)

    stop_event.set()
    article_two, version_two, snapshot_two = await _create_version(session_factory)
    second_response = await client.post(
        f"/api/articles/{article_two}/versions/{version_two}/qa-jobs",
        json={"snapshot_hash": snapshot_two, "max_attempts": 2},
    )
    second_job_id = second_response.json()["job_id"]
    release.set()
    await asyncio.wait_for(worker_task, timeout=2)

    first_job = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/qa-jobs/{first_job_id}"
    )
    second_job = await client.get(
        f"/api/articles/{article_two}/versions/{version_two}/qa-jobs/{second_job_id}"
    )
    reports = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/qa-reports"
    )

    assert first_job.status_code == 200
    assert first_job.json()["status"] == "succeeded"
    assert first_job.json()["report_id"] is not None
    assert reports.status_code == 200
    assert reports.json()[0]["status"] == "passed"
    assert second_job.status_code == 200
    assert second_job.json()["status"] == "queued"
    assert second_job.json()["attempt_count"] == 0


async def test_queued_qa_job_survives_worker_restart(
    migrated_database: str,
) -> None:
    engine_one = create_async_engine(migrated_database)
    session_factory_one = async_sessionmaker(engine_one, expire_on_commit=False)
    service_one = ArticleQAService(
        session_factory=session_factory_one,
        provider=_qa_provider(),
        job_type=f"qa-restart-{uuid4()}",
    )
    article_id, version_id, _ = await _create_version(session_factory_one)
    job = await service_one.enqueue(article_id, version_id)
    worker_id = "worker-before-restart"
    await engine_one.dispose()

    engine_two = create_async_engine(migrated_database)
    session_factory_two = async_sessionmaker(engine_two, expire_on_commit=False)
    try:
        service_two = ArticleQAService(
            session_factory=session_factory_two,
            provider=_qa_provider(),
            job_type=service_one.job_type,
        )
        result = await QAWorker(service_two, worker_id=worker_id).run_once()
        assert result is not None
        assert result.job_id == job.id
        async with session_factory_two() as session:
            stored_job = await session.get(type(job), job.id)
        assert stored_job is not None
        assert stored_job.status is JobStatus.SUCCEEDED
    finally:
        await engine_two.dispose()
