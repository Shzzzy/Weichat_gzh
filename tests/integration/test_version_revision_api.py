import asyncio
import hashlib
import io
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from PIL import Image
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
from wechat_ops.models.article import (
    Article,
    ArticleAsset,
    ArticleVersion,
    ArticleVersionSource,
    AssetSourceType,
    AssetType,
)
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
from wechat_ops.review.service import ReviewService
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService
from wechat_ops.versions.service import RevisionService

TEST_TOKEN = "revision-reviewer-token-at-least-32-characters"
TEST_IDENTITY = "版本修订审核人"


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


class FailingCurrentVersionService(RevisionService):
    async def _update_current_version(self, session, article, version) -> None:
        raise RuntimeError("模拟 current_version_id 更新失败")


class RevisionDataSet:
    def __init__(
        self,
        *,
        article_id,
        version_id,
        snapshot_hash,
        cover_file_id,
        inline_file_id,
        source_ids,
        source_content_hashes,
        cover_sha256,
        inline_sha256,
        old_render_hash,
    ) -> None:
        self.article_id = article_id
        self.version_id = version_id
        self.snapshot_hash = snapshot_hash
        self.cover_file_id = cover_file_id
        self.inline_file_id = inline_file_id
        self.source_ids = source_ids
        self.source_content_hashes = source_content_hashes
        self.cover_sha256 = cover_sha256
        self.inline_sha256 = inline_sha256
        self.old_render_hash = old_render_hash


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (24, 16), color).save(buffer, format="PNG")
    return buffer.getvalue()


async def _create_revision_data(
    session_factory,
    file_service: StoredFileService,
) -> RevisionDataSet:
    cover = await file_service.upload(
        content=_png_bytes((30, 120, 80)),
        original_name="revision-cover.png",
        declared_mime_type="image/png",
    )
    inline = await file_service.upload(
        content=_png_bytes((140, 80, 30)),
        original_name="revision-inline.png",
        declared_mime_type="image/png",
    )
    body = (
        "## 行为观察\n\n研究显示，约60%的猫会踩奶。\n\n"
        f"![配图](asset:{inline.id})"
    )
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"版本修订账号-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            source_rows = []
            for index, raw_text in enumerate(
                (
                    "研究记录显示，约60%的猫会踩奶。",
                    "另一项观察也记录约60%的猫出现踩奶行为。",
                ),
                start=1,
            ):
                source = SourceDocument(
                    article_id=article.id,
                    title=f"来源 {index}",
                    publisher="研究机构",
                    source_url=f"https://example.com/revision-{index}",
                    canonical_url=f"https://example.com/revision-{index}",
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
                title="猫为什么踩奶",
                summary="行为科普",
                markdown_body=body,
                disclosure="本文不含商业推广。",
                image_hashes=(cover.sha256, inline.sha256),
                source_snapshot_hashes=tuple(
                    source.content_hash for source in source_rows
                ),
            )
            rendered_html = "<!doctype html><html><body><p>旧版本预览</p></body></html>"
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                parent_version_id=None,
                title="猫为什么踩奶",
                summary="行为科普",
                markdown_body=body,
                rendered_html=rendered_html,
                disclosure="本文不含商业推广。",
                snapshot_hash=compute_snapshot_hash(snapshot),
                render_hash=compute_render_hash(rendered_html, "wechat-renderer-v1"),
                renderer_version="wechat-renderer-v1",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="revision-test",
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
                        prompt="封面",
                        license_note="测试",
                        width=24,
                        height=16,
                        cost_amount=Decimal("0"),
                        currency="CNY",
                    ),
                    ArticleAsset(
                        article_version_id=version.id,
                        stored_file_id=inline.id,
                        asset_type=AssetType.INLINE,
                        source_type=AssetSourceType.AI_GENERATED,
                        prompt="正文图",
                        license_note="测试",
                        width=24,
                        height=16,
                        cost_amount=Decimal("0"),
                        currency="CNY",
                    ),
                ]
            )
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
        return RevisionDataSet(
            article_id=article.id,
            version_id=version.id,
            snapshot_hash=version.snapshot_hash,
            cover_file_id=cover.id,
            inline_file_id=inline.id,
            source_ids=tuple(source.id for source in source_rows),
            source_content_hashes=tuple(
                source.content_hash for source in source_rows
            ),
            cover_sha256=cover.sha256,
            inline_sha256=inline.sha256,
            old_render_hash=version.render_hash,
        )


@pytest_asyncio.fixture
async def revision_api_environment(migrated_database: str):
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    file_service = StoredFileService(
        repository=SqlAlchemyStoredFileRepository(session_factory),
        storage=MemoryObjectStorage(),
        max_upload_bytes=2 * 1024 * 1024,
    )
    revision_service = RevisionService(session_factory=session_factory)
    services = ApplicationServices(
        session_factory=session_factory,
        file_service=file_service,
        render_service=ArticleRenderService(session_factory=session_factory),
        qa_service=ArticleQAService(
            session_factory=session_factory,
            provider=FakeModelProvider(),
            job_type=f"revision-qa-{uuid4()}",
        ),
        review_service=ReviewService(session_factory=session_factory),
        revision_service=revision_service,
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
                yield (
                    client,
                    anonymous,
                    session_factory,
                    file_service,
                    revision_service,
                )
    finally:
        await engine.dispose()


async def _approve_old_version(
    session_factory,
    dataset: RevisionDataSet,
) -> str:
    async with session_factory() as session:
        async with session.begin():
            version = await session.get(ArticleVersion, dataset.version_id)
            assert version is not None
            report = QualityReport(
                article_id=dataset.article_id,
                article_version_id=dataset.version_id,
                run_no=1,
                snapshot_hash=dataset.snapshot_hash,
                status=QualityReportStatus.PASSED,
                rule_version="qa-v1",
                summary="通过",
                started_at=datetime.now(UTC),
                completed_at=datetime.now(UTC),
                model_metadata={},
            )
            session.add(report)
            await session.flush()
            finding = QualityFinding(
                article_id=dataset.article_id,
                quality_report_id=report.id,
                claim_id=None,
                claim_evidence_id=None,
                location={"paragraph": 1},
                details={},
                category="manual-note",
                severity=QualitySeverity.INFO,
                message="保留旧审核关联",
                recommended_action="无需处理",
            )
            session.add(finding)
            await session.flush()
            session.add(
                Review(
                    article_id=dataset.article_id,
                    article_version_id=dataset.version_id,
                    snapshot_hash=dataset.snapshot_hash,
                    quality_report_id=report.id,
                    decision=ReviewDecision.APPROVED,
                    reviewer="旧审核人",
                    reason="旧版本通过",
                    acknowledged_finding_ids=[],
                )
            )
            await session.flush()
            version.audit_status = AuditStatus.PENDING_REVIEW
            await session.flush()
            version.audit_status = AuditStatus.APPROVED
            return str(finding.id)


async def test_revision_requires_authentication(revision_api_environment) -> None:
    _, anonymous, session_factory, file_service, _ = revision_api_environment
    dataset = await _create_revision_data(session_factory, file_service)

    response = await anonymous.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/revisions",
        json={
            "expected_snapshot_hash": dataset.snapshot_hash,
            "title": "新标题",
        },
    )

    assert response.status_code == 401


async def test_title_only_revision_preserves_all_other_content(
    revision_api_environment,
) -> None:
    client, _, session_factory, file_service, _ = revision_api_environment
    dataset = await _create_revision_data(session_factory, file_service)
    await _approve_old_version(session_factory, dataset)

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/revisions",
        json={
            "expected_snapshot_hash": dataset.snapshot_hash,
            "title": "猫为什么喜欢踩奶",
        },
    )

    assert response.status_code == 201
    payload = response.json()
    async with session_factory() as session:
        old_version = await session.get(ArticleVersion, dataset.version_id)
        new_version = await session.get(ArticleVersion, payload["new_version_id"])
        article = await session.get(Article, dataset.article_id)
        new_assets = (
            await session.execute(
                select(ArticleAsset).where(
                    ArticleAsset.article_version_id == payload["new_version_id"]
                )
            )
        ).scalars().all()
        new_sources = (
            await session.execute(
                select(ArticleVersionSource)
                .where(
                    ArticleVersionSource.article_version_id
                    == payload["new_version_id"]
                )
                .order_by(ArticleVersionSource.ordinal)
            )
        ).scalars().all()
    assert old_version is not None and new_version is not None and article is not None
    assert new_version.version_no == 2
    assert new_version.parent_version_id == old_version.id
    assert new_version.title == "猫为什么喜欢踩奶"
    assert new_version.summary == old_version.summary
    assert new_version.markdown_body == old_version.markdown_body
    assert new_version.disclosure == old_version.disclosure
    assert new_version.rendered_html == ""
    assert new_version.render_hash != old_version.render_hash
    assert new_version.production_status is ProductionStatus.GENERATED
    assert new_version.audit_status is AuditStatus.NOT_SUBMITTED
    assert new_version.publication_status is PublicationStatus.NOT_ENTERED
    assert article.current_version_id == new_version.id
    assert old_version.snapshot_hash == dataset.snapshot_hash
    assert old_version.render_hash == dataset.old_render_hash
    assert old_version.audit_status is AuditStatus.APPROVED
    expected_snapshot = ArticleSnapshot(
        title="猫为什么喜欢踩奶",
        summary=old_version.summary,
        markdown_body=old_version.markdown_body,
        disclosure=old_version.disclosure,
        image_hashes=tuple(
            sorted((dataset.cover_sha256, dataset.inline_sha256))
        ),
        source_snapshot_hashes=dataset.source_content_hashes,
    )
    assert new_version.snapshot_hash == compute_snapshot_hash(expected_snapshot)
    assert payload["snapshot_hash"] == new_version.snapshot_hash
    assert {asset.stored_file_id for asset in new_assets} == {
        dataset.cover_file_id,
        dataset.inline_file_id,
    }
    assert [source.source_document_id for source in new_sources] == list(
        dataset.source_ids
    )
    assert [source.ordinal for source in new_sources] == [1, 2]
    for asset in new_assets:
        stored_file, content = await file_service.read(asset.stored_file_id)
        assert stored_file.sha256
        assert content.startswith(b"\x89PNG")


async def test_body_only_revision_preserves_images_and_sources(
    revision_api_environment,
) -> None:
    client, _, session_factory, file_service, _ = revision_api_environment
    dataset = await _create_revision_data(session_factory, file_service)

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/revisions",
        json={
            "expected_snapshot_hash": dataset.snapshot_hash,
            "markdown_body": "## 新正文\n\n更新后的正文。",
        },
    )

    assert response.status_code == 201
    new_version_id = response.json()["new_version_id"]
    async with session_factory() as session:
        assets = (
            await session.execute(
                select(ArticleAsset).where(
                    ArticleAsset.article_version_id == new_version_id
                )
            )
        ).scalars().all()
        sources = (
            await session.execute(
                select(ArticleVersionSource)
                .where(ArticleVersionSource.article_version_id == new_version_id)
                .order_by(ArticleVersionSource.ordinal)
            )
        ).scalars().all()
    assert len(assets) == 2
    assert [source.source_document_id for source in sources] == list(dataset.source_ids)


async def test_old_review_and_quality_report_remain_unchanged(
    revision_api_environment,
) -> None:
    client, _, session_factory, file_service, _ = revision_api_environment
    dataset = await _create_revision_data(session_factory, file_service)
    old_finding_id = await _approve_old_version(session_factory, dataset)

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/revisions",
        json={
            "expected_snapshot_hash": dataset.snapshot_hash,
            "summary": "更新摘要",
        },
    )
    assert response.status_code == 201
    new_version_id = response.json()["new_version_id"]
    async with session_factory() as session:
        old_review = await session.scalar(
            select(Review).where(Review.article_version_id == dataset.version_id)
        )
        old_report = await session.scalar(
            select(QualityReport).where(
                QualityReport.article_version_id == dataset.version_id
            )
        )
        old_finding = await session.get(QualityFinding, old_finding_id)
        new_review_count = await session.scalar(
            select(func.count(Review.id)).where(
                Review.article_version_id == new_version_id
            )
        )
        new_report_count = await session.scalar(
            select(func.count(QualityReport.id)).where(
                QualityReport.article_version_id == new_version_id
            )
        )
    assert old_review is not None and old_review.decision is ReviewDecision.APPROVED
    assert old_report is not None and old_report.status is QualityReportStatus.PASSED
    assert old_finding is not None
    assert old_finding.quality_report_id == old_report.id
    assert old_finding.severity is QualitySeverity.INFO
    assert old_finding.message == "保留旧审核关联"
    assert new_review_count == 0
    assert new_report_count == 0


async def test_expected_snapshot_conflict_creates_no_version(
    revision_api_environment,
) -> None:
    client, _, session_factory, file_service, _ = revision_api_environment
    dataset = await _create_revision_data(session_factory, file_service)

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/revisions",
        json={
            "expected_snapshot_hash": "f" * 64,
            "title": "冲突标题",
        },
    )

    assert response.status_code == 409
    async with session_factory() as session:
        version_count = await session.scalar(
            select(func.count(ArticleVersion.id)).where(
                ArticleVersion.article_id == dataset.article_id
            )
        )
    assert version_count == 1


async def test_non_current_version_cannot_be_revised(
    revision_api_environment,
) -> None:
    client, _, session_factory, file_service, _ = revision_api_environment
    dataset = await _create_revision_data(session_factory, file_service)
    first = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/revisions",
        json={
            "expected_snapshot_hash": dataset.snapshot_hash,
            "title": "第二版",
        },
    )
    assert first.status_code == 201

    second = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/revisions",
        json={
            "expected_snapshot_hash": dataset.snapshot_hash,
            "title": "再次修订旧版",
        },
    )
    assert second.status_code == 409


async def test_revision_rejects_control_fields(revision_api_environment) -> None:
    client, _, session_factory, file_service, _ = revision_api_environment
    dataset = await _create_revision_data(session_factory, file_service)

    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/revisions",
        json={
            "expected_snapshot_hash": dataset.snapshot_hash,
            "title": "新标题",
            "version_no": 99,
            "snapshot_hash": "d" * 64,
        },
    )

    assert response.status_code == 422


async def test_new_version_cannot_be_published_directly(
    revision_api_environment,
) -> None:
    client, _, session_factory, file_service, _ = revision_api_environment
    dataset = await _create_revision_data(session_factory, file_service)
    response = await client.post(
        f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/revisions",
        json={
            "expected_snapshot_hash": dataset.snapshot_hash,
            "title": "不可直接发布",
        },
    )
    assert response.status_code == 201
    new_version_id = response.json()["new_version_id"]
    with pytest.raises(DBAPIError, match="audit_status=approved"):
        async with session_factory() as session:
            async with session.begin():
                version = await session.get(ArticleVersion, new_version_id)
                assert version is not None
                version.publication_status = PublicationStatus.SCHEDULED


async def test_concurrent_revisions_create_only_one_new_version(
    revision_api_environment,
) -> None:
    client, _, session_factory, file_service, _ = revision_api_environment
    dataset = await _create_revision_data(session_factory, file_service)
    url = f"/api/articles/{dataset.article_id}/versions/{dataset.version_id}/revisions"
    body = {
        "expected_snapshot_hash": dataset.snapshot_hash,
        "title": "并发修订",
    }

    first, second = await asyncio.gather(
        client.post(url, json=body),
        client.post(url, json=body),
    )

    assert sorted([first.status_code, second.status_code]) == [201, 409]
    async with session_factory() as session:
        version_count = await session.scalar(
            select(func.count(ArticleVersion.id)).where(
                ArticleVersion.article_id == dataset.article_id
            )
        )
        article = await session.get(Article, dataset.article_id)
    assert version_count == 2
    assert article is not None
    assert article.current_version_id != dataset.version_id


async def test_current_version_update_failure_rolls_back_new_version(
    revision_api_environment,
) -> None:
    _, _, session_factory, file_service, _ = revision_api_environment
    dataset = await _create_revision_data(session_factory, file_service)
    service = FailingCurrentVersionService(session_factory=session_factory)

    with pytest.raises(RuntimeError, match="current_version_id 更新失败"):
        await service.create_revision(
            dataset.article_id,
            dataset.version_id,
            expected_snapshot_hash=dataset.snapshot_hash,
            title="事务回滚",
            summary=None,
            markdown_body=None,
            disclosure=None,
            created_by=TEST_IDENTITY,
        )

    async with session_factory() as session:
        version_count = await session.scalar(
            select(func.count(ArticleVersion.id)).where(
                ArticleVersion.article_id == dataset.article_id
            )
        )
        article = await session.get(Article, dataset.article_id)
    assert version_count == 1
    assert article is not None
    assert article.current_version_id == dataset.version_id
