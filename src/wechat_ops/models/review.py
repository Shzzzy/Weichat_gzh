from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wechat_ops.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_type


class ReviewDecision(StrEnum):
    APPROVED = "approved"
    RETURNED = "returned"
    REJECTED = "rejected"


class Review(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "reviews"
    __table_args__ = (
        UniqueConstraint(
            "article_id",
            "id",
            name="uq_reviews_article_id_id",
        ),
        ForeignKeyConstraint(
            ["article_id", "article_version_id"],
            ["article_versions.article_id", "article_versions.id"],
            name="fk_reviews_article_version_same_article",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["article_id", "quality_report_id"],
            ["quality_reports.article_id", "quality_reports.id"],
            name="fk_reviews_quality_report_same_article",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "snapshot_hash ~ '^[0-9a-f]{64}$'",
            name="snapshot_hash_format",
        ),
        CheckConstraint(
            "jsonb_typeof(acknowledged_finding_ids) = 'array'",
            name="acknowledged_finding_ids_array",
        ),
        CheckConstraint(
            "is_legacy_unbound OR quality_report_id IS NOT NULL",
            name="quality_report_required_for_bound_review",
        ),
        CheckConstraint(
            "length(btrim(reviewer)) > 0",
            name="reviewer_not_blank",
        ),
    )

    article_id: Mapped[UUID] = mapped_column(
        ForeignKey("articles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    article_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("article_versions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    quality_report_id: Mapped[UUID | None] = mapped_column(
        nullable=True,
        index=True,
    )
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[ReviewDecision] = mapped_column(
        enum_type(ReviewDecision, "review_decision_enum"),
        nullable=False,
        index=True,
    )
    reviewer: Mapped[str] = mapped_column(String(120), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    invalidated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    acknowledged_finding_ids: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    is_legacy_unbound: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
