from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wechat_ops.domain.statuses import (
    AuditStatus,
    ProductionStatus,
    PublicationStatus,
)
from wechat_ops.models.base import (
    Base,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    enum_type,
)


class AssetType(StrEnum):
    COVER = "cover"
    INLINE = "inline"


class AssetSourceType(StrEnum):
    AI_GENERATED = "ai_generated"
    LICENSED = "licensed"
    USER_PROVIDED = "user_provided"
    TEMPLATE = "template"


class Article(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "articles"
    __table_args__ = (
        UniqueConstraint(
            "id",
            "current_version_id",
            name="uq_articles_id_current_version_id",
        ),
        ForeignKeyConstraint(
            ["id", "current_version_id"],
            ["article_versions.article_id", "article_versions.id"],
            name="fk_articles_current_version_same_article",
            use_alter=True,
            ondelete="RESTRICT",
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account_profiles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    current_version_id: Mapped[UUID | None] = mapped_column(
        nullable=True,
        index=True,
    )


class ArticleBrief(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "article_briefs"

    article_id: Mapped[UUID] = mapped_column(
        ForeignKey("articles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    reader_problem: Mapped[str] = mapped_column(Text, nullable=False, default="")
    instructions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    input_snapshot: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )


class ArticleVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "article_versions"
    __table_args__ = (
        UniqueConstraint(
            "article_id",
            "version_no",
            name="uq_article_versions_article_version_no",
        ),
        UniqueConstraint(
            "article_id",
            "id",
            name="uq_article_versions_article_id_id",
        ),
        ForeignKeyConstraint(
            ["article_id", "parent_version_id"],
            ["article_versions.article_id", "article_versions.id"],
            name="fk_article_versions_parent_same_article",
            use_alter=True,
            ondelete="RESTRICT",
        ),
        CheckConstraint("version_no > 0", name="positive_version"),
        CheckConstraint(
            "snapshot_hash ~ '^[0-9a-f]{64}$'",
            name="snapshot_hash_format",
        ),
        CheckConstraint(
            "render_hash ~ '^[0-9a-f]{64}$'",
            name="render_hash_format",
        ),
    )

    article_id: Mapped[UUID] = mapped_column(
        ForeignKey("articles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_version_id: Mapped[UUID | None] = mapped_column(nullable=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    markdown_body: Mapped[str] = mapped_column(Text, nullable=False)
    rendered_html: Mapped[str] = mapped_column(Text, nullable=False)
    disclosure: Mapped[str] = mapped_column(Text, nullable=False, default="")
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    render_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    renderer_version: Mapped[str] = mapped_column(String(64), nullable=False)
    generation_job_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
        index=True,
    )
    production_status: Mapped[ProductionStatus] = mapped_column(
        enum_type(ProductionStatus, "production_status_enum"),
        nullable=False,
        default=ProductionStatus.PENDING,
        server_default=ProductionStatus.PENDING.value,
        index=True,
    )
    audit_status: Mapped[AuditStatus] = mapped_column(
        enum_type(AuditStatus, "audit_status_enum"),
        nullable=False,
        default=AuditStatus.NOT_SUBMITTED,
        server_default=AuditStatus.NOT_SUBMITTED.value,
        index=True,
    )
    publication_status: Mapped[PublicationStatus] = mapped_column(
        enum_type(PublicationStatus, "publication_status_enum"),
        nullable=False,
        default=PublicationStatus.NOT_ENTERED,
        server_default=PublicationStatus.NOT_ENTERED.value,
        index=True,
    )
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)


class ArticleAsset(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "article_assets"
    __table_args__ = (
        CheckConstraint("width > 0", name="positive_width"),
        CheckConstraint("height > 0", name="positive_height"),
        CheckConstraint("cost_amount >= 0", name="nonnegative_cost"),
    )

    article_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("article_versions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    stored_file_id: Mapped[UUID] = mapped_column(
        ForeignKey("stored_files.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    asset_type: Mapped[AssetType] = mapped_column(
        enum_type(AssetType, "asset_type_enum"),
        nullable=False,
    )
    source_type: Mapped[AssetSourceType] = mapped_column(
        enum_type(AssetSourceType, "asset_source_type_enum"),
        nullable=False,
    )
    prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    license_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    cost_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 4),
        nullable=False,
        default=Decimal("0"),
    )
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="CNY")


class ArticleVersionSource(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "article_version_sources"
    __table_args__ = (
        ForeignKeyConstraint(
            ["article_id", "article_version_id"],
            ["article_versions.article_id", "article_versions.id"],
            name="fk_article_version_sources_article_version_same_article",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["article_id", "source_document_id"],
            ["source_documents.article_id", "source_documents.id"],
            name="fk_article_version_sources_source_same_article",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "article_version_id",
            "ordinal",
            name="uq_article_version_sources_version_ordinal",
        ),
        UniqueConstraint(
            "article_version_id",
            "source_document_id",
            name="uq_article_version_sources_version_source",
        ),
        CheckConstraint("ordinal > 0", name="positive_ordinal"),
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
    source_document_id: Mapped[UUID] = mapped_column(
        ForeignKey("source_documents.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
