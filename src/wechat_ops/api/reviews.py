from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.exc import DBAPIError

from wechat_ops.api.auth import ReviewerIdentity, require_reviewer
from wechat_ops.api.dependencies import (
    ApplicationServices,
    get_application_services,
)
from wechat_ops.domain.statuses import AuditStatus
from wechat_ops.models.review import Review
from wechat_ops.review.schemas import (
    ReviewDecisionRequest,
    ReviewHistoryResponse,
    ReviewResponse,
)
from wechat_ops.review.service import (
    ReviewConflictError,
    ReviewResourceNotFoundError,
    ReviewService,
    ReviewValidationError,
)

review_router = APIRouter(
    prefix="/api/articles",
    tags=["reviews"],
    dependencies=[Depends(require_reviewer)],
)
ServicesDependency = Annotated[ApplicationServices, Depends(get_application_services)]
ReviewerDependency = Annotated[ReviewerIdentity, Depends(require_reviewer)]


def _service(services: ApplicationServices) -> ReviewService:
    return services.review_service


def _review_response(
    review: Review,
    *,
    audit_status: AuditStatus,
    created: bool,
) -> ReviewResponse:
    return ReviewResponse(
        review_id=review.id,
        article_id=review.article_id,
        article_version_id=review.article_version_id,
        snapshot_hash=review.snapshot_hash,
        quality_report_id=review.quality_report_id,
        decision=review.decision,
        audit_status=audit_status,
        reviewer=review.reviewer,
        reason=review.reason,
        acknowledged_finding_ids=[
            UUID(item) for item in review.acknowledged_finding_ids
        ],
        reviewed_at=review.created_at,
        created=created,
    )


@review_router.post(
    "/{article_id}/versions/{version_id}/reviews",
    response_model=ReviewResponse,
)
async def submit_review(
    article_id: UUID,
    version_id: UUID,
    request: ReviewDecisionRequest,
    response: Response,
    reviewer: ReviewerDependency,
    services: ServicesDependency,
) -> ReviewResponse:
    try:
        result = await _service(services).submit_review(
            article_id,
            version_id,
            reviewer=reviewer,
            request=request,
        )
    except ReviewResourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ReviewConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ReviewValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except DBAPIError as exc:
        raise HTTPException(
            status_code=409,
            detail="数据库审核门禁拒绝本次审核",
        ) from exc
    response.status_code = status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
    return _review_response(
        result.review,
        audit_status=result.audit_status,
        created=result.created,
    )


@review_router.get(
    "/{article_id}/versions/{version_id}/reviews",
    response_model=ReviewHistoryResponse,
)
async def list_reviews(
    article_id: UUID,
    version_id: UUID,
    services: ServicesDependency,
) -> ReviewHistoryResponse:
    try:
        result = await _service(services).list_reviews(article_id, version_id)
    except ReviewResourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ReviewHistoryResponse(
        article_id=article_id,
        article_version_id=version_id,
        audit_status=result.version.audit_status,
        production_status=result.version.production_status,
        is_current_version=result.article.current_version_id == version_id,
        reviews=[
            _review_response(
                review,
                audit_status=result.version.audit_status,
                created=False,
            )
            for review in result.reviews
        ],
    )
