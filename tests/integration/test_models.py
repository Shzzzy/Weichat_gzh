from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, inspect, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from wechat_ops.domain.statuses import (
    AuditStatus,
    ProductionStatus,
    PublicationStatus,
)
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import (
    Article,
    ArticleVersion,
    ArticleVersionSource,
)
from wechat_ops.models.audit import AuditEvent
from wechat_ops.models.quality import (
    Claim,
    ClaimEvidence,
    ClaimType,
    ClaimVerdict,
    EvidenceRelation,
    QualityFinding,
    QualityReport,
    RiskLevel,
)
from wechat_ops.models.review import Review, ReviewDecision
from wechat_ops.models.source import SourceDocument

HASH_A = "a" * 64
HASH_B = "b" * 64


async def _create_article_with_version(
    session,
    version_no: int = 1,
    production_status: ProductionStatus = ProductionStatus.GENERATED,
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
        title="猫为什么踩奶",
        summary="行为解释",
        markdown_body="# 正文",
        rendered_html="<h1>正文</h1>",
        disclosure="",
        snapshot_hash=HASH_A,
        render_hash=HASH_B,
        renderer_version="renderer-v1",
        production_status=production_status,
        audit_status=AuditStatus.NOT_SUBMITTED,
        publication_status=PublicationStatus.NOT_ENTERED,
        created_by="test",
    )
    session.add(version)
    await session.flush()
    article.current_version_id = version.id
    await session.flush()
    return article, version


async def _create_source(
    session,
    article: Article,
    marker: str,
) -> SourceDocument:
    source = SourceDocument(
        article_id=article.id,
        title=f"来源-{marker}",
        publisher="测试机构",
        source_url=f"https://example.com/{marker}",
        canonical_url=f"https://example.com/{marker}",
        published_at=datetime.now(UTC),
        fetched_at=datetime.now(UTC),
        source_tier="professional",
        raw_text=f"来源原文-{marker}",
        content_hash=(marker * 64)[:64],
    )
    session.add(source)
    await session.flush()
    return source


async def _create_claim(
    session,
    article: Article,
    version: ArticleVersion,
    marker: str,
) -> Claim:
    claim = Claim(
        article_id=article.id,
        article_version_id=version.id,
        claim_text=f"事实主张-{marker}",
        claim_type=ClaimType.FACT,
        location={"section": "body", "marker": marker},
        risk_level=RiskLevel.MEDIUM,
        claim_hash=(marker * 64)[:64],
        verdict=ClaimVerdict.PENDING,
    )
    session.add(claim)
    await session.flush()
    return claim


async def _create_review_binding(
    session,
    version: ArticleVersion,
    *,
    decision: ReviewDecision = ReviewDecision.APPROVED,
) -> QualityReport:
    report = QualityReport(
        article_id=version.article_id,
        article_version_id=version.id,
        run_no=1,
        snapshot_hash=version.snapshot_hash,
        status="passed",
        rule_version="qa-v1",
        summary="通过",
        started_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
    )
    session.add(report)
    await session.flush()
    session.add(
        Review(
            article_id=version.article_id,
            article_version_id=version.id,
            snapshot_hash=version.snapshot_hash,
            quality_report_id=report.id,
            decision=decision,
            reviewer="测试审核人",
            reason="审核通过",
        )
    )
    await session.flush()
    return report


async def _approve_version(session, version: ArticleVersion) -> None:
    await _create_review_binding(session, version)
    version.audit_status = AuditStatus.PENDING_REVIEW
    await session.flush()
    version.audit_status = AuditStatus.APPROVED
    await session.flush()


async def test_article_current_version_must_belong_to_same_article(db_session) -> None:
    account = AccountProfile(name=f"宠物行为研究所-{uuid4()}")
    db_session.add(account)
    await db_session.flush()
    article_one = Article(account_id=account.id)
    article_two = Article(account_id=account.id)
    db_session.add_all([article_one, article_two])
    await db_session.flush()
    version = ArticleVersion(
        article_id=article_one.id,
        version_no=1,
        title="标题",
        summary="摘要",
        markdown_body="# 正文",
        rendered_html="<h1>正文</h1>",
        disclosure="",
        snapshot_hash="1" * 64,
        render_hash="2" * 64,
        renderer_version="v1",
        production_status=ProductionStatus.GENERATED,
        audit_status=AuditStatus.NOT_SUBMITTED,
        publication_status=PublicationStatus.NOT_ENTERED,
        created_by="test",
    )
    db_session.add(version)
    await db_session.flush()
    article_two.current_version_id = version.id

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_article_version_number_is_unique_per_article(db_session) -> None:
    article, _ = await _create_article_with_version(db_session)
    duplicate = ArticleVersion(
        article_id=article.id,
        version_no=1,
        title="重复版本",
        summary="",
        markdown_body="正文",
        rendered_html="<p>正文</p>",
        disclosure="",
        snapshot_hash="3" * 64,
        render_hash="4" * 64,
        renderer_version="v1",
        production_status=ProductionStatus.GENERATED,
        audit_status=AuditStatus.NOT_SUBMITTED,
        publication_status=PublicationStatus.NOT_ENTERED,
        created_by="test",
    )
    db_session.add(duplicate)

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_parent_version_must_belong_to_same_article(db_session) -> None:
    article, version = await _create_article_with_version(db_session)
    other_article = Article(account_id=article.account_id)
    db_session.add(other_article)
    await db_session.flush()
    invalid_child = ArticleVersion(
        article_id=other_article.id,
        version_no=1,
        parent_version_id=version.id,
        title="跨文章父版本",
        summary="",
        markdown_body="正文",
        rendered_html="<p>正文</p>",
        disclosure="",
        snapshot_hash="6" * 64,
        render_hash="7" * 64,
        renderer_version="v1",
        production_status=ProductionStatus.GENERATED,
        audit_status=AuditStatus.NOT_SUBMITTED,
        publication_status=PublicationStatus.NOT_ENTERED,
        created_by="test",
    )
    db_session.add(invalid_child)

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_article_version_source_requires_same_article(db_session) -> None:
    article_one, version_one = await _create_article_with_version(db_session)
    article_two, _ = await _create_article_with_version(db_session)
    source_two = await _create_source(db_session, article_two, "e")

    invalid_link = ArticleVersionSource(
        article_id=article_one.id,
        article_version_id=version_one.id,
        source_document_id=source_two.id,
        ordinal=1,
    )
    db_session.add(invalid_link)

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_same_article_version_source_and_evidence_links_succeed(db_session) -> None:
    article, version = await _create_article_with_version(db_session)
    source = await _create_source(db_session, article, "f")
    claim = await _create_claim(db_session, article, version, "1")
    version_source = ArticleVersionSource(
        article_id=article.id,
        article_version_id=version.id,
        source_document_id=source.id,
        ordinal=1,
    )
    evidence = ClaimEvidence(
        article_id=article.id,
        claim_id=claim.id,
        source_document_id=source.id,
        evidence_text="来源原文-f",
        source_locator={"paragraph": 1},
        relation=EvidenceRelation.SUPPORTS,
        verification_note="支持",
    )
    db_session.add_all([version_source, evidence])
    await db_session.flush()

    assert version_source.article_id == article.id
    assert evidence.article_id == article.id


async def test_claim_evidence_requires_same_article(db_session) -> None:
    article_one, version_one = await _create_article_with_version(db_session)
    article_two, _ = await _create_article_with_version(db_session)
    source_two = await _create_source(db_session, article_two, "2")
    claim_one = await _create_claim(db_session, article_one, version_one, "3")
    invalid_evidence = ClaimEvidence(
        article_id=article_one.id,
        claim_id=claim_one.id,
        source_document_id=source_two.id,
        evidence_text="跨文章证据",
        source_locator={},
        relation=EvidenceRelation.SUPPORTS,
        verification_note="",
    )
    db_session.add(invalid_evidence)

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_article_version_content_is_immutable(db_session) -> None:
    _, version = await _create_article_with_version(db_session)
    version.title = "尝试修改"

    with pytest.raises(DBAPIError, match="article version content is immutable"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_article_version_status_update_allows_only_declared_transition(
    db_session,
) -> None:
    _, version = await _create_article_with_version(db_session)
    version.audit_status = AuditStatus.APPROVED

    with pytest.raises(DBAPIError, match="invalid audit_status transition"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_new_article_version_cannot_start_approved(db_session) -> None:
    account = AccountProfile(name=f"宠物行为研究所-{uuid4()}")
    db_session.add(account)
    await db_session.flush()
    article = Article(account_id=account.id)
    db_session.add(article)
    await db_session.flush()
    invalid_version = ArticleVersion(
        article_id=article.id,
        version_no=1,
        title="非法初始审核状态",
        summary="",
        markdown_body="正文",
        rendered_html="<p>正文</p>",
        disclosure="",
        snapshot_hash="8" * 64,
        render_hash="9" * 64,
        renderer_version="v1",
        production_status=ProductionStatus.GENERATED,
        audit_status=AuditStatus.APPROVED,
        publication_status=PublicationStatus.NOT_ENTERED,
        created_by="test",
    )
    db_session.add(invalid_version)

    with pytest.raises(
        DBAPIError,
        match="article version initial audit_status must be not_submitted",
    ):
        async with db_session.begin_nested():
            await db_session.flush()


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("claim_text", "修改后主张"),
        ("claim_type", ClaimType.OPINION),
        ("location", {"section": "changed"}),
        ("risk_level", RiskLevel.HIGH),
        ("claim_hash", "9" * 64),
    ],
)
async def test_claim_identity_fields_are_immutable(
    db_session,
    field: str,
    replacement,
) -> None:
    article, version = await _create_article_with_version(db_session)
    claim = await _create_claim(db_session, article, version, "4")

    with pytest.raises(DBAPIError, match="claim identity fields are immutable"):
        async with db_session.begin_nested():
            await db_session.execute(
                update(Claim).where(Claim.id == claim.id).values({field: replacement})
            )


@pytest.mark.parametrize("field", ["article_id", "article_version_id"])
async def test_claim_article_identity_fields_are_immutable(
    db_session,
    field: str,
) -> None:
    article, version = await _create_article_with_version(db_session)
    other_article, other_version = await _create_article_with_version(db_session)
    claim = await _create_claim(db_session, article, version, "5")
    replacement = other_article.id if field == "article_id" else other_version.id

    with pytest.raises(DBAPIError, match="claim identity fields are immutable"):
        async with db_session.begin_nested():
            await db_session.execute(
                update(Claim).where(Claim.id == claim.id).values({field: replacement})
            )


async def test_claim_verdict_can_be_updated(db_session) -> None:
    article, version = await _create_article_with_version(db_session)
    claim = await _create_claim(db_session, article, version, "6")
    await db_session.execute(
        update(Claim).where(Claim.id == claim.id).values(verdict=ClaimVerdict.SUPPORTED)
    )
    await db_session.flush()
    verdict = (
        await db_session.execute(select(Claim.verdict).where(Claim.id == claim.id))
    ).scalar_one()

    assert verdict == ClaimVerdict.SUPPORTED


async def test_claim_cannot_be_deleted(db_session) -> None:
    article, version = await _create_article_with_version(db_session)
    claim = await _create_claim(db_session, article, version, "7")

    with pytest.raises(DBAPIError, match="claim history is append-only"):
        async with db_session.begin_nested():
            await db_session.execute(delete(Claim).where(Claim.id == claim.id))


async def test_article_version_allows_valid_status_transition(db_session) -> None:
    _, version = await _create_article_with_version(db_session)
    await _approve_version(db_session, version)
    version.publication_status = PublicationStatus.SCHEDULED
    await db_session.flush()

    assert version.audit_status is AuditStatus.APPROVED
    assert version.publication_status is PublicationStatus.SCHEDULED


async def test_publication_gate_rejects_unapproved_version(db_session) -> None:
    _, version = await _create_article_with_version(db_session)
    version.audit_status = AuditStatus.PENDING_REVIEW
    await db_session.flush()
    version.publication_status = PublicationStatus.SCHEDULED

    with pytest.raises(DBAPIError, match="audit_status=approved"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_publication_gate_rejects_not_generated_version(db_session) -> None:
    _, version = await _create_article_with_version(
        db_session,
        production_status=ProductionStatus.PENDING,
    )
    await _approve_version(db_session, version)
    version.publication_status = PublicationStatus.SCHEDULED

    with pytest.raises(DBAPIError, match="production_status=generated"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_publication_gate_checks_simultaneous_status_updates(db_session) -> None:
    _, version = await _create_article_with_version(db_session)
    version.audit_status = AuditStatus.PENDING_REVIEW
    await db_session.flush()
    await _create_review_binding(
        db_session,
        version,
        decision=ReviewDecision.RETURNED,
    )

    with pytest.raises(DBAPIError, match="audit_status=approved"):
        async with db_session.begin_nested():
            await db_session.execute(
                update(ArticleVersion)
                .where(ArticleVersion.id == version.id)
                .values(
                    audit_status=AuditStatus.RETURNED,
                    publication_status=PublicationStatus.SCHEDULED,
                )
            )


async def test_publication_gate_accepts_simultaneous_approved_and_scheduled(
    db_session,
) -> None:
    _, version = await _create_article_with_version(db_session)
    version.audit_status = AuditStatus.PENDING_REVIEW
    await db_session.flush()
    await _create_review_binding(db_session, version)

    await db_session.execute(
        update(ArticleVersion)
        .where(ArticleVersion.id == version.id)
        .values(
            audit_status=AuditStatus.APPROVED,
            publication_status=PublicationStatus.SCHEDULED,
        )
    )
    await db_session.flush()
    await db_session.refresh(version)

    assert version.audit_status is AuditStatus.APPROVED
    assert version.publication_status is PublicationStatus.SCHEDULED


async def test_article_version_cannot_be_deleted(db_session) -> None:
    _, version = await _create_article_with_version(db_session)

    with pytest.raises(DBAPIError, match="article version history is append-only"):
        async with db_session.begin_nested():
            await db_session.execute(delete(ArticleVersion).where(ArticleVersion.id == version.id))


async def test_source_snapshot_is_immutable(db_session) -> None:
    article, _ = await _create_article_with_version(db_session)
    source = SourceDocument(
        article_id=article.id,
        title="原始来源",
        publisher="测试机构",
        source_url="https://example.com/source",
        canonical_url="https://example.com/source",
        published_at=datetime.now(UTC),
        fetched_at=datetime.now(UTC),
        source_tier="professional",
        raw_text="原始文本",
        content_hash="5" * 64,
    )
    db_session.add(source)
    await db_session.flush()
    source.raw_text = "修改后的文本"

    with pytest.raises(DBAPIError, match="source snapshot is immutable"):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_quality_report_history_cannot_be_deleted(db_session) -> None:
    article, version = await _create_article_with_version(db_session)
    report = QualityReport(
        article_id=article.id,
        article_version_id=version.id,
        run_no=1,
        snapshot_hash=HASH_A,
        status="passed",
        rule_version="qa-v1",
        summary="通过",
        started_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
    )
    db_session.add(report)
    await db_session.flush()

    with pytest.raises(DBAPIError, match="quality report history is append-only"):
        async with db_session.begin_nested():
            await db_session.execute(delete(QualityReport).where(QualityReport.id == report.id))


async def test_quality_finding_cannot_reference_report_from_another_article(
    db_session,
) -> None:
    article_one, version_one = await _create_article_with_version(db_session)
    article_two, _ = await _create_article_with_version(db_session)
    report_one = QualityReport(
        article_id=article_one.id,
        article_version_id=version_one.id,
        run_no=1,
        snapshot_hash=HASH_A,
        status="passed",
        rule_version="qa-v1",
        summary="通过",
        started_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
    )
    db_session.add(report_one)
    await db_session.flush()
    invalid_finding = QualityFinding(
        article_id=article_two.id,
        quality_report_id=report_one.id,
        claim_id=None,
        claim_evidence_id=None,
        location={},
        details={},
        category="cross_article",
        severity="warning",
        message="跨文章报告",
        recommended_action="拒绝",
    )
    db_session.add(invalid_finding)

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_quality_finding_evidence_must_belong_to_linked_claim(
    db_session,
) -> None:
    article, version = await _create_article_with_version(db_session)
    source = await _create_source(db_session, article, "8")
    claim_one = await _create_claim(db_session, article, version, "9")
    claim_two = await _create_claim(db_session, article, version, "a")
    evidence_for_claim_two = ClaimEvidence(
        article_id=article.id,
        claim_id=claim_two.id,
        source_document_id=source.id,
        evidence_text="来源原文-8",
        source_locator={},
        relation=EvidenceRelation.SUPPORTS,
        verification_note="仅属于第二个主张",
    )
    report = QualityReport(
        article_id=article.id,
        article_version_id=version.id,
        run_no=1,
        snapshot_hash=HASH_A,
        status="conditional",
        rule_version="qa-v1",
        summary="警告",
        started_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
    )
    db_session.add_all([evidence_for_claim_two, report])
    await db_session.flush()
    invalid_finding = QualityFinding(
        article_id=article.id,
        quality_report_id=report.id,
        claim_id=claim_one.id,
        claim_evidence_id=evidence_for_claim_two.id,
        location={},
        details={},
        category="cross_claim_evidence",
        severity="warning",
        message="证据不属于该主张",
        recommended_action="拒绝",
    )
    db_session.add(invalid_finding)

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.flush()


async def test_review_history_cannot_be_deleted(db_session) -> None:
    article, version = await _create_article_with_version(db_session)
    report = QualityReport(
        article_id=article.id,
        article_version_id=version.id,
        run_no=1,
        snapshot_hash=HASH_A,
        status="passed",
        rule_version="qa-v1",
        summary="通过",
        started_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
    )
    db_session.add(report)
    await db_session.flush()
    review = Review(
        article_id=article.id,
        article_version_id=version.id,
        snapshot_hash=HASH_A,
        quality_report_id=report.id,
        decision="approved",
        reviewer="测试审核人",
        reason="审核通过",
    )
    db_session.add(review)
    await db_session.flush()

    with pytest.raises(DBAPIError, match="review history is append-only"):
        async with db_session.begin_nested():
            await db_session.execute(delete(Review).where(Review.id == review.id))


async def test_audit_history_cannot_be_deleted(db_session) -> None:
    _, version = await _create_article_with_version(db_session)
    audit = AuditEvent(
        actor="测试审核人",
        entity_type="article_version",
        entity_id=version.id,
        action="approved",
        details={},
    )
    db_session.add(audit)
    await db_session.flush()

    with pytest.raises(DBAPIError, match="audit history is append-only"):
        async with db_session.begin_nested():
            await db_session.execute(delete(AuditEvent).where(AuditEvent.id == audit.id))


async def test_foreign_keys_never_use_cascade_delete(db_session) -> None:
    connection = await db_session.connection()

    def collect_foreign_keys(sync_connection):
        inspector = inspect(sync_connection)
        return {
            table_name: inspector.get_foreign_keys(table_name)
            for table_name in inspector.get_table_names()
            if table_name != "alembic_version"
        }

    foreign_keys = await connection.run_sync(collect_foreign_keys)
    assert all(
        foreign_key.get("options", {}).get("ondelete") != "CASCADE"
        for table_foreign_keys in foreign_keys.values()
        for foreign_key in table_foreign_keys
    )


async def test_status_columns_are_stored_as_lowercase_enum_values(db_session) -> None:
    _, version = await _create_article_with_version(db_session)
    row = (
        await db_session.execute(
            select(ArticleVersion.production_status).where(ArticleVersion.id == version.id)
        )
    ).scalar_one()

    assert row == ProductionStatus.GENERATED
    assert row.value == "generated"
