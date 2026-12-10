from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, text, update
from sqlalchemy.exc import DBAPIError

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

HASH_A = "a" * 64
HASH_B = "b" * 64


async def _create_article_version(
    session,
    *,
    version_no: int = 1,
    snapshot_hash: str = HASH_A,
) -> tuple[Article, ArticleVersion]:
    account = AccountProfile(name=f"宠物行为研究所-{uuid4()}")
    session.add(account)
    await session.flush()
    article = Article(account_id=account.id)
    session.add(article)
    await session.flush()
    version = ArticleVersion(
        article_id=article.id,
        version_no=version_no,
        parent_version_id=None,
        title=f"Review 测试 {version_no}",
        summary="摘要",
        markdown_body="正文",
        rendered_html="<p>正文</p>",
        disclosure="",
        snapshot_hash=snapshot_hash,
        render_hash=HASH_B,
        renderer_version="test",
        production_status=ProductionStatus.GENERATED,
        audit_status=AuditStatus.NOT_SUBMITTED,
        publication_status=PublicationStatus.NOT_ENTERED,
        created_by="test",
    )
    session.add(version)
    await session.flush()
    article.current_version_id = version.id
    await session.flush()
    return article, version


async def _create_report(
    session,
    article: Article,
    version: ArticleVersion,
    *,
    status: QualityReportStatus,
    snapshot_hash: str = HASH_A,
    run_no: int = 1,
) -> QualityReport:
    report = QualityReport(
        article_id=article.id,
        article_version_id=version.id,
        run_no=run_no,
        snapshot_hash=snapshot_hash,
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
    return report


async def _create_finding(
    session,
    report: QualityReport,
    *,
    severity: QualitySeverity,
    category: str = "claim_verification",
) -> QualityFinding:
    finding = QualityFinding(
        article_id=report.article_id,
        quality_report_id=report.id,
        claim_id=None,
        claim_evidence_id=None,
        location={"paragraph": 1},
        details={},
        category=category,
        severity=severity,
        message="审核测试问题",
        recommended_action="人工确认",
    )
    session.add(finding)
    await session.flush()
    return finding


def _review(
    article: Article,
    version: ArticleVersion,
    report: QualityReport,
    *,
    decision: ReviewDecision = ReviewDecision.APPROVED,
    snapshot_hash: str = HASH_A,
    acknowledged_finding_ids: list[str] | None = None,
) -> Review:
    return Review(
        article_id=article.id,
        article_version_id=version.id,
        snapshot_hash=snapshot_hash,
        quality_report_id=report.id,
        decision=decision,
        reviewer="测试审核人",
        reason="已完成人工审核",
        acknowledged_finding_ids=acknowledged_finding_ids or [],
    )


async def _persist_review(
    session,
    article: Article,
    version: ArticleVersion,
    report: QualityReport,
    *,
    acknowledged_finding_ids: list[str] | None = None,
) -> Review:
    review = _review(
        article,
        version,
        report,
        acknowledged_finding_ids=acknowledged_finding_ids,
    )
    session.add(review)
    await session.flush()
    return review


async def test_review_binds_same_article_version_and_report(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.PASSED,
    )
    review = _review(article, version, report)
    db_session.add(review)
    await db_session.flush()

    assert review.article_id == article.id
    assert review.quality_report_id == report.id
    assert review.acknowledged_finding_ids == []
    assert review.is_legacy_unbound is False
    assert review.created_at is not None


async def test_review_rejects_version_from_another_article(db_session) -> None:
    article_one, version_one = await _create_article_version(db_session)
    _, version_two = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article_one,
        version_one,
        status=QualityReportStatus.PASSED,
    )
    invalid = _review(article_one, version_two, report)
    db_session.add(invalid)

    with pytest.raises(DBAPIError, match="article_id does not match"):
        async with db_session.begin_nested():
            await db_session.flush()

async def test_review_rejects_report_from_another_article(db_session) -> None:
    article_one, version_one = await _create_article_version(db_session)
    article_two, version_two = await _create_article_version(db_session)
    report_two = await _create_report(
        db_session,
        article_two,
        version_two,
        status=QualityReportStatus.PASSED,
    )
    invalid = _review(article_one, version_one, report_two)
    db_session.add(invalid)

    with pytest.raises(DBAPIError, match="belongs to another article"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_direct_sql_review_insert_cannot_bypass_report_binding(
    db_session,
) -> None:
    article_one, version_one = await _create_article_version(db_session)
    article_two, version_two = await _create_article_version(db_session)
    report_two = await _create_report(
        db_session,
        article_two,
        version_two,
        status=QualityReportStatus.PASSED,
    )

    with pytest.raises(DBAPIError, match="belongs to another article"):
        async with db_session.begin_nested():
            await db_session.execute(
                text(
                    """
                    INSERT INTO reviews (
                        id,
                        article_id,
                        article_version_id,
                        quality_report_id,
                        snapshot_hash,
                        decision,
                        reviewer,
                        reason,
                        acknowledged_finding_ids,
                        is_legacy_unbound,
                        created_at,
                        updated_at
                    ) VALUES (
                        :id,
                        :article_id,
                        :article_version_id,
                        :quality_report_id,
                        :snapshot_hash,
                        'approved',
                        :reviewer,
                        :reason,
                        '[]'::jsonb,
                        false,
                        now(),
                        now()
                    )
                    """
                ),
                {
                    "id": uuid4(),
                    "article_id": article_one.id,
                    "article_version_id": version_one.id,
                    "quality_report_id": report_two.id,
                    "snapshot_hash": HASH_A,
                    "reviewer": "直接 SQL 审核人",
                    "reason": "尝试绕过绑定",
                },
            )


async def test_review_rejects_snapshot_mismatch(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.PASSED,
    )
    invalid = _review(article, version, report, snapshot_hash=HASH_B)
    db_session.add(invalid)

    with pytest.raises(DBAPIError, match="snapshot_hash"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_conditional_review_requires_every_warning_finding(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.CONDITIONAL,
    )
    first_warning = await _create_finding(
        db_session,
        report,
        severity=QualitySeverity.WARNING,
    )
    second_warning = await _create_finding(
        db_session,
        report,
        severity=QualitySeverity.WARNING,
        category="single_source_critical",
    )
    invalid = _review(
        article,
        version,
        report,
        acknowledged_finding_ids=[str(first_warning.id)],
    )
    db_session.add(invalid)

    with pytest.raises(DBAPIError, match="WARNING Finding"):
        async with db_session.begin_nested():
            await db_session.flush()

    assert second_warning.id is not None


async def test_conditional_review_rejects_finding_from_another_report(
    db_session,
) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.CONDITIONAL,
    )
    warning = await _create_finding(
        db_session,
        report,
        severity=QualitySeverity.WARNING,
    )
    other_report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.CONDITIONAL,
        run_no=2,
    )
    other_warning = await _create_finding(
        db_session,
        other_report,
        severity=QualitySeverity.WARNING,
    )
    invalid = _review(
        article,
        version,
        report,
        acknowledged_finding_ids=[str(warning.id), str(other_warning.id)],
    )
    db_session.add(invalid)

    with pytest.raises(DBAPIError, match="acknowledged"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_conditional_review_accepts_all_warning_findings(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.CONDITIONAL,
    )
    warning_one = await _create_finding(
        db_session,
        report,
        severity=QualitySeverity.WARNING,
    )
    warning_two = await _create_finding(
        db_session,
        report,
        severity=QualitySeverity.WARNING,
        category="medical_risk",
    )
    review = _review(
        article,
        version,
        report,
        acknowledged_finding_ids=[str(warning_one.id), str(warning_two.id)],
    )
    db_session.add(review)
    await db_session.flush()

    assert set(review.acknowledged_finding_ids) == {
        str(warning_one.id),
        str(warning_two.id),
    }


async def test_passed_review_does_not_require_warning_acknowledgement(
    db_session,
) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.PASSED,
    )
    await _create_finding(
        db_session,
        report,
        severity=QualitySeverity.INFO,
        category="risk_escalation",
    )
    review = _review(article, version, report)
    db_session.add(review)
    await db_session.flush()

    assert review.acknowledged_finding_ids == []


@pytest.mark.parametrize(
    "report_status",
    [
        QualityReportStatus.BLOCKED,
        QualityReportStatus.FAILED,
        QualityReportStatus.RUNNING,
    ],
)
async def test_approved_review_requires_passed_or_conditional_report(
    db_session,
    report_status: QualityReportStatus,
) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=report_status,
    )
    invalid = _review(article, version, report)
    db_session.add(invalid)

    with pytest.raises(DBAPIError, match="approved review"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_review_decision_and_snapshot_are_immutable(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.PASSED,
    )
    review = _review(article, version, report)
    db_session.add(review)
    await db_session.flush()

    with pytest.raises(DBAPIError, match="review history is append-only"):
        async with db_session.begin_nested():
            await db_session.execute(
                update(Review)
                .where(Review.id == review.id)
                .values(decision=ReviewDecision.REJECTED)
            )
    with pytest.raises(DBAPIError, match="review history is append-only"):
        async with db_session.begin_nested():
            await db_session.execute(
                update(Review).where(Review.id == review.id).values(snapshot_hash=HASH_B)
            )


async def test_review_cannot_be_deleted(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.PASSED,
    )
    review = _review(article, version, report)
    db_session.add(review)
    await db_session.flush()

    with pytest.raises(DBAPIError, match="review history is append-only"):
        async with db_session.begin_nested():
            await db_session.execute(delete(Review).where(Review.id == review.id))


async def test_approved_audit_status_requires_matching_review(db_session) -> None:
    _, version = await _create_article_version(db_session)
    version.audit_status = AuditStatus.PENDING_REVIEW
    await db_session.flush()
    version.audit_status = AuditStatus.APPROVED

    with pytest.raises(DBAPIError, match="matching review"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_new_legacy_review_insert_is_rejected(db_session) -> None:
    article, version = await _create_article_version(db_session)
    invalid = Review(
        article_id=article.id,
        article_version_id=version.id,
        snapshot_hash=HASH_A,
        quality_report_id=None,
        decision=ReviewDecision.RETURNED,
        reviewer="测试审核人",
        reason="历史兼容尝试",
        acknowledged_finding_ids=[],
        is_legacy_unbound=True,
    )
    db_session.add(invalid)

    with pytest.raises(DBAPIError, match="legacy"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_unreviewed_running_report_can_continue_writing_findings(
    db_session,
) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.RUNNING,
    )

    finding = await _create_finding(
        db_session,
        report,
        severity=QualitySeverity.WARNING,
    )

    assert finding.quality_report_id == report.id


async def test_reviewed_report_status_cannot_change(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.PASSED,
    )
    await _persist_review(db_session, article, version, report)

    with pytest.raises(DBAPIError, match="reviewed quality report"):
        async with db_session.begin_nested():
            await db_session.execute(
                update(QualityReport)
                .where(QualityReport.id == report.id)
                .values(status=QualityReportStatus.BLOCKED)
            )


async def test_reviewed_report_snapshot_cannot_change(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.PASSED,
    )
    await _persist_review(db_session, article, version, report)

    with pytest.raises(DBAPIError, match="reviewed quality report"):
        async with db_session.begin_nested():
            await db_session.execute(
                update(QualityReport)
                .where(QualityReport.id == report.id)
                .values(snapshot_hash=HASH_B)
            )


async def test_reviewed_report_cannot_be_deleted(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.PASSED,
    )
    await _persist_review(db_session, article, version, report)

    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(
                delete(QualityReport).where(QualityReport.id == report.id)
            )


async def test_reviewed_report_rejects_new_warning_finding(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.CONDITIONAL,
    )
    warning = await _create_finding(
        db_session,
        report,
        severity=QualitySeverity.WARNING,
    )
    await _persist_review(
        db_session,
        article,
        version,
        report,
        acknowledged_finding_ids=[str(warning.id)],
    )
    new_warning = QualityFinding(
        article_id=report.article_id,
        quality_report_id=report.id,
        claim_id=None,
        claim_evidence_id=None,
        location={"paragraph": 2},
        details={},
        category="late_warning",
        severity=QualitySeverity.WARNING,
        message="审核后新增警告",
        recommended_action="拒绝",
    )
    db_session.add(new_warning)

    with pytest.raises(DBAPIError, match="reviewed quality finding"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_reviewed_finding_severity_cannot_change(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.CONDITIONAL,
    )
    warning = await _create_finding(
        db_session,
        report,
        severity=QualitySeverity.WARNING,
    )
    await _persist_review(
        db_session,
        article,
        version,
        report,
        acknowledged_finding_ids=[str(warning.id)],
    )

    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(
                update(QualityFinding)
                .where(QualityFinding.id == warning.id)
                .values(severity=QualitySeverity.INFO)
            )


async def test_reviewed_finding_cannot_move_to_another_report(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.CONDITIONAL,
    )
    warning = await _create_finding(
        db_session,
        report,
        severity=QualitySeverity.WARNING,
    )
    await _persist_review(
        db_session,
        article,
        version,
        report,
        acknowledged_finding_ids=[str(warning.id)],
    )
    other_report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.RUNNING,
        run_no=2,
    )

    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(
                update(QualityFinding)
                .where(QualityFinding.id == warning.id)
                .values(quality_report_id=other_report.id)
            )


async def test_reviewed_finding_cannot_be_deleted(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.CONDITIONAL,
    )
    warning = await _create_finding(
        db_session,
        report,
        severity=QualitySeverity.WARNING,
    )
    await _persist_review(
        db_session,
        article,
        version,
        report,
        acknowledged_finding_ids=[str(warning.id)],
    )

    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(
                delete(QualityFinding).where(QualityFinding.id == warning.id)
            )


async def test_passed_report_is_protected_after_review(db_session) -> None:
    article, version = await _create_article_version(db_session)
    report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.PASSED,
    )
    await _persist_review(db_session, article, version, report)
    new_finding = QualityFinding(
        article_id=report.article_id,
        quality_report_id=report.id,
        claim_id=None,
        claim_evidence_id=None,
        location={},
        details={},
        category="post_review_info",
        severity=QualitySeverity.INFO,
        message="审核后新增信息",
        recommended_action="拒绝",
    )
    db_session.add(new_finding)

    with pytest.raises(DBAPIError, match="reviewed quality finding"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_other_unreviewed_report_remains_writable(db_session) -> None:
    article, version = await _create_article_version(db_session)
    reviewed_report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.PASSED,
    )
    await _persist_review(db_session, article, version, reviewed_report)
    other_report = await _create_report(
        db_session,
        article,
        version,
        status=QualityReportStatus.RUNNING,
        run_no=2,
    )

    other_finding = await _create_finding(
        db_session,
        other_report,
        severity=QualitySeverity.WARNING,
    )

    assert other_finding.quality_report_id == other_report.id
