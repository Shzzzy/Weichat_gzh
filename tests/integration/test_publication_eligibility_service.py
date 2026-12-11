import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from wechat_ops.domain.statuses import AuditStatus, ProductionStatus, PublicationStatus
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import Article, ArticleVersion
from wechat_ops.models.quality import (
    QualityFinding,
    QualityReport,
    QualityReportStatus,
    QualitySeverity,
)
from wechat_ops.models.review import Review, ReviewDecision


async def _create_eligible_data(
    session_factory,
    *,
    review_decision: ReviewDecision | None = ReviewDecision.APPROVED,
) -> tuple:
    body = "研究显示，约60%的猫会踩奶。"
    snapshot_hash = hashlib.sha256(body.encode()).hexdigest()
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"发布资格测试账号-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                title="发布资格测试",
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
                created_by="publication-eligibility-test",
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
            review_id = None
            if review_decision is not None:
                review = Review(
                    article_id=article.id,
                    article_version_id=version.id,
                    snapshot_hash=snapshot_hash,
                    quality_report_id=report.id,
                    decision=review_decision,
                    reviewer="发布资格审核人",
                    reason=review_decision.value,
                    acknowledged_finding_ids=[],
                )
                session.add(review)
                await session.flush()
                review_id = review.id
                version.audit_status = AuditStatus.PENDING_REVIEW
                await session.flush()
                version.audit_status = (
                    AuditStatus.APPROVED
                    if review_decision is ReviewDecision.APPROVED
                    else (
                        AuditStatus.RETURNED
                        if review_decision is ReviewDecision.RETURNED
                        else AuditStatus.REJECTED
                    )
                )
                await session.flush()
        return article.id, version.id, report.id, review_id


async def test_complete_eligible_chain_returns_latest_report_and_review(
    migrated_database: str,
) -> None:
    from wechat_ops.publication.service import PublicationEligibilityService

    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        article_id, version_id, report_id, review_id = await _create_eligible_data(
            session_factory
        )
        result = await PublicationEligibilityService(
            session_factory=session_factory
        ).evaluate(article_id, version_id)
    finally:
        await engine.dispose()

    assert result.article_id == article_id
    assert result.version_id == version_id
    assert result.is_current_version is True
    assert result.production_status is ProductionStatus.GENERATED
    assert result.audit_status is AuditStatus.APPROVED
    assert result.publication_status is PublicationStatus.NOT_ENTERED
    assert result.latest_quality_report_id == report_id
    assert result.latest_quality_report_run_no == 1
    assert result.latest_quality_report_status is QualityReportStatus.PASSED
    assert result.matched_review_id == review_id
    assert result.eligible is True
    assert result.blockers == ()


async def test_non_current_version_is_blocked(migrated_database: str) -> None:
    from wechat_ops.publication.schemas import EligibilityBlocker
    from wechat_ops.publication.service import PublicationEligibilityService

    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        article_id, version_id, _, _ = await _create_eligible_data(session_factory)
        async with session_factory() as session:
            async with session.begin():
                article = await session.get(Article, article_id)
                assert article is not None
                new_current = ArticleVersion(
                    article_id=article_id,
                    version_no=2,
                    parent_version_id=version_id,
                    title="新当前版本",
                    summary="摘要",
                    markdown_body="新正文",
                    rendered_html="",
                    disclosure="",
                    snapshot_hash="f" * 64,
                    render_hash="e" * 64,
                    renderer_version="test",
                    production_status=ProductionStatus.GENERATED,
                    audit_status=AuditStatus.NOT_SUBMITTED,
                    publication_status=PublicationStatus.NOT_ENTERED,
                    created_by="publication-eligibility-test",
                )
                session.add(new_current)
                await session.flush()
                article.current_version_id = new_current.id
        result = await PublicationEligibilityService(
            session_factory=session_factory
        ).evaluate(article_id, version_id)
    finally:
        await engine.dispose()

    assert result.eligible is False
    assert EligibilityBlocker.VERSION_NOT_CURRENT in result.blockers


async def test_multiple_independent_issues_are_all_reported(
    migrated_database: str,
) -> None:
    from wechat_ops.publication.schemas import EligibilityBlocker
    from wechat_ops.publication.service import PublicationEligibilityService

    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            async with session.begin():
                account = AccountProfile(name=f"发布资格测试账号-{uuid4()}")
                session.add(account)
                await session.flush()
                article = Article(account_id=account.id)
                session.add(article)
                await session.flush()
                version = ArticleVersion(
                    article_id=article.id,
                    version_no=1,
                    title="未生成完成",
                    summary="",
                    markdown_body="正文",
                    rendered_html="",
                    disclosure="",
                    snapshot_hash="a" * 64,
                    render_hash="b" * 64,
                    renderer_version="test",
                    production_status=ProductionStatus.PENDING,
                    audit_status=AuditStatus.NOT_SUBMITTED,
                    publication_status=PublicationStatus.NOT_ENTERED,
                    created_by="publication-eligibility-test",
                )
                session.add(version)
                await session.flush()
                article.current_version_id = version.id
        result = await PublicationEligibilityService(
            session_factory=session_factory
        ).evaluate(article.id, version.id)
    finally:
        await engine.dispose()

    assert result.eligible is False
    assert set(result.blockers) >= {
        EligibilityBlocker.PRODUCTION_NOT_GENERATED,
        EligibilityBlocker.QA_REPORT_MISSING,
        EligibilityBlocker.REVIEW_MISSING,
    }


async def test_newer_failed_report_invalidates_old_passed_report(
    migrated_database: str,
) -> None:
    from wechat_ops.publication.schemas import EligibilityBlocker
    from wechat_ops.publication.service import PublicationEligibilityService

    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        article_id, version_id, old_report_id, review_id = (
            await _create_eligible_data(session_factory)
        )
        async with session_factory() as session:
            async with session.begin():
                version = await session.get(ArticleVersion, version_id)
                assert version is not None
                failed_report = QualityReport(
                    article_id=article_id,
                    article_version_id=version_id,
                    run_no=2,
                    snapshot_hash=version.snapshot_hash,
                    status=QualityReportStatus.FAILED,
                    rule_version="qa-v1",
                    summary="最新核查失败",
                    started_at=datetime.now(UTC),
                    completed_at=datetime.now(UTC),
                    model_metadata={},
                )
                session.add(failed_report)
                await session.flush()
        result = await PublicationEligibilityService(
            session_factory=session_factory
        ).evaluate(article_id, version_id)
    finally:
        await engine.dispose()

    assert result.latest_quality_report_id != old_report_id
    assert result.latest_quality_report_run_no == 2
    assert result.latest_quality_report_status is QualityReportStatus.FAILED
    assert result.matched_review_id == review_id
    assert set(result.blockers) >= {
        EligibilityBlocker.QA_NOT_PASSED,
        EligibilityBlocker.REVIEW_QA_MISMATCH,
    }


async def test_snapshot_mismatch_and_non_latest_matching_report_are_blocked(
    migrated_database: str,
) -> None:
    from wechat_ops.publication.schemas import EligibilityBlocker
    from wechat_ops.publication.service import PublicationEligibilityService

    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        article_id, version_id, _, _ = await _create_eligible_data(session_factory)
        async with session_factory() as session:
            async with session.begin():
                mismatch = QualityReport(
                    article_id=article_id,
                    article_version_id=version_id,
                    run_no=2,
                    snapshot_hash="f" * 64,
                    status=QualityReportStatus.PASSED,
                    rule_version="qa-v1",
                    summary="快照不匹配",
                    started_at=datetime.now(UTC),
                    completed_at=datetime.now(UTC),
                    model_metadata={},
                )
                session.add(mismatch)
        result = await PublicationEligibilityService(
            session_factory=session_factory
        ).evaluate(article_id, version_id)
    finally:
        await engine.dispose()

    assert set(result.blockers) >= {
        EligibilityBlocker.QA_REPORT_NOT_LATEST,
        EligibilityBlocker.QA_SNAPSHOT_MISMATCH,
    }


async def test_missing_and_non_approved_review_are_blocked(
    migrated_database: str,
) -> None:
    from wechat_ops.publication.schemas import EligibilityBlocker
    from wechat_ops.publication.service import PublicationEligibilityService

    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        article_id, version_id, _, _ = await _create_eligible_data(
            session_factory,
            review_decision=ReviewDecision.RETURNED,
        )
        result = await PublicationEligibilityService(
            session_factory=session_factory
        ).evaluate(article_id, version_id)
    finally:
        await engine.dispose()

    assert result.eligible is False
    assert EligibilityBlocker.REVIEW_NOT_APPROVED in result.blockers


async def test_missing_review_is_blocked(migrated_database: str) -> None:
    from wechat_ops.publication.schemas import EligibilityBlocker
    from wechat_ops.publication.service import PublicationEligibilityService

    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        article_id, version_id, _, review_id = await _create_eligible_data(
            session_factory,
            review_decision=None,
        )
        result = await PublicationEligibilityService(
            session_factory=session_factory
        ).evaluate(article_id, version_id)
    finally:
        await engine.dispose()

    assert review_id is None
    assert result.eligible is False
    assert EligibilityBlocker.REVIEW_MISSING in result.blockers


async def test_review_bound_to_old_report_is_blocked(
    migrated_database: str,
) -> None:
    from wechat_ops.publication.schemas import EligibilityBlocker
    from wechat_ops.publication.service import PublicationEligibilityService

    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        article_id, version_id, old_report_id, review_id = (
            await _create_eligible_data(session_factory)
        )
        async with session_factory() as session:
            async with session.begin():
                version = await session.get(ArticleVersion, version_id)
                assert version is not None
                newer_report = QualityReport(
                    article_id=article_id,
                    article_version_id=version_id,
                    run_no=2,
                    snapshot_hash=version.snapshot_hash,
                    status=QualityReportStatus.PASSED,
                    rule_version="qa-v1",
                    summary="新报告",
                    started_at=datetime.now(UTC),
                    completed_at=datetime.now(UTC),
                    model_metadata={},
                )
                session.add(newer_report)
                await session.flush()
        result = await PublicationEligibilityService(
            session_factory=session_factory
        ).evaluate(article_id, version_id)
    finally:
        await engine.dispose()

    assert result.latest_quality_report_id != old_report_id
    assert result.matched_review_id == review_id
    assert EligibilityBlocker.REVIEW_QA_MISMATCH in result.blockers


async def test_conditional_report_with_all_warnings_acknowledged_is_eligible(
    migrated_database: str,
) -> None:
    from wechat_ops.publication.service import PublicationEligibilityService

    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            async with session.begin():
                account = AccountProfile(name=f"发布资格测试账号-{uuid4()}")
                session.add(account)
                await session.flush()
                article = Article(account_id=account.id)
                session.add(article)
                await session.flush()
                version = ArticleVersion(
                    article_id=article.id,
                    version_no=1,
                    title="条件通过",
                    summary="",
                    markdown_body="正文",
                    rendered_html="",
                    disclosure="",
                    snapshot_hash="c" * 64,
                    render_hash="d" * 64,
                    renderer_version="test",
                    production_status=ProductionStatus.GENERATED,
                    audit_status=AuditStatus.NOT_SUBMITTED,
                    publication_status=PublicationStatus.NOT_ENTERED,
                    created_by="publication-eligibility-test",
                )
                session.add(version)
                await session.flush()
                article.current_version_id = version.id
                report = QualityReport(
                    article_id=article.id,
                    article_version_id=version.id,
                    run_no=1,
                    snapshot_hash=version.snapshot_hash,
                    status=QualityReportStatus.CONDITIONAL,
                    rule_version="qa-v1",
                    summary="条件通过",
                    started_at=datetime.now(UTC),
                    completed_at=datetime.now(UTC),
                    model_metadata={},
                )
                session.add(report)
                await session.flush()
                warning = QualityFinding(
                    article_id=article.id,
                    quality_report_id=report.id,
                    claim_id=None,
                    claim_evidence_id=None,
                    location={"paragraph": 1},
                    details={},
                    category="warning",
                    severity=QualitySeverity.WARNING,
                    message="需要人工确认",
                    recommended_action="确认",
                )
                session.add(warning)
                await session.flush()
                session.add(
                    Review(
                        article_id=article.id,
                        article_version_id=version.id,
                        snapshot_hash=version.snapshot_hash,
                        quality_report_id=report.id,
                        decision=ReviewDecision.APPROVED,
                        reviewer="发布资格审核人",
                        reason="已确认警告",
                        acknowledged_finding_ids=[str(warning.id)],
                    )
                )
                await session.flush()
                version.audit_status = AuditStatus.PENDING_REVIEW
                await session.flush()
                version.audit_status = AuditStatus.APPROVED
        result = await PublicationEligibilityService(
            session_factory=session_factory
        ).evaluate(article.id, version.id)
    finally:
        await engine.dispose()

    assert result.eligible is True
    assert result.blockers == ()


async def test_conditional_missing_ack_is_rejected_by_database(
    migrated_database: str,
) -> None:
    from sqlalchemy.exc import DBAPIError

    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            async with session.begin():
                account = AccountProfile(name=f"发布资格测试账号-{uuid4()}")
                session.add(account)
                await session.flush()
                article = Article(account_id=account.id)
                session.add(article)
                await session.flush()
                version = ArticleVersion(
                    article_id=article.id,
                    version_no=1,
                    title="条件通过",
                    summary="",
                    markdown_body="正文",
                    rendered_html="",
                    disclosure="",
                    snapshot_hash="1" * 64,
                    render_hash="2" * 64,
                    renderer_version="test",
                    production_status=ProductionStatus.GENERATED,
                    audit_status=AuditStatus.NOT_SUBMITTED,
                    publication_status=PublicationStatus.NOT_ENTERED,
                    created_by="publication-eligibility-test",
                )
                session.add(version)
                await session.flush()
                article.current_version_id = version.id
                report = QualityReport(
                    article_id=article.id,
                    article_version_id=version.id,
                    run_no=1,
                    snapshot_hash=version.snapshot_hash,
                    status=QualityReportStatus.CONDITIONAL,
                    rule_version="qa-v1",
                    summary="条件通过",
                    started_at=datetime.now(UTC),
                    completed_at=datetime.now(UTC),
                    model_metadata={},
                )
                session.add(report)
                await session.flush()
                session.add_all(
                    [
                        QualityFinding(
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
                        for index in range(2)
                    ]
                )
                await session.flush()
                with pytest.raises(
                    DBAPIError,
                    match="approved conditional review must acknowledge every WARNING Finding",
                ):
                    async with session.begin_nested():
                        session.add(
                            Review(
                                article_id=article.id,
                                article_version_id=version.id,
                                snapshot_hash=version.snapshot_hash,
                                quality_report_id=report.id,
                                decision=ReviewDecision.APPROVED,
                                reviewer="发布资格审核人",
                                reason="没有完整确认",
                                acknowledged_finding_ids=[],
                            )
                        )
                        await session.flush()
    finally:
        await engine.dispose()
