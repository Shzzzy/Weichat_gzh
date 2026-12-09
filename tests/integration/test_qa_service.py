import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from wechat_ops.domain.statuses import AuditStatus, ProductionStatus, PublicationStatus
from wechat_ops.domain.versioning import ArticleSnapshot, compute_render_hash, compute_snapshot_hash
from wechat_ops.model_providers.fake import FakeBehavior, FakeModelProvider
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import (
    Article,
    ArticleVersion,
    ArticleVersionSource,
)
from wechat_ops.models.job import Job, JobEvent, JobStatus
from wechat_ops.models.quality import (
    Claim,
    ClaimEvidence,
    ClaimVerdict,
    EvidenceRelation,
    QualityFinding,
    QualityReport,
    QualityReportStatus,
    RiskLevel,
)
from wechat_ops.models.source import SourceDocument, SourceTier
from wechat_ops.qa.service import (
    ArticleQAService,
    ClaimedQAJob,
    QAJobLeaseLostError,
    QAResult,
)


class MutableClock:
    def __init__(self) -> None:
        self.value = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += timedelta(seconds=seconds)


def _extraction(*claims: dict[str, object]) -> dict[str, object]:
    return {"claims": list(claims)}


def _evidence(*matches: dict[str, object]) -> dict[str, object]:
    return {"matches": list(matches)}


def _claim(
    text: str,
    *,
    claim_type: str = "fact",
    risk_level: str = "low",
) -> dict[str, object]:
    return {
        "text": text,
        "claim_type": claim_type,
        "risk_level": risk_level,
    }


def _match(
    claim_index: int,
    source_index: int,
    quote: str,
    *,
    relation: str = "supports",
    numeric_consistent: bool = True,
    subject_consistent: bool = True,
    time_consistent: bool = True,
    conditions_consistent: bool = True,
) -> dict[str, object]:
    return {
        "claim_index": claim_index,
        "source_index": source_index,
        "relation": relation,
        "evidence_quote": quote,
        "reason": f"证据关系: {relation}",
        "numeric_consistent": numeric_consistent,
        "subject_consistent": subject_consistent,
        "time_consistent": time_consistent,
        "conditions_consistent": conditions_consistent,
    }


async def _create_version_with_sources(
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
                title="QA 测试文章",
                summary="质量核查",
                markdown_body=body,
                disclosure="",
                image_hashes=(),
                source_snapshot_hashes=tuple(source.content_hash for source in source_rows),
            )
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                title="QA 测试文章",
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
        return (
            article.id,
            version.id,
            version.snapshot_hash,
            tuple(source.id for source in source_rows),
        )


@pytest_asyncio.fixture
async def qa_environment(migrated_database: str):
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    clock = MutableClock()
    job_type = f"article-qa-test-{uuid4()}"
    try:
        yield session_factory, clock, job_type
    finally:
        await engine.dispose()


def _service(
    session_factory,
    *,
    job_type: str,
    clock: MutableClock,
    structured_responses: list[dict[str, object]],
    behaviors: list[FakeBehavior] | None = None,
    lease_seconds: float = 300,
    renewal_interval_seconds: float | None = None,
    service_cls: type[ArticleQAService] = ArticleQAService,
    provider: object | None = None,
    retry_base_seconds: int = 10,
) -> ArticleQAService:
    model_provider = provider or FakeModelProvider(
        structured_responses=structured_responses,
        behaviors=behaviors or [],
    )
    return service_cls(
        session_factory=session_factory,
        provider=model_provider,
        job_type=job_type,
        lease_seconds=lease_seconds,
        renewal_interval_seconds=renewal_interval_seconds,
        retry_base_seconds=retry_base_seconds,
        clock=clock,
    )


class DelayedStructuredProvider:
    def __init__(
        self,
        delegate: FakeModelProvider,
        *,
        delay_seconds: float,
        release: asyncio.Event | None = None,
        started: asyncio.Event | None = None,
    ) -> None:
        self._delegate = delegate
        self._delay_seconds = delay_seconds
        self._release = release
        self._started = started
        self._blocked_once = False

    async def generate_structured(self, request, output_model):
        if self._release is not None and not self._blocked_once:
            self._blocked_once = True
            if self._started is not None:
                self._started.set()
            await self._release.wait()
        else:
            await asyncio.sleep(self._delay_seconds)
        return await self._delegate.generate_structured(request, output_model)


class NoHeartbeatQAService(ArticleQAService):
    async def heartbeat(self, claim: ClaimedQAJob) -> bool:
        return False


async def _run_qa(service: ArticleQAService, article_id, version_id) -> QAResult:
    await service.enqueue(article_id, version_id)
    claim = await service.claim_next("qa-worker")
    assert claim is not None
    return await service.execute(claim)


async def test_extracts_claims_opinions_and_locations(qa_environment) -> None:
    session_factory, clock, job_type = qa_environment
    body = "## 行为观察\n\n研究显示，约60%的猫会在柔软表面踩奶。\n\n我认为踩奶非常可爱。"
    article_id, version_id, snapshot_hash, source_ids = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[
            ("研究记录显示，60%的猫会在柔软表面踩奶。", SourceTier.RESEARCH),
            ("另一项观察也记录约60%的猫出现踩奶行为。", SourceTier.PROFESSIONAL),
        ],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(
                _claim("约60%的猫会在柔软表面踩奶。", claim_type="numeric", risk_level="high"),
                _claim("我认为踩奶非常可爱。", claim_type="opinion", risk_level="low"),
            ),
            _evidence(
                _match(0, 0, "60%的猫会在柔软表面踩奶"),
                _match(0, 1, "约60%的猫出现踩奶行为"),
            ),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is QualityReportStatus.PASSED
    async with session_factory() as session:
        claims = (
            (
                await session.execute(
                    select(Claim)
                    .where(Claim.article_version_id == version_id)
                    .order_by(Claim.location["char_start"].as_integer())
                )
            )
            .scalars()
            .all()
        )
        report = await session.get(QualityReport, result.report_id)
    assert len(claims) == 2
    assert claims[0].claim_type.value == "numeric"
    assert claims[0].risk_level.value == "high"
    assert claims[0].verdict is ClaimVerdict.SUPPORTED
    assert claims[1].claim_type.value == "opinion"
    assert claims[1].verdict is ClaimVerdict.NOT_APPLICABLE
    assert all(claim.location["char_start"] >= 0 for claim in claims)
    assert report is not None
    assert report.article_id == article_id
    assert report.snapshot_hash == snapshot_hash


@pytest.mark.parametrize(
    ("matches", "expected_status", "expected_verdict"),
    [
        (
            [_match(0, 0, "60%的猫会踩奶")],
            QualityReportStatus.CONDITIONAL,
            ClaimVerdict.NEEDS_REVIEW,
        ),
        (
            [_match(0, 0, "60%的猫会踩奶", relation="partially_supports")],
            QualityReportStatus.BLOCKED,
            ClaimVerdict.PARTIALLY_SUPPORTED,
        ),
        (
            [_match(0, 0, "60%的猫会踩奶", relation="contradicts")],
            QualityReportStatus.BLOCKED,
            ClaimVerdict.CONFLICTED,
        ),
        (
            [],
            QualityReportStatus.BLOCKED,
            ClaimVerdict.UNVERIFIED,
        ),
        (
            [_match(0, 0, "不存在的证据片段")],
            QualityReportStatus.BLOCKED,
            ClaimVerdict.UNVERIFIED,
        ),
        (
            [_match(0, 0, "60%的猫会踩奶", numeric_consistent=False)],
            QualityReportStatus.BLOCKED,
            ClaimVerdict.PARTIALLY_SUPPORTED,
        ),
    ],
)
async def test_evidence_verdicts_and_blocking(
    qa_environment,
    matches,
    expected_status,
    expected_verdict,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "研究显示，60%的猫会踩奶。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[("研究显示，60%的猫会踩奶。", SourceTier.RESEARCH)],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="numeric", risk_level="high")),
            _evidence(*matches),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is expected_status
    async with session_factory() as session:
        claim = (
            await session.execute(select(Claim).where(Claim.article_version_id == version_id))
        ).scalar_one()
    assert claim.verdict is expected_verdict


async def test_source_conflict_blocks(qa_environment) -> None:
    session_factory, clock, job_type = qa_environment
    body = "60%的猫会踩奶。"
    article_id, version_id, _, source_ids = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[
            ("60%的猫会踩奶。", SourceTier.RESEARCH),
            ("研究并未发现60%的猫踩奶，实际比例低得多。", SourceTier.RESEARCH),
        ],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="numeric", risk_level="high")),
            _evidence(
                _match(0, 0, "60%的猫会踩奶"),
                _match(0, 1, "实际比例低得多", relation="contradicts"),
            ),
        ],
    )

    result = await _run_qa(service, article_id, version_id)
    assert result.status is QualityReportStatus.BLOCKED
    async with session_factory() as session:
        evidence_rows = (
            (
                await session.execute(
                    select(ClaimEvidence).where(
                        ClaimEvidence.claim_id.in_(
                            select(Claim.id).where(Claim.article_version_id == version_id)
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
    assert {row.relation for row in evidence_rows} == {
        EvidenceRelation.SUPPORTS,
        EvidenceRelation.CONTRADICTS,
    }
    assert {row.source_document_id for row in evidence_rows} == set(source_ids)


async def test_missing_source_blocks_high_risk_claim(qa_environment) -> None:
    session_factory, clock, job_type = qa_environment
    body = "这种药可以治疗猫的疾病。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="causal", risk_level="high")),
            _evidence(),
        ],
    )

    result = await _run_qa(service, article_id, version_id)
    assert result.status is QualityReportStatus.BLOCKED


async def test_duplicate_enqueue_and_effective_report_are_idempotent(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "猫在柔软表面踩奶。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[
            ("猫在柔软表面踩奶。", SourceTier.PROFESSIONAL),
            ("观察记录显示猫会在柔软表面踩奶。", SourceTier.RESEARCH),
        ],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body)),
            _evidence(
                _match(0, 0, "猫在柔软表面踩奶"),
                _match(0, 1, "猫会在柔软表面踩奶"),
            ),
        ],
    )

    first_job = await service.enqueue(article_id, version_id)
    second_job = await service.enqueue(article_id, version_id)
    assert first_job.id == second_job.id
    first_claim = await service.claim_next("worker-1")
    assert first_claim is not None
    first_result = await service.execute(first_claim)

    async with session_factory() as session:
        report_count = await session.scalar(
            select(func.count(QualityReport.id)).where(
                QualityReport.article_version_id == version_id
            )
        )
        job_count = await session.scalar(select(func.count(Job.id)).where(Job.job_type == job_type))
        event_count = await session.scalar(
            select(func.count(JobEvent.id)).where(JobEvent.job_id == first_job.id)
        )
    assert first_result.status is QualityReportStatus.PASSED
    assert report_count == 1
    assert job_count == 1
    assert event_count >= 3


async def test_task_failure_records_failed_report_and_retry(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "猫在柔软表面踩奶。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[("猫在柔软表面踩奶。", SourceTier.PROFESSIONAL)],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        behaviors=[FakeBehavior.RETRYABLE_FAILURE, FakeBehavior.SUCCESS],
        structured_responses=[
            _extraction(_claim(body)),
            _evidence(_match(0, 0, "猫在柔软表面踩奶")),
        ],
    )
    job = await service.enqueue(article_id, version_id)
    claim = await service.claim_next("worker-1")
    assert claim is not None

    failed = await service.execute(claim)

    assert failed.status is QualityReportStatus.FAILED
    async with session_factory() as session:
        stored_job = await session.get(Job, job.id)
        failed_report = await session.get(QualityReport, failed.report_id)
    assert stored_job is not None
    assert stored_job.status is JobStatus.FAILED_RETRYABLE
    assert failed_report is not None
    assert failed_report.status is QualityReportStatus.FAILED
    assert failed_report.error_message is not None


async def test_expired_lease_recovery_and_stale_worker_fencing(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "猫在柔软表面踩奶。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[("猫在柔软表面踩奶。", SourceTier.PROFESSIONAL)],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        lease_seconds=10,
        structured_responses=[
            _extraction(_claim(body)),
            _evidence(_match(0, 0, "猫在柔软表面踩奶")),
        ],
    )
    await service.enqueue(article_id, version_id)
    first = await service.claim_next("worker-1")
    assert first is not None
    clock.advance(11)
    second = await service.claim_next("worker-2")
    assert second is not None

    with pytest.raises(QAJobLeaseLostError):
        await service.execute(first)
    result = await service.execute(second)
    assert result.status in {
        QualityReportStatus.PASSED,
        QualityReportStatus.CONDITIONAL,
    }


async def test_new_version_does_not_reuse_old_qa_report(qa_environment) -> None:
    session_factory, clock, job_type = qa_environment
    body_one = "猫在柔软表面踩奶。"
    article_id, version_one, _, _ = await _create_version_with_sources(
        session_factory,
        body=body_one,
        sources=[
            ("猫在柔软表面踩奶。", SourceTier.PROFESSIONAL),
            ("观察记录显示猫会在柔软表面踩奶。", SourceTier.RESEARCH),
        ],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body_one)),
            _evidence(
                _match(0, 0, "猫在柔软表面踩奶"),
                _match(0, 1, "猫会在柔软表面踩奶"),
            ),
        ],
    )
    first = await _run_qa(service, article_id, version_one)

    async with session_factory() as session:
        article = await session.get(Article, article_id)
        assert article is not None
        source_ids = tuple(
            (
                await session.execute(
                    select(ArticleVersionSource.source_document_id).where(
                        ArticleVersionSource.article_version_id == version_one
                    )
                )
            )
            .scalars()
            .all()
        )
        sources = (
            (await session.execute(select(SourceDocument).where(SourceDocument.id.in_(source_ids))))
            .scalars()
            .all()
        )
        body_two = "所有猫都一定会在柔软表面踩奶。"
        snapshot_two = ArticleSnapshot(
            title="第二版 QA",
            summary="第二版",
            markdown_body=body_two,
            disclosure="",
            image_hashes=(),
            source_snapshot_hashes=tuple(sorted(source.content_hash for source in sources)),
        )
        version_two = ArticleVersion(
            article_id=article_id,
            version_no=2,
            parent_version_id=version_one,
            title="第二版 QA",
            summary="第二版",
            markdown_body=body_two,
            rendered_html="",
            disclosure="",
            snapshot_hash=compute_snapshot_hash(snapshot_two),
            render_hash=compute_render_hash("", "t04-unrendered"),
            renderer_version="t04-unrendered",
            production_status=ProductionStatus.GENERATED,
            audit_status=AuditStatus.NOT_SUBMITTED,
            publication_status=PublicationStatus.NOT_ENTERED,
            created_by="test",
        )
        session.add(version_two)
        await session.flush()
        for index, source_id in enumerate(source_ids, start=1):
            session.add(
                ArticleVersionSource(
                    article_id=article_id,
                    article_version_id=version_two.id,
                    source_document_id=source_id,
                    ordinal=index,
                )
            )
        article.current_version_id = version_two.id
        version_two_id = version_two.id

    reports = await service.list_reports(article_id, version_two_id)
    assert reports == []
    assert first.version_id == version_one


async def test_non_supporting_evidence_blocks_high_risk_claim(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "研究证明所有猫都一定会踩奶。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[
            (
                "研究样本中只有部分猫出现踩奶行为，不能推广到所有猫。",
                SourceTier.RESEARCH,
            )
        ],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="causal", risk_level="high")),
            _evidence(
                _match(
                    0,
                    0,
                    "不能推广到所有猫",
                    relation="does_not_support",
                )
            ),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is QualityReportStatus.BLOCKED
    async with session_factory() as session:
        claim = (
            await session.execute(select(Claim).where(Claim.article_version_id == version_id))
        ).scalar_one()
        evidence_relation = await session.scalar(
            select(ClaimEvidence.relation).where(ClaimEvidence.claim_id == claim.id)
        )
    assert claim.verdict is ClaimVerdict.UNSUPPORTED
    assert evidence_relation is EvidenceRelation.DOES_NOT_SUPPORT


async def test_low_risk_missing_evidence_warns_without_blocking(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "有些猫喜欢在柔软表面停留。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="fact", risk_level="low")),
            _evidence(),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is QualityReportStatus.CONDITIONAL


async def test_medical_claim_marked_low_is_escalated_and_traced(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "这种药可以治疗猫的疾病。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[
            ("临床记录指出这种药可以治疗猫的疾病。", SourceTier.RESEARCH),
            ("专业指南也说明这种药可用于治疗猫的疾病。", SourceTier.PROFESSIONAL),
        ],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="causal", risk_level="low")),
            _evidence(
                _match(0, 0, "这种药可以治疗猫的疾病"),
                _match(0, 1, "这种药可用于治疗猫的疾病"),
            ),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is QualityReportStatus.CONDITIONAL
    async with session_factory() as session:
        claim = (
            await session.execute(
                select(Claim).where(Claim.article_version_id == version_id)
            )
        ).scalar_one()
        findings = (
            await session.execute(
                select(QualityFinding).where(
                    QualityFinding.quality_report_id == result.report_id
                )
            )
        ).scalars().all()
    assert claim.risk_level is RiskLevel.HIGH
    escalation = next(
        finding for finding in findings if finding.category == "risk_escalation"
    )
    assert escalation.details["model_risk_level"] == "low"
    assert escalation.details["final_risk_level"] == "high"
    assert escalation.details["reasons"]
    assert "medical_risk" in {finding.category for finding in findings}


async def test_medical_dose_with_only_low_reliability_source_blocks(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "布洛芬的推荐剂量是每公斤5毫克。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[("论坛帖子称布洛芬的推荐剂量是每公斤5毫克。", SourceTier.OTHER)],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="numeric", risk_level="low")),
            _evidence(_match(0, 0, "布洛芬的推荐剂量是每公斤5毫克")),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is QualityReportStatus.BLOCKED
    async with session_factory() as session:
        claim = (
            await session.execute(
                select(Claim).where(Claim.article_version_id == version_id)
            )
        ).scalar_one()
    assert claim.risk_level is RiskLevel.HIGH
    assert claim.verdict is ClaimVerdict.UNVERIFIED


async def test_medical_claim_with_single_reliable_source_needs_review(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "这种处方药可以治疗猫的感染。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[("专业指南说明这种处方药可以治疗猫的感染。", SourceTier.RESEARCH)],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="causal", risk_level="low")),
            _evidence(_match(0, 0, "这种处方药可以治疗猫的感染")),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is QualityReportStatus.CONDITIONAL
    async with session_factory() as session:
        claim = (
            await session.execute(
                select(Claim).where(Claim.article_version_id == version_id)
            )
        ).scalar_one()
    assert claim.risk_level is RiskLevel.HIGH
    assert claim.verdict is ClaimVerdict.NEEDS_REVIEW


async def test_absolute_research_conclusion_marked_low_blocks(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "这项研究证明所有猫都一定会踩奶。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[
            ("这项研究观察到部分猫出现踩奶行为。", SourceTier.RESEARCH),
            ("重复研究也仅记录部分猫出现该行为。", SourceTier.PROFESSIONAL),
        ],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="behavior", risk_level="low")),
            _evidence(
                _match(0, 0, "这项研究观察到部分猫出现踩奶行为"),
                _match(0, 1, "重复研究也仅记录部分猫出现该行为"),
            ),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is QualityReportStatus.BLOCKED
    async with session_factory() as session:
        claim = (
            await session.execute(
                select(Claim).where(Claim.article_version_id == version_id)
            )
        ).scalar_one()
        categories = set(
            (
                await session.execute(
                    select(QualityFinding.category).where(
                        QualityFinding.quality_report_id == result.report_id
                    )
                )
            ).scalars().all()
        )
    assert claim.risk_level is RiskLevel.HIGH
    assert {"risk_escalation", "overgeneralization"}.issubset(categories)


async def test_ordinary_low_risk_knowledge_is_not_escalated(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "有些猫喜欢在柔软表面停留。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="fact", risk_level="low")),
            _evidence(),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is QualityReportStatus.CONDITIONAL
    async with session_factory() as session:
        claim = (
            await session.execute(
                select(Claim).where(Claim.article_version_id == version_id)
            )
        ).scalar_one()
        escalation_count = await session.scalar(
            select(func.count(QualityFinding.id)).where(
                QualityFinding.quality_report_id == result.report_id,
                QualityFinding.category == "risk_escalation",
            )
        )
    assert claim.risk_level is RiskLevel.LOW
    assert escalation_count == 0


async def test_causal_claim_marked_low_gets_medium_risk_floor(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "紧张会导致猫持续躲藏。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="causal", risk_level="low")),
            _evidence(),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is QualityReportStatus.BLOCKED
    async with session_factory() as session:
        claim = (
            await session.execute(
                select(Claim).where(Claim.article_version_id == version_id)
            )
        ).scalar_one()
    assert claim.risk_level is RiskLevel.MEDIUM


async def test_single_reliable_source_still_requires_review(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "研究显示，60%的猫会踩奶。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[
            ("研究显示，60%的猫会踩奶。", SourceTier.RESEARCH),
            ("论坛转述称60%的猫会踩奶。", SourceTier.OTHER),
        ],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="numeric", risk_level="high")),
            _evidence(
                _match(0, 0, "60%的猫会踩奶"),
                _match(0, 1, "论坛转述称60%的猫会踩奶"),
            ),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is QualityReportStatus.CONDITIONAL
    async with session_factory() as session:
        claim = (
            await session.execute(
                select(Claim).where(Claim.article_version_id == version_id)
            )
        ).scalar_one()
    assert claim.verdict is ClaimVerdict.NEEDS_REVIEW


async def test_overgeneralized_research_conclusion_is_reported(
    qa_environment,
) -> None:
    session_factory, clock, job_type = qa_environment
    body = "这项研究证明所有猫都一定会踩奶。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[
            ("这项研究只观察到部分猫出现踩奶行为。", SourceTier.RESEARCH),
            ("重复观察也仅记录部分猫出现该行为。", SourceTier.PROFESSIONAL),
        ],
    )
    service = _service(
        session_factory,
        job_type=job_type,
        clock=clock,
        structured_responses=[
            _extraction(_claim(body, claim_type="behavior", risk_level="high")),
            _evidence(
                _match(0, 0, "只观察到部分猫出现踩奶行为"),
                _match(0, 1, "仅记录部分猫出现该行为"),
            ),
        ],
    )

    result = await _run_qa(service, article_id, version_id)

    assert result.status is QualityReportStatus.BLOCKED
    async with session_factory() as session:
        categories = (
            (
                await session.execute(
                    select(QualityFinding.category).where(
                        QualityFinding.quality_report_id == result.report_id
                    )
                )
            )
            .scalars()
            .all()
        )
    assert "overgeneralization" in categories


async def test_auto_renewal_allows_long_qa_and_stops_afterward(
    qa_environment,
) -> None:
    session_factory, _, _ = qa_environment
    body = "研究显示，60%的猫会踩奶。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[
            ("研究显示，60%的猫会踩奶。", SourceTier.RESEARCH),
            ("另一项研究记录60%的猫出现踩奶行为。", SourceTier.PROFESSIONAL),
        ],
    )
    provider = DelayedStructuredProvider(
        FakeModelProvider(
            structured_responses=[
                _extraction(_claim(body, claim_type="numeric", risk_level="high")),
                _evidence(
                    _match(0, 0, "60%的猫会踩奶"),
                    _match(0, 1, "60%的猫出现踩奶行为"),
                ),
            ]
        ),
        delay_seconds=0.08,
    )
    service = ArticleQAService(
        session_factory=session_factory,
        provider=provider,
        job_type=f"qa-auto-renew-{uuid4()}",
        lease_seconds=0.15,
        renewal_interval_seconds=0.03,
        clock=lambda: datetime.now(UTC),
    )
    await service.enqueue(article_id, version_id)
    claim = await service.claim_next("qa-worker")
    assert claim is not None

    result = await service.execute(claim)

    assert result.status is QualityReportStatus.PASSED
    assert service.active_renewal_task_count == 0
    await asyncio.sleep(0.1)
    assert service.active_renewal_task_count == 0


async def test_lease_loss_prevents_qa_report_commit(qa_environment) -> None:
    session_factory, _, _ = qa_environment
    body = "猫在柔软表面踩奶。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[("猫在柔软表面踩奶。", SourceTier.PROFESSIONAL)],
    )
    provider = DelayedStructuredProvider(
        FakeModelProvider(
            structured_responses=[
                _extraction(_claim(body)),
                _evidence(_match(0, 0, "猫在柔软表面踩奶")),
            ]
        ),
        delay_seconds=0.1,
    )
    service = NoHeartbeatQAService(
        session_factory=session_factory,
        provider=provider,
        job_type=f"qa-no-renew-{uuid4()}",
        lease_seconds=0.05,
        renewal_interval_seconds=0.01,
        clock=lambda: datetime.now(UTC),
    )
    await service.enqueue(article_id, version_id)
    claim = await service.claim_next("qa-worker")
    assert claim is not None

    with pytest.raises(QAJobLeaseLostError):
        await service.execute(claim)

    async with session_factory() as session:
        claim_count = await session.scalar(
            select(func.count(Claim.id)).where(Claim.article_version_id == version_id)
        )
    assert claim_count == 0
    assert service.active_renewal_task_count == 0


async def test_second_worker_takeover_fences_old_qa_worker(
    qa_environment,
) -> None:
    session_factory, _, _ = qa_environment
    body = "猫在柔软表面踩奶。"
    article_id, version_id, _, _ = await _create_version_with_sources(
        session_factory,
        body=body,
        sources=[("猫在柔软表面踩奶。", SourceTier.PROFESSIONAL)],
    )
    release = asyncio.Event()
    started = asyncio.Event()
    provider = DelayedStructuredProvider(
        FakeModelProvider(
            structured_responses=[
                _extraction(_claim(body)),
                _evidence(_match(0, 0, "猫在柔软表面踩奶")),
            ]
        ),
        delay_seconds=0,
        release=release,
        started=started,
    )
    job_type = f"qa-takeover-{uuid4()}"
    first_service = NoHeartbeatQAService(
        session_factory=session_factory,
        provider=provider,
        job_type=job_type,
        lease_seconds=0.5,
        renewal_interval_seconds=0.05,
        clock=lambda: datetime.now(UTC),
    )
    second_service = ArticleQAService(
        session_factory=session_factory,
        provider=provider,
        job_type=job_type,
        lease_seconds=2,
        renewal_interval_seconds=0.2,
        clock=lambda: datetime.now(UTC),
    )
    await first_service.enqueue(article_id, version_id)
    first_claim = await first_service.claim_next("worker-1")
    assert first_claim is not None
    first_execution = asyncio.create_task(first_service.execute(first_claim))
    await asyncio.wait_for(started.wait(), timeout=2)

    await asyncio.sleep(0.55)
    second_claim = await second_service.claim_next("worker-2")
    assert second_claim is not None
    result = await second_service.execute(second_claim)
    release.set()
    with pytest.raises(QAJobLeaseLostError):
        await first_execution

    assert result.status is QualityReportStatus.PASSED
    async with session_factory() as session:
        claims = (
            (await session.execute(select(Claim).where(Claim.article_version_id == version_id)))
            .scalars()
            .all()
        )
    assert len(claims) == 1
    assert first_service.active_renewal_task_count == 0
