from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from wechat_ops.domain.versioning import compute_render_hash
from wechat_ops.models.article import ArticleAsset, ArticleVersion, AssetType
from wechat_ops.rendering.renderer import (
    RENDERER_VERSION,
    ArticleRenderer,
    RenderAsset,
    RenderAssetType,
    RenderRequest,
)


class VersionNotFoundError(LookupError):
    """指定文章下不存在所请求的版本。"""


class RenderIntegrityError(RuntimeError):
    """数据库中的渲染结果与 render_hash 不一致。"""


@dataclass(frozen=True, slots=True)
class RenderResult:
    article_id: UUID
    version_id: UUID
    rendered_html: str
    render_hash: str
    renderer_version: str
    reused: bool


class ArticleRenderService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        renderer: ArticleRenderer | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._renderer = renderer or ArticleRenderer()

    async def render_version(self, article_id: UUID, version_id: UUID) -> RenderResult:
        (
            request,
            existing_html,
            existing_hash,
            existing_renderer_version,
        ) = await self._load_render_context(article_id, version_id)
        if existing_html:
            self._verify_existing_hash(existing_html, existing_hash, existing_renderer_version)
            return RenderResult(
                article_id=article_id,
                version_id=version_id,
                rendered_html=existing_html,
                render_hash=existing_hash,
                renderer_version=existing_renderer_version,
                reused=True,
            )

        rendered_html = self._renderer.render(request)
        render_hash = compute_render_hash(rendered_html, RENDERER_VERSION)

        async with self._session_factory() as session:
            async with session.begin():
                version = (
                    await session.execute(
                        select(ArticleVersion)
                        .where(
                            ArticleVersion.id == version_id,
                            ArticleVersion.article_id == article_id,
                        )
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if version is None:
                    raise VersionNotFoundError("文章版本不存在")
                if version.rendered_html:
                    self._verify_existing_hash(
                        version.rendered_html,
                        version.render_hash,
                        version.renderer_version,
                    )
                    if version.render_hash != render_hash:
                        raise RenderIntegrityError("并发渲染结果与当前渲染器输出不一致")
                    return RenderResult(
                        article_id=article_id,
                        version_id=version_id,
                        rendered_html=version.rendered_html,
                        render_hash=version.render_hash,
                        renderer_version=version.renderer_version,
                        reused=True,
                    )
                version.rendered_html = rendered_html
                version.render_hash = render_hash
                version.renderer_version = RENDERER_VERSION
                await session.flush()

        return RenderResult(
            article_id=article_id,
            version_id=version_id,
            rendered_html=rendered_html,
            render_hash=render_hash,
            renderer_version=RENDERER_VERSION,
            reused=False,
        )

    async def _load_render_context(
        self,
        article_id: UUID,
        version_id: UUID,
    ) -> tuple[RenderRequest, str, str, str]:
        async with self._session_factory() as session:
            version = (
                await session.execute(
                    select(ArticleVersion).where(
                        ArticleVersion.id == version_id,
                        ArticleVersion.article_id == article_id,
                    )
                )
            ).scalar_one_or_none()
            if version is None:
                raise VersionNotFoundError("文章版本不存在")
            assets = (
                (
                    await session.execute(
                        select(ArticleAsset)
                        .where(ArticleAsset.article_version_id == version.id)
                        .order_by(ArticleAsset.created_at, ArticleAsset.id)
                    )
                )
                .scalars()
                .all()
            )

            render_assets = tuple(
                RenderAsset(
                    stored_file_id=asset.stored_file_id,
                    asset_type=(
                        RenderAssetType.COVER
                        if asset.asset_type is AssetType.COVER
                        else RenderAssetType.INLINE
                    ),
                    url=(
                        f"/api/articles/{article_id}/versions/{version_id}"
                        f"/assets/{asset.stored_file_id}"
                    ),
                    alt=("文章封面" if asset.asset_type is AssetType.COVER else "文章配图"),
                )
                for asset in assets
            )
            cover = next(
                (asset for asset in render_assets if asset.asset_type is RenderAssetType.COVER),
                None,
            )
            inline_assets = tuple(
                asset for asset in render_assets if asset.asset_type is RenderAssetType.INLINE
            )
            return (
                RenderRequest(
                    article_id=article_id,
                    version_id=version_id,
                    title=version.title,
                    summary=version.summary,
                    markdown_body=version.markdown_body,
                    disclosure=version.disclosure,
                    cover=cover,
                    inline_assets=inline_assets,
                ),
                version.rendered_html,
                version.render_hash,
                version.renderer_version,
            )

    @staticmethod
    def _verify_existing_hash(
        rendered_html: str,
        stored_render_hash: str,
        renderer_version: str,
    ) -> None:
        actual_hash = compute_render_hash(rendered_html, renderer_version)
        if actual_hash != stored_render_hash:
            raise RenderIntegrityError("已有渲染结果与 render_hash 不一致")
