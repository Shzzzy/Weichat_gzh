from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from wechat_ops.api.dependencies import (
    ApplicationServices,
    get_application_services,
)
from wechat_ops.models.article import ArticleVersion
from wechat_ops.models.quality import (
    QualityFinding,
    QualityReport,
    QualityReportStatus,
    QualitySeverity,
)

qa_report_router = APIRouter(prefix="/api/articles", tags=["qa-reports"])
ServicesDependency = Annotated[ApplicationServices, Depends(get_application_services)]


class QualityFindingResponse(BaseModel):
    id: UUID
    claim_id: UUID | None
    claim_evidence_id: UUID | None
    category: str
    severity: QualitySeverity
    message: str
    recommended_action: str
    location: dict[str, object]
    details: dict[str, object]
    created_at: datetime


class QualityReportResponse(BaseModel):
    id: UUID
    article_id: UUID
    article_version_id: UUID
    run_no: int
    snapshot_hash: str
    status: QualityReportStatus
    rule_version: str
    summary: str
    started_at: datetime
    completed_at: datetime | None
    error_message: str | None
    model_metadata: dict[str, object]
    findings: list[QualityFindingResponse]


@qa_report_router.get(
    "/{article_id}/versions/{version_id}/qa-reports",
    response_model=list[QualityReportResponse],
)
async def list_qa_reports(
    article_id: UUID,
    version_id: UUID,
    services: ServicesDependency,
) -> list[QualityReportResponse]:
    async with services.session_factory() as session:
        version_exists = await session.scalar(
            select(ArticleVersion.id).where(
                ArticleVersion.id == version_id,
                ArticleVersion.article_id == article_id,
            )
        )
        if version_exists is None:
            raise HTTPException(status_code=404, detail="文章版本不存在")

        reports = list(
            (
                await session.execute(
                    select(QualityReport)
                    .where(
                        QualityReport.article_id == article_id,
                        QualityReport.article_version_id == version_id,
                    )
                    .order_by(QualityReport.run_no.desc())
                )
            )
            .scalars()
            .all()
        )
        if not reports:
            return []

        findings = list(
            (
                await session.execute(
                    select(QualityFinding)
                    .where(QualityFinding.quality_report_id.in_([report.id for report in reports]))
                    .order_by(QualityFinding.created_at, QualityFinding.id)
                )
            )
            .scalars()
            .all()
        )

    findings_by_report: dict[UUID, list[QualityFindingResponse]] = {
        report.id: [] for report in reports
    }
    for finding in findings:
        findings_by_report[finding.quality_report_id].append(
            QualityFindingResponse(
                id=finding.id,
                claim_id=finding.claim_id,
                claim_evidence_id=finding.claim_evidence_id,
                category=finding.category,
                severity=finding.severity,
                message=finding.message,
                recommended_action=finding.recommended_action,
                location=finding.location,
                details=finding.details,
                created_at=finding.created_at,
            )
        )

    return [
        QualityReportResponse(
            id=report.id,
            article_id=report.article_id,
            article_version_id=report.article_version_id,
            run_no=report.run_no,
            snapshot_hash=report.snapshot_hash,
            status=report.status,
            rule_version=report.rule_version,
            summary=report.summary,
            started_at=report.started_at,
            completed_at=report.completed_at,
            error_message=report.error_message,
            model_metadata=report.model_metadata,
            findings=findings_by_report[report.id],
        )
        for report in reports
    ]
