from dataclasses import dataclass
from typing import cast

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from wechat_ops.publication.service import PublicationEligibilityService
from wechat_ops.qa.service import ArticleQAService
from wechat_ops.rendering.service import ArticleRenderService
from wechat_ops.review.service import ReviewService
from wechat_ops.storage.service import StoredFileService
from wechat_ops.versions.service import RevisionService


@dataclass(frozen=True, slots=True)
class ApplicationServices:
    session_factory: async_sessionmaker[AsyncSession]
    file_service: StoredFileService
    render_service: ArticleRenderService
    qa_service: ArticleQAService
    review_service: ReviewService
    revision_service: RevisionService
    publication_eligibility_service: PublicationEligibilityService


def get_application_services(request: Request) -> ApplicationServices:
    services = getattr(request.app.state, "application_services", None)
    if services is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="预览服务尚未初始化",
        )
    return cast(ApplicationServices, services)
