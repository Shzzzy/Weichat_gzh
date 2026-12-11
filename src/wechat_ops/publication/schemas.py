from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel

from wechat_ops.domain.statuses import (
    AuditStatus,
    ProductionStatus,
    PublicationStatus,
)
from wechat_ops.models.quality import QualityReportStatus


class EligibilityBlocker(StrEnum):
    VERSION_NOT_CURRENT = "version_not_current"
    PRODUCTION_NOT_GENERATED = "production_not_generated"
    QA_REPORT_MISSING = "qa_report_missing"
    QA_REPORT_NOT_LATEST = "qa_report_not_latest"
    QA_SNAPSHOT_MISMATCH = "qa_snapshot_mismatch"
    QA_NOT_PASSED = "qa_not_passed"
    REVIEW_MISSING = "review_missing"
    REVIEW_NOT_APPROVED = "review_not_approved"
    REVIEW_QA_MISMATCH = "review_qa_mismatch"
    CONDITIONAL_WARNINGS_NOT_ACKNOWLEDGED = (
        "conditional_warnings_not_acknowledged"
    )


class PublicationEligibilityResult(BaseModel):
    article_id: UUID
    version_id: UUID
    is_current_version: bool
    production_status: ProductionStatus
    audit_status: AuditStatus
    publication_status: PublicationStatus
    latest_quality_report_id: UUID | None
    latest_quality_report_run_no: int | None
    latest_quality_report_status: QualityReportStatus | None
    matched_review_id: UUID | None
    eligible: bool
    blockers: tuple[EligibilityBlocker, ...]
