from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wechat_ops.models.base import (
    Base,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    enum_type,
)


class ClaimType(StrEnum):
    FACT = "fact"
    NUMERIC = "numeric"
    QUOTE = "quote"
    CAUSAL = "causal"
    BEHAVIOR = "behavior"
    OPINION = "opinion"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ClaimVerdict(StrEnum):
    PENDING = "pending"
    SUPPORTED = "supported"
    CONFLICTED = "conflicted"
    UNSUPPORTED = "unsupported"
    NEEDS_REVIEW = "needs_review"


class EvidenceRelation(StrEnum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    CONTEXT = "context"


class QualityReportStatus(StrEnum):
    RUNNING = "running"
    PASSED = "passed"
    CONDITIONAL = "conditional"
    BLOCKED = "blocked"
    FAILED = "failed"


class QualitySeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    BLOCKING = "blocking"


class Claim(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "claims"
    __table_args__ = (
        UniqueConstraint(
            "article_version_id",
            "claim_hash",
            name="uq_claims_version_claim_hash",
        ),
        UniqueConstraint(
            "article_id",
            "id",
            name="uq_claims_article_id_id",
        ),
        ForeignKeyConstraint(
            ["article_id", "article_version_id"],
            ["article_versions.article_id", "article_versions.id"],
            name="fk_claims_article_version_same_article",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "claim_hash ~ '^[0-9a-f]{64}$'",
            name="claim_hash_format",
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
    claim_text: Mapped[str] = mapped_column(Text, nullable=False)
    claim_type: Mapped[ClaimType] = mapped_column(
        enum_type(ClaimType, "claim_type_enum"),
        nullable=False,
    )
    location: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )
    risk_level: Mapped[RiskLevel] = mapped_column(
        enum_type(RiskLevel, "risk_level_enum"),
        nullable=False,
    )
    claim_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    verdict: Mapped[ClaimVerdict] = mapped_column(
        enum_type(ClaimVerdict, "claim_verdict_enum"),
        nullable=False,
        default=ClaimVerdict.PENDING,
        server_default=ClaimVerdict.PENDING.value,
        index=True,
    )


class ClaimEvidence(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "claim_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["article_id", "claim_id"],
            ["claims.article_id", "claims.id"],
            name="fk_claim_evidence_claim_same_article",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["article_id", "source_document_id"],
            ["source_documents.article_id", "source_documents.id"],
            name="fk_claim_evidence_source_same_article",
            ondelete="RESTRICT",
        ),
    )

    article_id: Mapped[UUID] = mapped_column(
        ForeignKey("articles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    claim_id: Mapped[UUID] = mapped_column(
        ForeignKey("claims.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    source_document_id: Mapped[UUID] = mapped_column(
        ForeignKey("source_documents.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    evidence_text: Mapped[str] = mapped_column(Text, nullable=False)
    source_locator: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )
    relation: Mapped[EvidenceRelation] = mapped_column(
        enum_type(EvidenceRelation, "evidence_relation_enum"),
        nullable=False,
    )
    verification_note: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
    )


class QualityReport(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "quality_reports"
    __table_args__ = (
        UniqueConstraint(
            "article_version_id",
            "run_no",
            name="uq_quality_reports_version_run_no",
        ),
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
    run_no: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[QualityReportStatus] = mapped_column(
        enum_type(QualityReportStatus, "quality_report_status_enum"),
        nullable=False,
        default=QualityReportStatus.RUNNING,
        server_default=QualityReportStatus.RUNNING.value,
        index=True,
    )
    rule_version: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class QualityFinding(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "quality_findings"

    quality_report_id: Mapped[UUID] = mapped_column(
        ForeignKey("quality_reports.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    claim_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("claims.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[QualitySeverity] = mapped_column(
        enum_type(QualitySeverity, "quality_severity_enum"),
        nullable=False,
    )
    message: Mapped[str] = mapped_column(Text, nullable=False)
    recommended_action: Mapped[str] = mapped_column(Text, nullable=False, default="")
