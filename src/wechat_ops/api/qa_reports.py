from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from wechat_ops.api.auth import require_reviewer
from wechat_ops.api.dependencies import (
    ApplicationServices,
    get_application_services,
)
from wechat_ops.models.article import ArticleVersion
from wechat_ops.models.job import Job, JobStatus
from wechat_ops.models.quality import (
    QualityFinding,
    QualityReport,
    QualityReportStatus,
    QualitySeverity,
)
from wechat_ops.qa.service import QAJobConflictError

qa_report_router = APIRouter(
    prefix="/api/articles",
    tags=["qa-reports"],
    dependencies=[Depends(require_reviewer)],
)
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


class QAJobCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    max_attempts: int = Field(default=3, ge=1, le=10)


class QAJobResponse(BaseModel):
    job_id: UUID
    article_id: UUID
    version_id: UUID
    snapshot_hash: str
    status: JobStatus
    attempt_count: int
    max_attempts: int
    report_id: UUID | None
    last_error: str | None
    created: bool
    created_at: datetime
    updated_at: datetime


def _job_response(job: Job, *, created: bool) -> QAJobResponse:
    if job.article_id is None or job.article_version_id is None:
        raise HTTPException(status_code=500, detail="QA 任务缺少文章或版本")
    report_id_value = job.payload.get("qa_report_id")
    report_id = UUID(str(report_id_value)) if report_id_value is not None else None
    return QAJobResponse(
        job_id=job.id,
        article_id=job.article_id,
        version_id=job.article_version_id,
        snapshot_hash=str(job.payload.get("snapshot_hash", "")),
        status=job.status,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        report_id=report_id,
        last_error=job.last_error,
        created=created,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


@qa_report_router.post(
    "/{article_id}/versions/{version_id}/qa-jobs",
    response_model=QAJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_qa_job(
    article_id: UUID,
    version_id: UUID,
    request: QAJobCreateRequest,
    services: ServicesDependency,
) -> QAJobResponse:
    try:
        result = await services.qa_service.enqueue_result(
            article_id,
            version_id,
            max_attempts=request.max_attempts,
            expected_snapshot_hash=request.snapshot_hash,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="文章版本不存在") from exc
    except QAJobConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _job_response(result.job, created=result.created)


@qa_report_router.get(
    "/{article_id}/versions/{version_id}/qa-jobs/{job_id}",
    response_model=QAJobResponse,
)
async def get_qa_job(
    article_id: UUID,
    version_id: UUID,
    job_id: UUID,
    services: ServicesDependency,
) -> QAJobResponse:
    async with services.session_factory() as session:
        job = await session.scalar(
            select(Job).where(
                Job.id == job_id,
                Job.job_type == services.qa_service.job_type,
                Job.article_id == article_id,
                Job.article_version_id == version_id,
            )
        )
    if job is None:
        raise HTTPException(status_code=404, detail="QA 任务不存在")
    return _job_response(job, created=False)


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
