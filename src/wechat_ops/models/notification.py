from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from wechat_ops.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_type


class NotificationStatus(StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"


class NotificationEventType(StrEnum):
    ARTICLE_REVIEW_PENDING = "article.review_pending"
    REVIEW_APPROVED = "review.approved"
    REVIEW_RETURNED = "review.returned"
    REVIEW_REJECTED = "review.rejected"
    QA_BLOCKED = "qa.blocked"
    QA_FAILED = "qa.failed"
    GENERATION_FAILED_TERMINAL = "generation.failed_terminal"


class NotificationEvent(Base):
    """不可变业务事件 Outbox；投递状态由关联的 Job 决定。"""

    __tablename__ = "notification_events"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key",
            name="uq_notification_events_idempotency_key",
        ),
        ForeignKeyConstraint(
            ["article_id", "article_version_id"],
            ["article_versions.article_id", "article_versions.id"],
            name="fk_notification_events_article_version_same_article",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "event_type IN ("
            "'article.review_pending',"
            "'review.approved',"
            "'review.returned',"
            "'review.rejected',"
            "'qa.blocked',"
            "'qa.failed',"
            "'generation.failed_terminal'"
            ")",
            name="event_type_allowed",
        ),
        CheckConstraint(
            "(event_type = 'generation.failed_terminal' "
            "AND ((article_version_id IS NULL AND snapshot_hash IS NULL) "
            "OR (article_version_id IS NOT NULL AND snapshot_hash IS NOT NULL))) "
            "OR (event_type <> 'generation.failed_terminal' "
            "AND article_version_id IS NOT NULL AND snapshot_hash IS NOT NULL)",
            name="version_snapshot_required",
        ),
        CheckConstraint(
            "snapshot_hash IS NULL OR snapshot_hash ~ '^[0-9a-f]{64}$'",
            name="snapshot_hash_format",
        ),
        CheckConstraint("payload_version > 0", name="payload_version_positive"),
        CheckConstraint(
            "jsonb_typeof(payload) = 'object'",
            name="payload_object",
        ),
        CheckConstraint(
            "pg_column_size(payload) <= 16384",
            name="payload_minimal",
        ),
        CheckConstraint(
            "length(btrim(idempotency_key)) > 0",
            name="idempotency_key_not_blank",
        ),
        CheckConstraint(
            "length(btrim(source_entity_type)) > 0",
            name="source_entity_type_not_blank",
        ),
    )

    event_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    article_id: Mapped[UUID] = mapped_column(
        ForeignKey("articles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    article_version_id: Mapped[UUID | None] = mapped_column(
        nullable=True,
        index=True,
    )
    snapshot_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_entity_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    payload_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    payload: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class NotificationDelivery(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """事件到目标的投递绑定；执行状态由关联 Job 唯一决定。"""

    __tablename__ = "notification_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "event_id",
            "target_key",
            name="uq_notification_deliveries_event_target",
        ),
        CheckConstraint(
            "snapshot_hash IS NULL OR snapshot_hash ~ '^[0-9a-f]{64}$'",
            name="snapshot_hash_format",
        ),
        CheckConstraint(
            "(legacy_unbound = true AND event_id IS NULL "
            "AND target_key IS NULL AND job_id IS NULL) "
            "OR (legacy_unbound = false AND event_id IS NOT NULL "
            "AND target_key IS NOT NULL AND job_id IS NOT NULL "
            "AND event_type IS NULL AND article_version_id IS NULL "
            "AND snapshot_hash IS NULL AND status IS NULL "
            "AND attempt_count IS NULL)",
            name="legacy_binding",
        ),
        CheckConstraint(
            "target_key IS NULL OR length(btrim(target_key)) > 0",
            name="target_key_not_blank",
        ),
        CheckConstraint(
            "http_status IS NULL OR http_status BETWEEN 100 AND 599",
            name="http_status_valid",
        ),
    )

    event_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("notification_events.event_id", ondelete="RESTRICT"),
        nullable=True,
    )
    channel: Mapped[str] = mapped_column(String(64), nullable=False)
    target_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    job_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    provider_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    legacy_unbound: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )

    # 以下字段只用于读取旧结构保留的 legacy_unbound 历史记录，新代码不得写入。
    article_version_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("article_versions.id", ondelete="RESTRICT"),
        nullable=True,
    )
    event_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    snapshot_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[NotificationStatus | None] = mapped_column(
        enum_type(NotificationStatus, "notification_status_enum"),
        nullable=True,
    )
    attempt_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
