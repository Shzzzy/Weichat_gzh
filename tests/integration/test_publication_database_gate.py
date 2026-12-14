import asyncio
import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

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


class PublicationData:
    def __init__(
        self,
        *,
        article_id,
        version_id,
        report_id,
        review_id,
        snapshot_hash,
    ) -> None:
        self.article_id = article_id
        self.version_id = version_id
        self.report_id = report_id
        self.review_id = review_id
        self.snapshot_hash = snapshot_hash


async def _create_publication_data(
    session_factory,
    *,
    with_review: bool = True,
    report_status: QualityReportStatus = QualityReportStatus.PASSED,
    warning_count: int = 0,
) -> PublicationData:
    body = "研究显示，约60%的猫会踩奶。"
    snapshot_hash = hashlib.sha256(body.encode()).hexdigest()
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"发布门禁测试账号-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                title="发布门禁测试",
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
                created_by="publication-gate-test",
            )
            session.add(version)
            await session.flush()
            article.current_version_id = version.id
            report = QualityReport(
                article_id=article.id,
                article_version_id=version.id,
                run_no=1,
                snapshot_hash=snapshot_hash,
                status=report_status,
                rule_version="qa-v1",
                summary="通过",
                started_at=datetime.now(UTC),
                completed_at=datetime.now(UTC),
                model_metadata={},
            )
            session.add(report)
            await session.flush()
            warning_ids: list[str] = []
            for index in range(warning_count):
                warning = QualityFinding(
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
                session.add(warning)
                await session.flush()
                warning_ids.append(str(warning.id))
            review_id = None
            if with_review:
                review = Review(
                    article_id=article.id,
                    article_version_id=version.id,
                    snapshot_hash=snapshot_hash,
                    quality_report_id=report.id,
                    decision=ReviewDecision.APPROVED,
                    reviewer="发布门禁审核人",
                    reason="通过",
                    acknowledged_finding_ids=warning_ids,
                )
                session.add(review)
                await session.flush()
                review_id = review.id
                version.audit_status = AuditStatus.PENDING_REVIEW
                await session.flush()
                version.audit_status = AuditStatus.APPROVED
                await session.flush()
        return PublicationData(
            article_id=article.id,
            version_id=version.id,
            report_id=report.id,
            review_id=review_id,
            snapshot_hash=snapshot_hash,
        )


async def test_direct_sql_allows_complete_eligible_chain(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        async with session_factory() as session:
            async with session.begin():
                version = await session.get(ArticleVersion, data.version_id)
                assert version is not None
                version.publication_status = PublicationStatus.SCHEDULED
        async with session_factory() as session:
            status = await session.scalar(
                select(ArticleVersion.publication_status).where(
                    ArticleVersion.id == data.version_id
                )
            )
    finally:
        await engine.dispose()

    assert status is PublicationStatus.SCHEDULED


async def test_direct_sql_rejects_version_when_latest_qa_failed(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        async with session_factory() as session:
            async with session.begin():
                session.add(
                    QualityReport(
                        article_id=data.article_id,
                        article_version_id=data.version_id,
                        run_no=2,
                        snapshot_hash=data.snapshot_hash,
                        status=QualityReportStatus.FAILED,
                        rule_version="qa-v1",
                        summary="最新核查失败",
                        started_at=datetime.now(UTC),
                        completed_at=datetime.now(UTC),
                        model_metadata={},
                    )
                )
        with pytest.raises(
            DBAPIError,
            match="publication eligibility failed: latest QA report is not passed or conditional",
        ):
            async with session_factory() as session:
                async with session.begin():
                    version = await session.get(ArticleVersion, data.version_id)
                    assert version is not None
                    version.publication_status = PublicationStatus.SCHEDULED
    finally:
        await engine.dispose()


async def test_direct_sql_rejects_review_bound_to_old_qa_report(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        async with session_factory() as session:
            async with session.begin():
                session.add(
                    QualityReport(
                        article_id=data.article_id,
                        article_version_id=data.version_id,
                        run_no=2,
                        snapshot_hash=data.snapshot_hash,
                        status=QualityReportStatus.PASSED,
                        rule_version="qa-v1",
                        summary="新报告",
                        started_at=datetime.now(UTC),
                        completed_at=datetime.now(UTC),
                        model_metadata={},
                    )
                )
        with pytest.raises(
            DBAPIError,
            match="publication eligibility failed: review is not bound to latest QA report",
        ):
            async with session_factory() as session:
                async with session.begin():
                    version = await session.get(ArticleVersion, data.version_id)
                    assert version is not None
                    version.publication_status = PublicationStatus.SCHEDULED
    finally:
        await engine.dispose()


async def test_direct_sql_rejects_snapshot_mismatch(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        async with session_factory() as session:
            async with session.begin():
                session.add(
                    QualityReport(
                        article_id=data.article_id,
                        article_version_id=data.version_id,
                        run_no=2,
                        snapshot_hash="f" * 64,
                        status=QualityReportStatus.PASSED,
                        rule_version="qa-v1",
                        summary="快照不匹配",
                        started_at=datetime.now(UTC),
                        completed_at=datetime.now(UTC),
                        model_metadata={},
                    )
                )
        with pytest.raises(
            DBAPIError,
            match="publication eligibility failed: latest QA report snapshot_hash does not match",
        ):
            async with session_factory() as session:
                async with session.begin():
                    version = await session.get(ArticleVersion, data.version_id)
                    assert version is not None
                    version.publication_status = PublicationStatus.SCHEDULED
    finally:
        await engine.dispose()


async def test_direct_sql_rejects_non_current_version_publication(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        async with session_factory() as session:
            async with session.begin():
                article = await session.get(Article, data.article_id)
                assert article is not None
                new_current = ArticleVersion(
                    article_id=data.article_id,
                    version_no=2,
                    parent_version_id=data.version_id,
                    title="新当前版本",
                    summary="",
                    markdown_body="新正文",
                    rendered_html="",
                    disclosure="",
                    snapshot_hash="f" * 64,
                    render_hash="e" * 64,
                    renderer_version="test",
                    production_status=ProductionStatus.GENERATED,
                    audit_status=AuditStatus.NOT_SUBMITTED,
                    publication_status=PublicationStatus.NOT_ENTERED,
                    created_by="publication-gate-test",
                )
                session.add(new_current)
                await session.flush()
                article.current_version_id = new_current.id
        with pytest.raises(
            DBAPIError,
            match="publication eligibility failed: version is not article current version",
        ):
            async with session_factory() as session:
                async with session.begin():
                    version = await session.get(ArticleVersion, data.version_id)
                    assert version is not None
                    version.publication_status = PublicationStatus.SCHEDULED
    finally:
        await engine.dispose()


async def test_gate_rechecks_eligibility_when_scheduled_moves_to_publishing(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        async with session_factory() as session:
            async with session.begin():
                version = await session.get(ArticleVersion, data.version_id)
                assert version is not None
                version.publication_status = PublicationStatus.SCHEDULED
        async with session_factory() as session:
            async with session.begin():
                session.add(
                    QualityReport(
                        article_id=data.article_id,
                        article_version_id=data.version_id,
                        run_no=2,
                        snapshot_hash=data.snapshot_hash,
                        status=QualityReportStatus.BLOCKED,
                        rule_version="qa-v1",
                        summary="最新核查阻断",
                        started_at=datetime.now(UTC),
                        completed_at=datetime.now(UTC),
                        model_metadata={},
                    )
                )
        with pytest.raises(
            DBAPIError,
            match="publication eligibility failed: latest QA report is not passed or conditional",
        ):
            async with session_factory() as session:
                async with session.begin():
                    version = await session.get(ArticleVersion, data.version_id)
                    assert version is not None
                    version.publication_status = PublicationStatus.PUBLISHING
        async with session_factory() as session:
            status = await session.scalar(
                select(ArticleVersion.publication_status).where(
                    ArticleVersion.id == data.version_id
                )
            )
    finally:
        await engine.dispose()

    assert status is PublicationStatus.SCHEDULED


async def test_gate_allows_manual_handoff_and_confirmation_states(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        async with session_factory() as session:
            async with session.begin():
                version = await session.get(ArticleVersion, data.version_id)
                assert version is not None
                version.publication_status = (
                    PublicationStatus.MANUAL_HANDOFF_PENDING
                )
        async with session_factory() as session:
            async with session.begin():
                version = await session.get(ArticleVersion, data.version_id)
                assert version is not None
                version.publication_status = (
                    PublicationStatus.MANUAL_CONFIRMATION_PENDING
                )
        async with session_factory() as session:
            status = await session.scalar(
                select(ArticleVersion.publication_status).where(
                    ArticleVersion.id == data.version_id
                )
            )
    finally:
        await engine.dispose()

    assert status is PublicationStatus.MANUAL_CONFIRMATION_PENDING


async def test_gate_allows_fully_acknowledged_conditional_report(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(
            session_factory,
            report_status=QualityReportStatus.CONDITIONAL,
            warning_count=2,
        )
        async with session_factory() as session:
            async with session.begin():
                version = await session.get(ArticleVersion, data.version_id)
                assert version is not None
                version.publication_status = PublicationStatus.SCHEDULED
        async with session_factory() as session:
            status = await session.scalar(
                select(ArticleVersion.publication_status).where(
                    ArticleVersion.id == data.version_id
                )
            )
    finally:
        await engine.dispose()

    assert status is PublicationStatus.SCHEDULED


async def test_failed_publication_transition_does_not_partially_commit(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        async with session_factory() as session:
            async with session.begin():
                session.add(
                    QualityReport(
                        article_id=data.article_id,
                        article_version_id=data.version_id,
                        run_no=2,
                        snapshot_hash=data.snapshot_hash,
                        status=QualityReportStatus.FAILED,
                        rule_version="qa-v1",
                        summary="失败",
                        started_at=datetime.now(UTC),
                        completed_at=datetime.now(UTC),
                        model_metadata={},
                    )
                )
        with pytest.raises(DBAPIError):
            async with session_factory() as session:
                async with session.begin():
                    version = await session.get(ArticleVersion, data.version_id)
                    assert version is not None
                    version.publication_status = PublicationStatus.SCHEDULED
                    await session.flush()
                    await session.execute(
                        text(
                            "INSERT INTO quality_reports "
                            "(id, article_id, article_version_id, run_no, snapshot_hash, "
                            "status, rule_version, summary, started_at, model_metadata) "
                            "VALUES "
                            "(gen_random_uuid(), :article_id, :version_id, 2, :snapshot_hash, "
                            "'passed', 'qa-v1', '重复 run_no', now(), '{}'::jsonb)"
                        ),
                        {
                            "article_id": data.article_id,
                            "version_id": data.version_id,
                            "snapshot_hash": data.snapshot_hash,
                        },
                    )
        async with session_factory() as session:
            status = await session.scalar(
                select(ArticleVersion.publication_status).where(
                    ArticleVersion.id == data.version_id
                )
            )
    finally:
        await engine.dispose()

    assert status is PublicationStatus.NOT_ENTERED


async def _execute_in_new_transaction(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    backend_pid_ready: asyncio.Event,
    backend_pids: list[int],
    operation,
) -> BaseException | None:
    async with session_factory() as session:
        try:
            backend_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            assert backend_pid is not None
            backend_pids.append(int(backend_pid))
            backend_pid_ready.set()
            await operation(session)
            await session.commit()
            return None
        except BaseException as exc:
            await session.rollback()
            return exc


async def _wait_until_lock_wait(
    monitor: AsyncSession,
    *,
    backend_pid: int,
    waiter_task: asyncio.Task[BaseException | None],
    lock_types: tuple[str, ...] | None = None,
) -> None:
    deadline = asyncio.get_running_loop().time() + 5
    while asyncio.get_running_loop().time() < deadline:
        statement = """
            SELECT count(*)
            FROM pg_locks
            WHERE pid = :backend_pid
              AND NOT granted
        """
        parameters: dict[str, object] = {"backend_pid": backend_pid}
        if lock_types is not None:
            statement += " AND locktype = ANY(:lock_types)"
            parameters["lock_types"] = list(lock_types)
        waiting_count = await monitor.scalar(text(statement), parameters)
        if waiting_count:
            return
        if waiter_task.done():
            result = await waiter_task
            raise AssertionError(
                f"并发操作未进入预期锁等待: {result!r}"
            )
        await asyncio.sleep(0.01)
    raise TimeoutError("等待数据库锁超时")


async def test_concurrent_qa_report_insert_forces_publication_to_recheck(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database, pool_size=8)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        first_session = session_factory()
        first_transaction = await first_session.begin()
        monitor = session_factory()
        backend_pid_ready = asyncio.Event()
        backend_pids: list[int] = []
        waiter_task: asyncio.Task[BaseException | None] | None = None
        try:
            first_session.add(
                QualityReport(
                    article_id=data.article_id,
                    article_version_id=data.version_id,
                    run_no=2,
                    snapshot_hash=data.snapshot_hash,
                    status=QualityReportStatus.FAILED,
                    rule_version="qa-v1",
                    summary="并发失败报告",
                    started_at=datetime.now(UTC),
                    completed_at=datetime.now(UTC),
                    model_metadata={},
                )
            )
            await first_session.flush()

            async def enter_publication(session: AsyncSession) -> None:
                await session.execute(
                    update(ArticleVersion)
                    .where(ArticleVersion.id == data.version_id)
                    .values(publication_status=PublicationStatus.SCHEDULED)
                )

            waiter_task = asyncio.create_task(
                _execute_in_new_transaction(
                    session_factory,
                    backend_pid_ready=backend_pid_ready,
                    backend_pids=backend_pids,
                    operation=enter_publication,
                )
            )
            await asyncio.wait_for(backend_pid_ready.wait(), timeout=2)
            await asyncio.wait_for(
                _wait_until_lock_wait(
                    monitor,
                    backend_pid=backend_pids[0],
                    waiter_task=waiter_task,
                    lock_types=("advisory",),
                ),
                timeout=6,
            )

            await first_transaction.commit()
            result = await asyncio.wait_for(waiter_task, timeout=6)

            assert isinstance(result, DBAPIError)
            assert "latest QA report is not passed or conditional" in str(
                result.orig
            )
            async with session_factory() as verification:
                status = await verification.scalar(
                    select(ArticleVersion.publication_status).where(
                        ArticleVersion.id == data.version_id
                    )
                )
                latest_run_no = await verification.scalar(
                    select(QualityReport.run_no)
                    .where(QualityReport.article_version_id == data.version_id)
                    .order_by(QualityReport.run_no.desc())
                    .limit(1)
                )
            assert status is PublicationStatus.NOT_ENTERED
            assert latest_run_no == 2
        finally:
            if first_transaction.is_active:
                await first_transaction.rollback()
            if waiter_task is not None and not waiter_task.done():
                waiter_task.cancel()
                await asyncio.gather(waiter_task, return_exceptions=True)
            await first_session.close()
            await monitor.close()
    finally:
        await engine.dispose()


async def test_concurrent_review_commit_serializes_publication_transition(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database, pool_size=8)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory, with_review=False)
        first_session = session_factory()
        first_transaction = await first_session.begin()
        monitor = session_factory()
        backend_pid_ready = asyncio.Event()
        backend_pids: list[int] = []
        waiter_task: asyncio.Task[BaseException | None] | None = None
        try:
            first_session.add(
                Review(
                    article_id=data.article_id,
                    article_version_id=data.version_id,
                    snapshot_hash=data.snapshot_hash,
                    quality_report_id=data.report_id,
                    decision=ReviewDecision.APPROVED,
                    reviewer="并发发布审核人",
                    reason="通过",
                    acknowledged_finding_ids=[],
                )
            )
            await first_session.flush()
            version = await first_session.get(ArticleVersion, data.version_id)
            assert version is not None
            version.audit_status = AuditStatus.PENDING_REVIEW
            await first_session.flush()
            version.audit_status = AuditStatus.APPROVED
            await first_session.flush()

            async def enter_publication(session: AsyncSession) -> None:
                await session.execute(
                    update(ArticleVersion)
                    .where(ArticleVersion.id == data.version_id)
                    .values(publication_status=PublicationStatus.SCHEDULED)
                )

            waiter_task = asyncio.create_task(
                _execute_in_new_transaction(
                    session_factory,
                    backend_pid_ready=backend_pid_ready,
                    backend_pids=backend_pids,
                    operation=enter_publication,
                )
            )
            await asyncio.wait_for(backend_pid_ready.wait(), timeout=2)
            await asyncio.wait_for(
                _wait_until_lock_wait(
                    monitor,
                    backend_pid=backend_pids[0],
                    waiter_task=waiter_task,
                    lock_types=("transactionid", "tuple"),
                ),
                timeout=6,
            )

            await first_transaction.commit()
            result = await asyncio.wait_for(waiter_task, timeout=6)

            assert result is None
            async with session_factory() as verification:
                version = await verification.get(ArticleVersion, data.version_id)
                review_count = await verification.scalar(
                    select(Review.id).where(
                        Review.article_version_id == data.version_id
                    )
                )
            assert version is not None
            assert version.audit_status is AuditStatus.APPROVED
            assert version.publication_status is PublicationStatus.SCHEDULED
            assert review_count is not None
        finally:
            if first_transaction.is_active:
                await first_transaction.rollback()
            if waiter_task is not None and not waiter_task.done():
                waiter_task.cancel()
                await asyncio.gather(waiter_task, return_exceptions=True)
            await first_session.close()
            await monitor.close()
    finally:
        await engine.dispose()


async def test_concurrent_revision_forces_old_version_publication_to_fail(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database, pool_size=8)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        first_session = session_factory()
        first_transaction = await first_session.begin()
        monitor = session_factory()
        backend_pid_ready = asyncio.Event()
        backend_pids: list[int] = []
        waiter_task: asyncio.Task[BaseException | None] | None = None
        try:
            article = await first_session.scalar(
                select(Article)
                .where(Article.id == data.article_id)
                .with_for_update()
            )
            assert article is not None
            old_version = await first_session.scalar(
                select(ArticleVersion)
                .where(ArticleVersion.id == data.version_id)
                .with_for_update()
            )
            assert old_version is not None
            new_current = ArticleVersion(
                article_id=data.article_id,
                version_no=2,
                parent_version_id=old_version.id,
                title="并发修订版本",
                summary="",
                markdown_body="并发修订正文",
                rendered_html="",
                disclosure="",
                snapshot_hash="f" * 64,
                render_hash="e" * 64,
                renderer_version="test",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="publication-gate-concurrency",
            )
            first_session.add(new_current)
            await first_session.flush()
            article.current_version_id = new_current.id
            await first_session.flush()

            async def enter_publication(session: AsyncSession) -> None:
                await session.execute(
                    update(ArticleVersion)
                    .where(ArticleVersion.id == data.version_id)
                    .values(publication_status=PublicationStatus.SCHEDULED)
                )

            waiter_task = asyncio.create_task(
                _execute_in_new_transaction(
                    session_factory,
                    backend_pid_ready=backend_pid_ready,
                    backend_pids=backend_pids,
                    operation=enter_publication,
                )
            )
            await asyncio.wait_for(backend_pid_ready.wait(), timeout=2)
            await asyncio.wait_for(
                _wait_until_lock_wait(
                    monitor,
                    backend_pid=backend_pids[0],
                    waiter_task=waiter_task,
                    lock_types=("transactionid", "tuple"),
                ),
                timeout=6,
            )

            await first_transaction.commit()
            result = await asyncio.wait_for(waiter_task, timeout=6)

            assert isinstance(result, DBAPIError)
            assert "version is not article current version" in str(result.orig)
            async with session_factory() as verification:
                old_status = await verification.scalar(
                    select(ArticleVersion.publication_status).where(
                        ArticleVersion.id == data.version_id
                    )
                )
                current_version_id = await verification.scalar(
                    select(Article.current_version_id).where(
                        Article.id == data.article_id
                    )
                )
            assert old_status is PublicationStatus.NOT_ENTERED
            assert current_version_id != data.version_id
        finally:
            if first_transaction.is_active:
                await first_transaction.rollback()
            if waiter_task is not None and not waiter_task.done():
                waiter_task.cancel()
                await asyncio.gather(waiter_task, return_exceptions=True)
            await first_session.close()
            await monitor.close()
    finally:
        await engine.dispose()


async def test_publication_lock_first_makes_qa_insert_wait_then_recheck(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database, pool_size=8)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        publication_session = session_factory()
        publication_transaction = await publication_session.begin()
        monitor = session_factory()
        backend_pid_ready = asyncio.Event()
        backend_pids: list[int] = []
        qa_task: asyncio.Task[BaseException | None] | None = None
        try:
            await publication_session.execute(
                update(ArticleVersion)
                .where(ArticleVersion.id == data.version_id)
                .values(publication_status=PublicationStatus.SCHEDULED)
            )

            async def insert_failed_qa(session: AsyncSession) -> None:
                session.add(
                    QualityReport(
                        article_id=data.article_id,
                        article_version_id=data.version_id,
                        run_no=2,
                        snapshot_hash=data.snapshot_hash,
                        status=QualityReportStatus.FAILED,
                        rule_version="qa-v1",
                        summary="发布先锁后到达的失败报告",
                        started_at=datetime.now(UTC),
                        completed_at=datetime.now(UTC),
                        model_metadata={},
                    )
                )
                await session.flush()

            qa_task = asyncio.create_task(
                _execute_in_new_transaction(
                    session_factory,
                    backend_pid_ready=backend_pid_ready,
                    backend_pids=backend_pids,
                    operation=insert_failed_qa,
                )
            )
            await asyncio.wait_for(backend_pid_ready.wait(), timeout=2)
            await asyncio.wait_for(
                _wait_until_lock_wait(
                    monitor,
                    backend_pid=backend_pids[0],
                    waiter_task=qa_task,
                    lock_types=("advisory",),
                ),
                timeout=6,
            )

            await publication_transaction.commit()
            qa_result = await asyncio.wait_for(qa_task, timeout=6)
            assert qa_result is None

            async with session_factory() as verification:
                scheduled_status = await verification.scalar(
                    select(ArticleVersion.publication_status).where(
                        ArticleVersion.id == data.version_id
                    )
                )
                latest_run_no = await verification.scalar(
                    select(QualityReport.run_no)
                    .where(QualityReport.article_version_id == data.version_id)
                    .order_by(QualityReport.run_no.desc())
                    .limit(1)
                )
            assert scheduled_status is PublicationStatus.SCHEDULED
            assert latest_run_no == 2

            with pytest.raises(
                DBAPIError,
                match="latest QA report is not passed or conditional",
            ):
                async with session_factory() as session:
                    async with session.begin():
                        version = await session.get(ArticleVersion, data.version_id)
                        assert version is not None
                        version.publication_status = PublicationStatus.PUBLISHING
            async with session_factory() as verification:
                final_status = await verification.scalar(
                    select(ArticleVersion.publication_status).where(
                        ArticleVersion.id == data.version_id
                    )
                )
            assert final_status is PublicationStatus.SCHEDULED
        finally:
            if publication_transaction.is_active:
                await publication_transaction.rollback()
            if qa_task is not None and not qa_task.done():
                qa_task.cancel()
                await asyncio.gather(qa_task, return_exceptions=True)
            await publication_session.close()
            await monitor.close()
    finally:
        await engine.dispose()


async def test_publication_lock_first_makes_revision_wait_then_blocks_old_version(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database, pool_size=8)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        data = await _create_publication_data(session_factory)
        publication_session = session_factory()
        publication_transaction = await publication_session.begin()
        monitor = session_factory()
        backend_pid_ready = asyncio.Event()
        backend_pids: list[int] = []
        revision_task: asyncio.Task[BaseException | None] | None = None
        try:
            await publication_session.execute(
                update(ArticleVersion)
                .where(ArticleVersion.id == data.version_id)
                .values(publication_status=PublicationStatus.SCHEDULED)
            )

            async def revise_after_publication_lock(session: AsyncSession) -> None:
                article = await session.scalar(
                    select(Article)
                    .where(Article.id == data.article_id)
                    .with_for_update()
                )
                assert article is not None
                old_version = await session.scalar(
                    select(ArticleVersion)
                    .where(ArticleVersion.id == data.version_id)
                    .with_for_update()
                )
                assert old_version is not None
                new_version = ArticleVersion(
                    article_id=data.article_id,
                    version_no=2,
                    parent_version_id=old_version.id,
                    title="发布先锁后的修订",
                    summary="",
                    markdown_body="发布先锁后的修订正文",
                    rendered_html="",
                    disclosure="",
                    snapshot_hash="f" * 64,
                    render_hash="e" * 64,
                    renderer_version="test",
                    production_status=ProductionStatus.GENERATED,
                    audit_status=AuditStatus.NOT_SUBMITTED,
                    publication_status=PublicationStatus.NOT_ENTERED,
                    created_by="publication-gate-concurrency",
                )
                session.add(new_version)
                await session.flush()
                article.current_version_id = new_version.id
                await session.flush()

            revision_task = asyncio.create_task(
                _execute_in_new_transaction(
                    session_factory,
                    backend_pid_ready=backend_pid_ready,
                    backend_pids=backend_pids,
                    operation=revise_after_publication_lock,
                )
            )
            await asyncio.wait_for(backend_pid_ready.wait(), timeout=2)
            await asyncio.wait_for(
                _wait_until_lock_wait(
                    monitor,
                    backend_pid=backend_pids[0],
                    waiter_task=revision_task,
                    lock_types=("transactionid", "tuple"),
                ),
                timeout=6,
            )

            await publication_transaction.commit()
            revision_result = await asyncio.wait_for(revision_task, timeout=6)
            assert revision_result is None

            async with session_factory() as verification:
                article = await verification.get(Article, data.article_id)
                old_status = await verification.scalar(
                    select(ArticleVersion.publication_status).where(
                        ArticleVersion.id == data.version_id
                    )
                )
            assert article is not None
            assert article.current_version_id != data.version_id
            assert old_status is PublicationStatus.SCHEDULED

            with pytest.raises(
                DBAPIError,
                match="version is not article current version",
            ):
                async with session_factory() as session:
                    async with session.begin():
                        version = await session.get(ArticleVersion, data.version_id)
                        assert version is not None
                        version.publication_status = PublicationStatus.PUBLISHING
        finally:
            if publication_transaction.is_active:
                await publication_transaction.rollback()
            if revision_task is not None and not revision_task.done():
                revision_task.cancel()
                await asyncio.gather(revision_task, return_exceptions=True)
            await publication_session.close()
            await monitor.close()
    finally:
        await engine.dispose()
