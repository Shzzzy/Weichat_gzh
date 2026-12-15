import hashlib
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from wechat_ops.domain.statuses import AuditStatus, ProductionStatus, PublicationStatus
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import Article, ArticleVersion
from wechat_ops.models.job import Job, JobStatus
from wechat_ops.models.notification import (
    NotificationDelivery,
    NotificationEvent,
    NotificationEventType,
    NotificationStatus,
)

HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_BAD = "f" * 64


class SubjectData:
    def __init__(self, *, article_id: UUID, version_id: UUID, snapshot_hash: str) -> None:
        self.article_id = article_id
        self.version_id = version_id
        self.snapshot_hash = snapshot_hash


async def _create_subject(
    session_factory,
    *,
    snapshot_hash: str = HASH_A,
    version_no: int = 1,
) -> SubjectData:
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"通知 Schema 账号-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            version = ArticleVersion(
                article_id=article.id,
                version_no=version_no,
                title="通知 Schema 测试",
                summary="摘要",
                markdown_body="正文",
                rendered_html="",
                disclosure="",
                snapshot_hash=snapshot_hash,
                render_hash=hashlib.sha256(b"render").hexdigest(),
                renderer_version="test",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="notification-schema-test",
            )
            session.add(version)
            await session.flush()
            article.current_version_id = version.id
            await session.flush()
        return SubjectData(
            article_id=article.id,
            version_id=version.id,
            snapshot_hash=snapshot_hash,
        )


def _event(
    subject: SubjectData,
    *,
    key: str | None = None,
    event_type: NotificationEventType | str = NotificationEventType.ARTICLE_REVIEW_PENDING,
    article_id: UUID | None = None,
    article_version_id: UUID | None = None,
    snapshot_hash: str | None = None,
    payload: dict[str, object] | None = None,
) -> NotificationEvent:
    resolved_type = (
        event_type.value if isinstance(event_type, NotificationEventType) else event_type
    )
    return NotificationEvent(
        event_id=uuid4(),
        event_type=resolved_type,
        idempotency_key=key or f"event:{uuid4()}",
        article_id=article_id or subject.article_id,
        article_version_id=(
            subject.version_id
            if article_version_id is None
            else article_version_id
        ),
        snapshot_hash=(
            subject.snapshot_hash if snapshot_hash is None else snapshot_hash
        ),
        source_entity_type="quality_report",
        source_entity_id=uuid4(),
        occurred_at=datetime.now(UTC),
        payload_version=1,
        payload=payload or {"title": "通知 Schema 测试"},
    )


def _delivery_bundle(
    event: NotificationEvent,
    *,
    target_key: str = "feishu_default",
    job_type: str = "notification_delivery",
    idempotency_key: str | None = None,
    payload: dict[str, object] | None = None,
) -> tuple[NotificationDelivery, Job]:
    delivery_id = uuid4()
    job_id = uuid4()
    delivery = NotificationDelivery(
        id=delivery_id,
        event_id=event.event_id,
        channel="feishu_webhook",
        target_key=target_key,
        job_id=job_id,
        legacy_unbound=False,
    )
    job = Job(
        id=job_id,
        job_type=job_type,
        status=JobStatus.QUEUED,
        idempotency_key=idempotency_key
        or f"notification:{event.event_id}:{target_key}",
        article_id=event.article_id,
        article_version_id=event.article_version_id,
        payload=payload
        if payload is not None
        else {"notification_delivery_id": str(delivery.id)},
        max_attempts=5,
    )
    return delivery, job


async def _persist_event_and_job(
    session,
    event: NotificationEvent,
    job: Job | None = None,
) -> None:
    session.add(event)
    await session.flush()
    if job is not None:
        session.add(job)
        await session.flush()


async def test_notification_event_accepts_valid_version_event(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(subject)
        async with session_factory() as session:
            async with session.begin():
                session.add(event)
        async with session_factory() as session:
            stored = await session.get(NotificationEvent, event.event_id)
        assert stored is not None
        assert stored.article_id == subject.article_id
        assert stored.article_version_id == subject.version_id
        assert stored.snapshot_hash == HASH_A
        assert stored.payload == {"title": "通知 Schema 测试"}
    finally:
        await engine.dispose()


async def test_duplicate_event_idempotency_key_is_rejected(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        key = f"duplicate-{uuid4()}"
        async with session_factory() as session:
            async with session.begin():
                session.add(_event(subject, key=key))
        with pytest.raises(DBAPIError):
            async with session_factory() as session:
                async with session.begin():
                    session.add(_event(subject, key=key))
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("version_present", "snapshot_present"),
    [(False, False), (True, False), (False, True)],
)
async def test_normal_event_requires_version_and_snapshot(
    migrated_database: str,
    version_present: bool,
    snapshot_present: bool,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(
            subject,
            article_version_id=subject.version_id if version_present else uuid4(),
            snapshot_hash=HASH_A if snapshot_present else HASH_BAD,
        )
        if not version_present:
            event.article_version_id = None
        if not snapshot_present:
            event.snapshot_hash = None
        with pytest.raises(DBAPIError):
            async with session_factory() as session:
                async with session.begin():
                    session.add(event)
    finally:
        await engine.dispose()


async def test_event_rejects_cross_article_version(migrated_database: str) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        first = await _create_subject(session_factory)
        second = await _create_subject(session_factory, snapshot_hash=HASH_B)
        event = _event(
            first,
            article_id=first.article_id,
            article_version_id=second.version_id,
            snapshot_hash=HASH_B,
        )
        with pytest.raises(DBAPIError):
            async with session_factory() as session:
                async with session.begin():
                    session.add(event)
    finally:
        await engine.dispose()


async def test_event_rejects_snapshot_mismatch(migrated_database: str) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(subject, snapshot_hash=HASH_BAD)
        with pytest.raises(DBAPIError, match="snapshot_hash"):
            async with session_factory() as session:
                async with session.begin():
                    session.add(event)
    finally:
        await engine.dispose()


async def test_generation_failed_terminal_allows_null_version(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(
            subject,
            event_type=NotificationEventType.GENERATION_FAILED_TERMINAL,
            article_version_id=uuid4(),
            snapshot_hash=HASH_BAD,
            payload={"job_id": str(uuid4()), "error_code": "terminal"},
        )
        event.article_version_id = None
        event.snapshot_hash = None
        async with session_factory() as session:
            async with session.begin():
                session.add(event)
        assert event.article_id == subject.article_id
    finally:
        await engine.dispose()


async def test_generation_failed_terminal_still_requires_article(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(
            subject,
            event_type=NotificationEventType.GENERATION_FAILED_TERMINAL,
        )
        event.article_version_id = None
        event.snapshot_hash = None
        event.article_id = None  # type: ignore[assignment]
        with pytest.raises(DBAPIError):
            async with session_factory() as session:
                async with session.begin():
                    session.add(event)
    finally:
        await engine.dispose()


async def test_invalid_event_type_is_rejected(migrated_database: str) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(subject, event_type="invalid.event")
        with pytest.raises(DBAPIError):
            async with session_factory() as session:
                async with session.begin():
                    session.add(event)
    finally:
        await engine.dispose()


async def test_notification_event_is_immutable(migrated_database: str) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(subject)
        async with session_factory() as session:
            async with session.begin():
                session.add(event)
        with pytest.raises(DBAPIError, match="immutable"):
            async with session_factory() as session:
                async with session.begin():
                    await session.execute(
                        update(NotificationEvent)
                        .where(NotificationEvent.event_id == event.event_id)
                        .values(payload={"changed": True})
                    )
        with pytest.raises(DBAPIError, match="append-only"):
            async with session_factory() as session:
                async with session.begin():
                    await session.execute(
                        delete(NotificationEvent).where(
                            NotificationEvent.event_id == event.event_id
                        )
                    )
    finally:
        await engine.dispose()


async def test_delivery_and_job_are_created_with_matching_identity(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(subject)
        delivery, job = _delivery_bundle(event)
        async with session_factory() as session:
            async with session.begin():
                await _persist_event_and_job(session, event, job)
                session.add(delivery)
        async with session_factory() as session:
            stored_delivery = await session.get(NotificationDelivery, delivery.id)
            stored_job = await session.get(Job, job.id)
        assert stored_delivery is not None
        assert stored_job is not None
        assert stored_delivery.event_id == event.event_id
        assert stored_delivery.job_id == job.id
        assert stored_job.payload == {"notification_delivery_id": str(delivery.id)}
    finally:
        await engine.dispose()


async def test_duplicate_event_target_delivery_is_rejected(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(subject)
        first_delivery, first_job = _delivery_bundle(event)
        second_delivery, second_job = _delivery_bundle(event)
        async with session_factory() as session:
            async with session.begin():
                await _persist_event_and_job(session, event, first_job)
                session.add(first_delivery)
        with pytest.raises(DBAPIError):
            async with session_factory() as session:
                async with session.begin():
                    await _persist_event_and_job(session, event, second_job)
                    session.add(second_delivery)
    finally:
        await engine.dispose()


async def test_new_delivery_requires_job_link(migrated_database: str) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(subject)
        delivery = NotificationDelivery(
            event_id=event.event_id,
            channel="feishu_webhook",
            target_key="feishu_default",
            job_id=None,
            legacy_unbound=False,
        )
        with pytest.raises(DBAPIError):
            async with session_factory() as session:
                async with session.begin():
                    await _persist_event_and_job(session, event)
                    session.add(delivery)
    finally:
        await engine.dispose()


async def test_delivery_requires_notification_job_type(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(subject)
        delivery, job = _delivery_bundle(
            event,
            job_type="wrong_job_type",
        )
        with pytest.raises(
            DBAPIError,
            match="notification delivery job_type must be notification_delivery",
        ):
            async with session_factory() as session:
                async with session.begin():
                    await _persist_event_and_job(session, event, job)
                    session.add(delivery)
    finally:
        await engine.dispose()


async def test_notification_job_without_delivery_is_rejected_at_commit(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        job = Job(
            id=uuid4(),
            job_type="notification_delivery",
            status=JobStatus.QUEUED,
            idempotency_key=f"notification:orphan:{uuid4()}",
            article_id=subject.article_id,
            article_version_id=subject.version_id,
            payload={},
            max_attempts=3,
        )
        with pytest.raises(
            DBAPIError,
            match="requires matching delivery in the same transaction",
        ):
            async with session_factory() as session:
                async with session.begin():
                    session.add(job)
                    await session.flush()
    finally:
        await engine.dispose()


async def test_delivery_requires_exact_job_idempotency_key(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(subject)
        delivery, job = _delivery_bundle(
            event,
            idempotency_key=f"wrong:{uuid4()}",
        )
        with pytest.raises(
            DBAPIError,
            match="job idempotency_key does not match",
        ):
            async with session_factory() as session:
                async with session.begin():
                    await _persist_event_and_job(session, event, job)
                    session.add(delivery)
    finally:
        await engine.dispose()


async def test_delivery_job_payload_only_contains_delivery_id(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(subject)
        delivery, job = _delivery_bundle(event)
        job.payload = {
            "notification_delivery_id": str(delivery.id),
            "webhook_url": "https://open.feishu.cn/forbidden",
            "markdown_body": "不应保存的完整正文",
        }
        with pytest.raises(
            DBAPIError,
            match="payload must only contain notification_delivery_id",
        ):
            async with session_factory() as session:
                async with session.begin():
                    await _persist_event_and_job(session, event, job)
                    session.add(delivery)
    finally:
        await engine.dispose()


async def test_legacy_unbound_row_is_preserved_without_fake_links(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        legacy = NotificationDelivery(
            article_version_id=subject.version_id,
            event_type="legacy.review.sent",
            snapshot_hash=subject.snapshot_hash,
            channel="feishu",
            status=NotificationStatus.SENT,
            attempt_count=2,
            provider_message_id="legacy-message",
            last_error=None,
            legacy_unbound=True,
        )
        async with session_factory() as session:
            async with session.begin():
                session.add(legacy)
        async with session_factory() as session:
            stored = await session.get(NotificationDelivery, legacy.id)
        assert stored is not None
        assert stored.legacy_unbound is True
        assert stored.event_id is None
        assert stored.target_key is None
        assert stored.job_id is None
        assert stored.event_type == "legacy.review.sent"
        assert stored.status is NotificationStatus.SENT
    finally:
        await engine.dispose()


async def test_delivery_results_can_change_but_identity_is_immutable(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        subject = await _create_subject(session_factory)
        event = _event(subject)
        delivery, job = _delivery_bundle(event)
        async with session_factory() as session:
            async with session.begin():
                await _persist_event_and_job(session, event, job)
                session.add(delivery)
        async with session_factory() as session:
            async with session.begin():
                stored = await session.get(NotificationDelivery, delivery.id)
                assert stored is not None
                stored.provider_message_id = "message-1"
                stored.http_status = 200
                stored.response_code = "0"
                stored.last_error = None
                stored.sent_at = datetime.now(UTC)
        with pytest.raises(DBAPIError, match="immutable"):
            async with session_factory() as session:
                async with session.begin():
                    await session.execute(
                        update(NotificationDelivery)
                        .where(NotificationDelivery.id == delivery.id)
                        .values(target_key="other-target")
                    )
        with pytest.raises(DBAPIError, match="immutable"):
            async with session_factory() as session:
                async with session.begin():
                    await session.execute(
                        update(NotificationDelivery)
                        .where(NotificationDelivery.id == delivery.id)
                        .values(channel="other-channel")
                    )
    finally:
        await engine.dispose()


async def test_notification_schema_constraints_exist(migrated_database: str) -> None:
    from sqlalchemy import inspect

    engine = create_async_engine(migrated_database)
    try:
        async with engine.connect() as connection:
            schema = await connection.run_sync(
                lambda sync: {
                    "event_columns": {
                        column["name"]
                        for column in inspect(sync).get_columns("notification_events")
                    },
                    "delivery_columns": {
                        column["name"]
                        for column in inspect(sync).get_columns("notification_deliveries")
                    },
                    "delivery_uniques": {
                        constraint["name"]
                        for constraint in inspect(sync).get_unique_constraints(
                            "notification_deliveries"
                        )
                    },
                    "event_uniques": {
                        constraint["name"]
                        for constraint in inspect(sync).get_unique_constraints(
                            "notification_events"
                        )
                    },
                }
            )
    finally:
        await engine.dispose()

    assert {
        "event_id",
        "event_type",
        "idempotency_key",
        "article_id",
        "article_version_id",
        "snapshot_hash",
        "source_entity_type",
        "source_entity_id",
        "occurred_at",
        "payload_version",
        "payload",
        "created_at",
    } == schema["event_columns"]
    assert {
        "event_id",
        "channel",
        "target_key",
        "job_id",
        "provider_message_id",
        "http_status",
        "response_code",
        "last_error",
        "sent_at",
        "legacy_unbound",
    }.issubset(schema["delivery_columns"])
    assert "uq_notification_deliveries_event_target" in schema["delivery_uniques"]
    assert "uq_notification_deliveries_job_id" in schema["delivery_uniques"]
    assert "uq_notification_events_idempotency_key" in schema["event_uniques"]
