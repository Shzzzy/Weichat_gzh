import asyncio
import hashlib
import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from wechat_ops.domain.statuses import AuditStatus, ProductionStatus, PublicationStatus
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import Article, ArticleVersion
from wechat_ops.models.job import Job, JobStatus
from wechat_ops.models.notification import NotificationDelivery, NotificationEvent

PREVIOUS_HEAD = "d7c1e4a9b2f3"


def _run_alembic(database_url: str, action: str, revision: str = "head") -> None:
    previous_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = database_url
    try:
        config = Config("alembic.ini")
        operation = getattr(command, action)
        operation(config, revision)
    finally:
        if previous_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_url


async def _create_temporary_database(source_url: str) -> tuple[str, str, str]:
    parsed = make_url(source_url)
    database_name = f"wechat_ops_notification_{uuid4().hex[:12]}"
    admin_url = parsed.set(database="postgres")
    temporary_url = parsed.set(database=database_name).render_as_string(
        hide_password=False
    )
    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with admin_engine.connect() as connection:
            await connection.execute(text(f'CREATE DATABASE "{database_name}"'))
    finally:
        await admin_engine.dispose()
    return database_name, admin_url, temporary_url


async def _drop_temporary_database(admin_url: str, database_name: str) -> None:
    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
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
            await connection.execute(text(f'DROP DATABASE IF EXISTS "{database_name}"'))
    finally:
        await admin_engine.dispose()


async def test_migration_preserves_legacy_rows_through_upgrade_downgrade_upgrade(
    migrated_database: str,
) -> None:
    database_name, admin_url, temporary_url = await _create_temporary_database(
        migrated_database
    )
    legacy_id = uuid4()
    try:
        await asyncio.to_thread(_run_alembic, temporary_url, "upgrade", PREVIOUS_HEAD)
        engine = create_async_engine(temporary_url)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        """
                        INSERT INTO notification_deliveries (
                            id,
                            article_version_id,
                            event_type,
                            snapshot_hash,
                            channel,
                            status,
                            attempt_count,
                            provider_message_id,
                            last_error,
                            sent_at,
                            created_at,
                            updated_at
                        )
                        VALUES (
                            :id,
                            NULL,
                            'legacy.review.sent',
                            NULL,
                            'feishu',
                            'sent',
                            2,
                            'legacy-message',
                            'legacy-error',
                            now(),
                            now(),
                            now()
                        )
                        """
                    ),
                    {"id": legacy_id},
                )
        finally:
            await engine.dispose()

        await asyncio.to_thread(_run_alembic, temporary_url, "upgrade", "head")
        engine = create_async_engine(temporary_url)
        try:
            async with engine.connect() as connection:
                row = (
                    await connection.execute(
                        text(
                            """
                            SELECT
                                event_type,
                                channel,
                                status::text,
                                attempt_count,
                                provider_message_id,
                                last_error,
                                event_id,
                                target_key,
                                job_id,
                                legacy_unbound
                            FROM notification_deliveries
                            WHERE id = :id
                            """
                        ),
                        {"id": legacy_id},
                    )
                ).one()
                event_table_exists = await connection.scalar(
                    text(
                        """
                        SELECT to_regclass('notification_events') IS NOT NULL
                        """
                    )
                )
        finally:
            await engine.dispose()

        assert row.event_type == "legacy.review.sent"
        assert row.channel == "feishu"
        assert row.status == "sent"
        assert row.attempt_count == 2
        assert row.provider_message_id == "legacy-message"
        assert row.last_error == "legacy-error"
        assert row.event_id is None
        assert row.target_key is None
        assert row.job_id is None
        assert row.legacy_unbound is True
        assert event_table_exists is True

        await asyncio.to_thread(_run_alembic, temporary_url, "downgrade", PREVIOUS_HEAD)
        engine = create_async_engine(temporary_url)
        try:
            async with engine.connect() as connection:
                row = (
                    await connection.execute(
                        text(
                            """
                            SELECT
                                event_type,
                                channel,
                                status::text,
                                attempt_count,
                                provider_message_id,
                                last_error
                            FROM notification_deliveries
                            WHERE id = :id
                            """
                        ),
                        {"id": legacy_id},
                    )
                ).one()
                columns = {
                    column
                    for column in (
                        await connection.execute(
                            text(
                                """
                                SELECT column_name
                                FROM information_schema.columns
                                WHERE table_schema = current_schema()
                                  AND table_name = 'notification_deliveries'
                                """
                            )
                        )
                    ).scalars()
                }
                event_table_exists = await connection.scalar(
                    text(
                        """
                        SELECT to_regclass('notification_events') IS NOT NULL
                        """
                    )
                )
        finally:
            await engine.dispose()

        assert row.event_type == "legacy.review.sent"
        assert row.provider_message_id == "legacy-message"
        assert "event_id" not in columns
        assert "job_id" not in columns
        assert "legacy_unbound" not in columns
        assert event_table_exists is False

        await asyncio.to_thread(_run_alembic, temporary_url, "upgrade", "head")
        engine = create_async_engine(temporary_url)
        try:
            async with engine.connect() as connection:
                row = (
                    await connection.execute(
                        text(
                            """
                            SELECT legacy_unbound, event_id, job_id
                            FROM notification_deliveries
                            WHERE id = :id
                            """
                        ),
                        {"id": legacy_id},
                    )
                ).one()
        finally:
            await engine.dispose()
        assert row.legacy_unbound is True
        assert row.event_id is None
        assert row.job_id is None
    finally:
        await _drop_temporary_database(admin_url, database_name)


async def test_downgrade_refuses_to_drop_new_notification_data(
    migrated_database: str,
) -> None:
    database_name, admin_url, temporary_url = await _create_temporary_database(
        migrated_database
    )
    try:
        await asyncio.to_thread(_run_alembic, temporary_url, "upgrade", "head")
        engine = create_async_engine(temporary_url)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with session_factory() as session:
                async with session.begin():
                    account = AccountProfile(name=f"迁移保护账号-{uuid4()}")
                    session.add(account)
                    await session.flush()
                    article = Article(account_id=account.id)
                    session.add(article)
                    await session.flush()
                    snapshot_hash = hashlib.sha256(b"migration").hexdigest()
                    version = ArticleVersion(
                        article_id=article.id,
                        version_no=1,
                        title="迁移保护",
                        summary="",
                        markdown_body="正文",
                        rendered_html="",
                        disclosure="",
                        snapshot_hash=snapshot_hash,
                        render_hash=hashlib.sha256(b"render").hexdigest(),
                        renderer_version="test",
                        production_status=ProductionStatus.GENERATED,
                        audit_status=AuditStatus.NOT_SUBMITTED,
                        publication_status=PublicationStatus.NOT_ENTERED,
                        created_by="migration-test",
                    )
                    session.add(version)
                    await session.flush()
                    article.current_version_id = version.id
                    event = NotificationEvent(
                        event_id=uuid4(),
                        event_type="article.review_pending",
                        idempotency_key=f"migration:{uuid4()}",
                        article_id=article.id,
                        article_version_id=version.id,
                        snapshot_hash=snapshot_hash,
                        source_entity_type="quality_report",
                        source_entity_id=uuid4(),
                        occurred_at=datetime.now(UTC),
                        payload={"title": "迁移保护"},
                    )
                    session.add(event)
                    await session.flush()
                    delivery_id = uuid4()
                    job = Job(
                        id=uuid4(),
                        job_type="notification_delivery",
                        status=JobStatus.QUEUED,
                        idempotency_key=(
                            f"notification:{event.event_id}:feishu_default"
                        ),
                        article_id=article.id,
                        article_version_id=version.id,
                        payload={"notification_delivery_id": str(delivery_id)},
                        max_attempts=3,
                    )
                    session.add(job)
                    await session.flush()
                    session.add(
                        NotificationDelivery(
                            id=delivery_id,
                            event_id=event.event_id,
                            channel="feishu_webhook",
                            target_key="feishu_default",
                            job_id=job.id,
                            legacy_unbound=False,
                        )
                    )
        finally:
            await engine.dispose()

        with pytest.raises(Exception, match="without losing"):
            await asyncio.to_thread(
                _run_alembic,
                temporary_url,
                "downgrade",
                PREVIOUS_HEAD,
            )

        engine = create_async_engine(temporary_url)
        try:
            async with engine.connect() as connection:
                event_count = await connection.scalar(
                    text("SELECT count(*) FROM notification_events")
                )
                delivery_count = await connection.scalar(
                    text("SELECT count(*) FROM notification_deliveries")
                )
                revision = await connection.scalar(
                    text("SELECT version_num FROM alembic_version")
                )
        finally:
            await engine.dispose()

        assert event_count == 1
        assert delivery_count >= 1
        assert revision == "f4a8c2d1e6b7"
    finally:
        await _drop_temporary_database(admin_url, database_name)
