from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from wechat_ops.domain.statuses import AuditStatus, ProductionStatus
from wechat_ops.models.review import ReviewDecision


class ReviewDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: ReviewDecision
    reason: str = Field(default="", max_length=20_000)
    quality_report_id: UUID | None
    acknowledged_finding_ids: list[UUID] = Field(default_factory=list)


class ReviewResponse(BaseModel):
    review_id: UUID
    article_id: UUID
    article_version_id: UUID
    snapshot_hash: str
    quality_report_id: UUID
    decision: ReviewDecision
    audit_status: AuditStatus
    reviewer: str
    reason: str
    acknowledged_finding_ids: list[UUID]
    reviewed_at: datetime
    created: bool


class ReviewHistoryResponse(BaseModel):
    article_id: UUID
    article_version_id: UUID
    audit_status: AuditStatus
    production_status: ProductionStatus
    is_current_version: bool
    reviews: list[ReviewResponse]
