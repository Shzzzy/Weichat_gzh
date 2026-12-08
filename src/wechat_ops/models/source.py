from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from wechat_ops.models.base import (
    Base,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    enum_type,
)


class SourceTier(StrEnum):
    RESEARCH = "research"
    PROFESSIONAL = "professional"
    RELIABLE_MEDIA = "reliable_media"
    AGGREGATOR = "aggregator"
    OTHER = "other"


class SourceDocument(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "source_documents"
    __table_args__ = (
        UniqueConstraint(
            "article_id",
            "canonical_url",
            "content_hash",
            name="uq_source_documents_article_url_hash",
        ),
        UniqueConstraint(
            "article_id",
            "id",
            name="uq_source_documents_article_id_id",
        ),
        CheckConstraint(
            "content_hash ~ '^[0-9a-f]{64}$'",
            name="content_hash_format",
        ),
    )

    article_id: Mapped[UUID] = mapped_column(
        ForeignKey("articles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    publisher: Mapped[str] = mapped_column(String(255), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_url: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    source_tier: Mapped[SourceTier] = mapped_column(
        enum_type(SourceTier, "source_tier_enum"),
        nullable=False,
    )
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    raw_html_file_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("stored_files.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
