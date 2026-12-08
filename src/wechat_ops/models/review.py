from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from wechat_ops.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_type


class ReviewDecision(StrEnum):
    APPROVED = "approved"
    RETURNED = "returned"
    REJECTED = "rejected"


class Review(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "reviews"
    __table_args__ = (
        CheckConstraint(
            "snapshot_hash ~ '^[0-9a-f]{64}$'",
            name="snapshot_hash_format",
        ),
    )

    article_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("article_versions.id", ondelete="RESTRICT"),
        nullable=False,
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

