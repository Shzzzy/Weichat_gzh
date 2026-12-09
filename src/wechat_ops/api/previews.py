from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from wechat_ops.api.dependencies import (
    ApplicationServices,
    get_application_services,
)
from wechat_ops.models.article import ArticleAsset, ArticleVersion
from wechat_ops.rendering.service import RenderIntegrityError, VersionNotFoundError
from wechat_ops.storage.base import (
    ObjectNotFoundError,
    StorageError,
    StoredObjectMissingError,
)

api_router = APIRouter(prefix="/api/articles", tags=["article-previews"])
page_router = APIRouter(prefix="/preview/articles", tags=["article-previews"])
ServicesDependency = Annotated[ApplicationServices, Depends(get_application_services)]

_HTML_HEADERS = {
    "Cache-Control": "private, no-store",
    "Content-Security-Policy": (
        "default-src 'none'; img-src 'self' data:; "
        "style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
}
_ALLOWED_IMAGE_MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})


async def _render_html(
    article_id: UUID,
    version_id: UUID,
    services: ApplicationServices,
) -> HTMLResponse:
    try:
        result = await services.render_service.render_version(article_id, version_id)
    except VersionNotFoundError as exc:
        raise HTTPException(status_code=404, detail="文章版本不存在") from exc
    except RenderIntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="文章渲染结果完整性校验失败",
        ) from exc
    return HTMLResponse(content=result.rendered_html, headers=_HTML_HEADERS)


@api_router.get(
    "/{article_id}/versions/{version_id}/preview",
    response_class=HTMLResponse,
)
async def preview_article_version(
    article_id: UUID,
    version_id: UUID,
    services: ServicesDependency,
) -> HTMLResponse:
    return await _render_html(article_id, version_id, services)


@page_router.get("/{article_id}/versions/{version_id}", response_class=HTMLResponse)
async def management_preview_page(
    article_id: UUID,
    version_id: UUID,
    services: ServicesDependency,
) -> HTMLResponse:
    return await _render_html(article_id, version_id, services)


@api_router.get(
    "/{article_id}/versions/{version_id}/assets/{stored_file_id}",
    response_class=Response,
)
async def preview_asset(
    article_id: UUID,
    version_id: UUID,
    stored_file_id: UUID,
    services: ServicesDependency,
) -> Response:
    async with services.session_factory() as session:
        version_exists = await session.scalar(
            select(ArticleVersion.id).where(
                ArticleVersion.id == version_id,
                ArticleVersion.article_id == article_id,
            )
        )
        if version_exists is None:
            raise HTTPException(status_code=404, detail="文章版本不存在")
        asset_exists = await session.scalar(
            select(ArticleAsset.id).where(
                ArticleAsset.article_version_id == version_id,
                ArticleAsset.stored_file_id == stored_file_id,
            )
        )
    if asset_exists is None:
        raise HTTPException(status_code=404, detail="图片不属于指定文章版本")

    try:
        stored_file, content = await services.file_service.read(stored_file_id)
    except StoredObjectMissingError as exc:
        raise HTTPException(status_code=404, detail="图片对象不存在") from exc
    except ObjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail="图片对象不存在") from exc
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="图片存储暂时不可用",
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="图片文件尚未就绪",
        ) from exc
    if stored_file.mime_type not in _ALLOWED_IMAGE_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="文件不是受支持的图片类型",
        )
    return Response(
        content=content,
        media_type=stored_file.mime_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )
