from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from wechat_ops.api.auth import require_reviewer
from wechat_ops.api.dependencies import (
    ApplicationServices,
    get_application_services,
)
from wechat_ops.publication.schemas import PublicationEligibilityResult
from wechat_ops.publication.service import (
    PublicationEligibilityResourceNotFoundError,
    PublicationEligibilityService,
)

publication_eligibility_router = APIRouter(
    prefix="/api/articles",
    tags=["publication-eligibility"],
    dependencies=[Depends(require_reviewer)],
)
ServicesDependency = Annotated[ApplicationServices, Depends(get_application_services)]


@publication_eligibility_router.get(
    "/{article_id}/versions/{version_id}/publication-eligibility",
    response_model=PublicationEligibilityResult,
)
async def get_publication_eligibility(
    article_id: UUID,
    version_id: UUID,
    services: ServicesDependency,
) -> PublicationEligibilityResult:
    try:
        return await _service(services).evaluate(article_id, version_id)
    except PublicationEligibilityResourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _service(services: ApplicationServices) -> PublicationEligibilityService:
    return services.publication_eligibility_service
