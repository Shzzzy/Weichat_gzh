from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from wechat_ops.api.auth import ReviewerIdentity, require_reviewer
from wechat_ops.api.dependencies import (
    ApplicationServices,
    get_application_services,
)
from wechat_ops.versions.schemas import RevisionRequest, RevisionResponse
from wechat_ops.versions.service import (
    RevisionConflictError,
    RevisionResourceNotFoundError,
    RevisionService,
)

revision_router = APIRouter(
    prefix="/api/articles",
    tags=["version-revisions"],
    dependencies=[Depends(require_reviewer)],
)
ServicesDependency = Annotated[ApplicationServices, Depends(get_application_services)]
ReviewerDependency = Annotated[ReviewerIdentity, Depends(require_reviewer)]


@revision_router.post(
    "/{article_id}/versions/{version_id}/revisions",
    response_model=RevisionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_revision(
    article_id: UUID,
    version_id: UUID,
    request: RevisionRequest,
    reviewer: ReviewerDependency,
    services: ServicesDependency,
) -> RevisionResponse:
    try:
        result = await _service(services).create_revision(
            article_id,
            version_id,
            expected_snapshot_hash=request.expected_snapshot_hash,
            title=request.title,
            summary=request.summary,
            markdown_body=request.markdown_body,
            disclosure=request.disclosure,
            created_by=f"revision:{reviewer.identity}",
        )
    except RevisionResourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RevisionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    version = result.new_version
    return RevisionResponse(
        article_id=result.article_id,
        old_version_id=result.old_version_id,
        new_version_id=version.id,
        version_no=version.version_no,
        snapshot_hash=version.snapshot_hash,
        render_hash=version.render_hash,
        production_status=version.production_status,
        audit_status=version.audit_status,
        publication_status=version.publication_status,
        is_current_version=True,
    )


def _service(services: ApplicationServices) -> RevisionService:
    return services.revision_service
