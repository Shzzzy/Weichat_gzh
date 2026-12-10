import asyncio
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import uuid4

import pytest_asyncio
from alembic.config import Config
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from alembic import command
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


class ConcurrencyData:
    def __init__(
        self,
        *,
        article_id,
        version_id,
        report_id,
        warning_ids,
    ) -> None:
        self.article_id = article_id
        self.version_id = version_id
        self.report_id = report_id
        self.warning_ids = warning_ids


async def _create_conditional_data(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    warning_count: int = 1,
) -> ConcurrencyData:
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"并发测试账号-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                parent_version_id=None,
                title="并发审核测试",
                summary="摘要",
                markdown_body="正文",
                rendered_html="<p>正文</p>",
                disclosure="",
                snapshot_hash=HASH_A,
                render_hash=HASH_B,
                renderer_version="test",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="concurrency-test",
            )
            session.add(version)
            await session.flush()
            article.current_version_id = version.id
            report = QualityReport(
                article_id=article.id,
                article_version_id=version.id,
                run_no=1,
                snapshot_hash=HASH_A,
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
            await session.flush()
            return ConcurrencyData(
                article_id=article.id,
                version_id=version.id,
                report_id=report.id,
                warning_ids=warning_ids,
            )


def _review(
    data: ConcurrencyData,
    *,
    acknowledged_finding_ids: list[str] | None = None,
) -> Review:
    return Review(
        article_id=data.article_id,
        article_version_id=data.version_id,
        snapshot_hash=HASH_A,
        quality_report_id=data.report_id,
        decision=ReviewDecision.APPROVED,
        reviewer="并发测试审核人",
        reason="并发审核",
        acknowledged_finding_ids=acknowledged_finding_ids or [],
    )


def _finding(data: ConcurrencyData) -> QualityFinding:
    return QualityFinding(
        article_id=data.article_id,
        quality_report_id=data.report_id,
        claim_id=None,
        claim_evidence_id=None,
        location={"paragraph": 99},
        details={},
        category="concurrent-warning",
        severity=QualitySeverity.WARNING,
        message="并发新增警告",
        recommended_action="人工确认",
    )


def _assert_trigger_gate_error(
    result: BaseException | None,
    expected_message: str,
) -> None:
    assert isinstance(result, DBAPIError)
    assert result.orig is not None
    assert getattr(result.orig, "sqlstate", None) == "P0001"
    assert expected_message in str(result.orig)


async def _execute_in_new_transaction(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    ready: asyncio.Event,
    backend_pids: list[int],
    operation: Callable[[AsyncSession], Awaitable[None]],
) -> BaseException | None:
    async with session_factory() as session:
        try:
            backend_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            assert backend_pid is not None
            backend_pids.append(int(backend_pid))
            ready.set()
            await operation(session)
            await session.commit()
            return None
        except BaseException as exc:
            await session.rollback()
            return exc


async def _wait_until_advisory_lock_wait(
    monitor: AsyncSession,
    *,
    backend_pid: int,
    waiter_task: asyncio.Task[BaseException | None],
) -> None:
    deadline = asyncio.get_running_loop().time() + 5
    while asyncio.get_running_loop().time() < deadline:
        waiting_count = await monitor.scalar(
            text(
                """
                SELECT count(*)
                FROM pg_locks
                WHERE pid = :backend_pid
                  AND locktype = 'advisory'
                  AND NOT granted
                """
            ),
            {"backend_pid": backend_pid},
        )
        if waiting_count:
            return
        if waiter_task.done():
            result = await waiter_task
            raise AssertionError(
                f"并发操作未进入 advisory lock 等待: {result!r}"
            )
        await asyncio.sleep(0.01)
    raise TimeoutError("等待 advisory lock 超时")


def _upgrade_database(database_url: str) -> None:
    previous_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = database_url
    try:
        command.upgrade(Config("alembic.ini"), "head")
    finally:
        if previous_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_url


@pytest_asyncio.fixture(scope="module")
async def concurrency_environment(migrated_database: str):
    source_url = make_url(migrated_database)
    database_name = f"wechat_ops_review_concurrency_{uuid4().hex[:12]}"
    admin_url = source_url.set(database="postgres")
    temporary_url = source_url.set(database=database_name)
    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    async with admin_engine.connect() as connection:
        await connection.execute(text(f'CREATE DATABASE "{database_name}"'))
    await admin_engine.dispose()

    temporary_database_url = temporary_url.render_as_string(hide_password=False)
    await asyncio.to_thread(_upgrade_database, temporary_database_url)
    engine = create_async_engine(temporary_database_url, pool_size=8)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield session_factory
    finally:
        await engine.dispose()
        admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        async with admin_engine.connect() as connection:
            await connection.execute(
                text(
                    """
                    SELECT pg_terminate_backend(pid)
                    FROM pg_stat_activity
                    WHERE datname = :database_name
                      AND pid <> pg_backend_pid()
                    """
                ),
                {"database_name": database_name},
            )
            await connection.execute(
                text(f'DROP DATABASE IF EXISTS "{database_name}"')
            )
        await admin_engine.dispose()


async def test_finding_lock_first_forces_review_to_see_late_warning(
    concurrency_environment,
) -> None:
    session_factory = concurrency_environment
    data = await _create_conditional_data(session_factory)
    session_a = session_factory()
    transaction_a = await session_a.begin()
    monitor = session_factory()
    ready = asyncio.Event()
    backend_pids: list[int] = []
    waiter_task: asyncio.Task[BaseException | None] | None = None
    review = _review(
        data,
        acknowledged_finding_ids=[str(finding_id) for finding_id in data.warning_ids],
    )
    try:
        session_a.add(_finding(data))
        await session_a.flush()
        async def insert_review(session: AsyncSession) -> None:
            session.add(review)
            await session.flush()

        waiter_task = asyncio.create_task(
            _execute_in_new_transaction(
                session_factory,
                ready=ready,
                backend_pids=backend_pids,
                operation=insert_review,
            )
        )
        await asyncio.wait_for(ready.wait(), timeout=2)
        pid_b = backend_pids[0]
        await asyncio.wait_for(
            _wait_until_advisory_lock_wait(
                monitor,
                backend_pid=pid_b,
                waiter_task=waiter_task,
            ),
            timeout=6,
        )

        await transaction_a.commit()
        result = await asyncio.wait_for(waiter_task, timeout=6)

        _assert_trigger_gate_error(
            result,
            "approved conditional review must acknowledge every WARNING Finding",
        )
        async with session_factory() as verification:
            review_count = await verification.scalar(
                select(Review.id).where(Review.id == review.id)
            )
        assert review_count is None
    finally:
        if transaction_a.is_active:
            await transaction_a.rollback()
        if waiter_task is not None and not waiter_task.done():
            waiter_task.cancel()
            await asyncio.gather(waiter_task, return_exceptions=True)
        await session_a.close()
        await monitor.close()


async def test_review_lock_first_blocks_late_warning_finding(
    concurrency_environment,
) -> None:
    session_factory = concurrency_environment
    data = await _create_conditional_data(session_factory)
    session_a = session_factory()
    transaction_a = await session_a.begin()
    monitor = session_factory()
    ready = asyncio.Event()
    backend_pids: list[int] = []
    waiter_task: asyncio.Task[BaseException | None] | None = None
    review = _review(
        data,
        acknowledged_finding_ids=[str(finding_id) for finding_id in data.warning_ids],
    )
    try:
        session_a.add(review)
        await session_a.flush()
        async def insert_warning(session: AsyncSession) -> None:
            session.add(_finding(data))
            await session.flush()

        waiter_task = asyncio.create_task(
            _execute_in_new_transaction(
                session_factory,
                ready=ready,
                backend_pids=backend_pids,
                operation=insert_warning,
            )
        )
        await asyncio.wait_for(ready.wait(), timeout=2)
        pid_b = backend_pids[0]
        await asyncio.wait_for(
            _wait_until_advisory_lock_wait(
                monitor,
                backend_pid=pid_b,
                waiter_task=waiter_task,
            ),
            timeout=6,
        )

        await transaction_a.commit()
        result = await asyncio.wait_for(waiter_task, timeout=6)

        _assert_trigger_gate_error(
            result,
            "reviewed quality finding history is immutable",
        )
        async with session_factory() as verification:
            warning_ids = (
                await verification.execute(
                    select(QualityFinding.id).where(
                        QualityFinding.quality_report_id == data.report_id,
                        QualityFinding.severity == QualitySeverity.WARNING,
                    )
                )
            ).scalars().all()
        assert set(warning_ids) == set(data.warning_ids)
    finally:
        if transaction_a.is_active:
            await transaction_a.rollback()
        if waiter_task is not None and not waiter_task.done():
            waiter_task.cancel()
            await asyncio.gather(waiter_task, return_exceptions=True)
        await session_a.close()
        await monitor.close()


async def test_report_update_lock_first_makes_review_validate_final_status(
    concurrency_environment,
) -> None:
    session_factory = concurrency_environment
    data = await _create_conditional_data(session_factory)
    session_a = session_factory()
    transaction_a = await session_a.begin()
    monitor = session_factory()
    ready = asyncio.Event()
    backend_pids: list[int] = []
    waiter_task: asyncio.Task[BaseException | None] | None = None
    review = _review(
        data,
        acknowledged_finding_ids=[str(finding_id) for finding_id in data.warning_ids],
    )
    try:
        await session_a.execute(
            update(QualityReport)
            .where(QualityReport.id == data.report_id)
            .values(status=QualityReportStatus.BLOCKED)
        )
        async def insert_review(session: AsyncSession) -> None:
            session.add(review)
            await session.flush()

        waiter_task = asyncio.create_task(
            _execute_in_new_transaction(
                session_factory,
                ready=ready,
                backend_pids=backend_pids,
                operation=insert_review,
            )
        )
        await asyncio.wait_for(ready.wait(), timeout=2)
        pid_b = backend_pids[0]
        await asyncio.wait_for(
            _wait_until_advisory_lock_wait(
                monitor,
                backend_pid=pid_b,
                waiter_task=waiter_task,
            ),
            timeout=6,
        )

        await transaction_a.commit()
        result = await asyncio.wait_for(waiter_task, timeout=6)

        _assert_trigger_gate_error(
            result,
            "approved review requires passed or conditional quality report",
        )
        async with session_factory() as verification:
            status = await verification.scalar(
                select(QualityReport.status).where(
                    QualityReport.id == data.report_id
                )
            )
            stored_review_id = await verification.scalar(
                select(Review.id).where(Review.id == review.id)
            )
        assert status is QualityReportStatus.BLOCKED
        assert stored_review_id is None
    finally:
        if transaction_a.is_active:
            await transaction_a.rollback()
        if waiter_task is not None and not waiter_task.done():
            waiter_task.cancel()
            await asyncio.gather(waiter_task, return_exceptions=True)
        await session_a.close()
        await monitor.close()


async def test_review_lock_first_blocks_report_status_update(
    concurrency_environment,
) -> None:
    session_factory = concurrency_environment
    data = await _create_conditional_data(session_factory)
    session_a = session_factory()
    transaction_a = await session_a.begin()
    monitor = session_factory()
    ready = asyncio.Event()
    backend_pids: list[int] = []
    waiter_task: asyncio.Task[BaseException | None] | None = None
    review = _review(
        data,
        acknowledged_finding_ids=[str(finding_id) for finding_id in data.warning_ids],
    )
    try:
        session_a.add(review)
        await session_a.flush()
        async def update_report(session: AsyncSession) -> None:
            await session.execute(
                update(QualityReport)
                .where(QualityReport.id == data.report_id)
                .values(status=QualityReportStatus.BLOCKED)
            )

        waiter_task = asyncio.create_task(
            _execute_in_new_transaction(
                session_factory,
                ready=ready,
                backend_pids=backend_pids,
                operation=update_report,
            )
        )
        await asyncio.wait_for(ready.wait(), timeout=2)
        pid_b = backend_pids[0]
        await asyncio.wait_for(
            _wait_until_advisory_lock_wait(
                monitor,
                backend_pid=pid_b,
                waiter_task=waiter_task,
            ),
            timeout=6,
        )

        await transaction_a.commit()
        result = await asyncio.wait_for(waiter_task, timeout=6)

        _assert_trigger_gate_error(
            result,
            "reviewed quality report is immutable",
        )
        async with session_factory() as verification:
            status = await verification.scalar(
                select(QualityReport.status).where(
                    QualityReport.id == data.report_id
                )
            )
        assert status is QualityReportStatus.CONDITIONAL
    finally:
        if transaction_a.is_active:
            await transaction_a.rollback()
        if waiter_task is not None and not waiter_task.done():
            waiter_task.cancel()
            await asyncio.gather(waiter_task, return_exceptions=True)
        await session_a.close()
        await monitor.close()
