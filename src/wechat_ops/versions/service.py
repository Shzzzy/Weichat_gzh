from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from wechat_ops.domain.statuses import (
    AuditStatus,
    ProductionStatus,
    PublicationStatus,
)
from wechat_ops.domain.versioning import (
    ArticleSnapshot,
    compute_render_hash,
    compute_snapshot_hash,
)
from wechat_ops.models.article import (
    Article,
    ArticleAsset,
    ArticleVersion,
    ArticleVersionSource,
)
from wechat_ops.models.file import StoredFile, StoredObject
from wechat_ops.models.source import SourceDocument

REVISION_RENDERER_VERSION = "t07-revision-unrendered"


class RevisionResourceNotFoundError(LookupError):
    """文章或版本不存在。"""


class RevisionConflictError(RuntimeError):
    """基准版本或 snapshot 已失效。"""


@dataclass(frozen=True, slots=True)
class RevisionResult:
    article_id: UUID
    old_version_id: UUID
    new_version: ArticleVersion


class RevisionService:
    """基于当前不可变版本创建一个新的待 QA 修订版本。"""

    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def create_revision(
        self,
        article_id: UUID,
        version_id: UUID,
        *,
        expected_snapshot_hash: str,
        title: str | None,
        summary: str | None,
        markdown_body: str | None,
        disclosure: str | None,
        created_by: str,
    ) -> RevisionResult:
        async with self._session_factory() as session:
            async with session.begin():
                article = (
                    await session.execute(
                        select(Article)
                        .where(Article.id == article_id)
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if article is None:
                    raise RevisionResourceNotFoundError("文章不存在")
                current_version = (
                    await session.execute(
                        select(ArticleVersion)
                        .where(
                            ArticleVersion.id == version_id,
                            ArticleVersion.article_id == article_id,
                        )
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if current_version is None:
                    raise RevisionResourceNotFoundError("文章版本不存在")
                if article.current_version_id != current_version.id:
                    raise RevisionConflictError("只能修订文章当前版本")
                if current_version.snapshot_hash != expected_snapshot_hash:
                    raise RevisionConflictError("expected_snapshot_hash 与当前版本不一致")

                asset_rows = (
                    await session.execute(
                        select(ArticleAsset, StoredObject.sha256)
                        .join(
                            StoredFile,
                            StoredFile.id == ArticleAsset.stored_file_id,
                        )
                        .join(
                            StoredObject,
                            StoredObject.id == StoredFile.content_object_id,
                        )
                        .where(
                            ArticleAsset.article_version_id == current_version.id
                        )
                        .order_by(ArticleAsset.created_at, ArticleAsset.id)
                    )
                ).all()
                source_rows = (
                    await session.execute(
                        select(ArticleVersionSource, SourceDocument.content_hash)
                        .join(
                            SourceDocument,
                            SourceDocument.id
                            == ArticleVersionSource.source_document_id,
                        )
                        .where(
                            ArticleVersionSource.article_version_id
                            == current_version.id
                        )
                        .order_by(ArticleVersionSource.ordinal)
                    )
                ).all()

                next_version_no = await session.scalar(
                    select(
                        func.coalesce(func.max(ArticleVersion.version_no), 0) + 1
                    ).where(ArticleVersion.article_id == article_id)
                )
                new_title = current_version.title if title is None else title
                new_summary = (
                    current_version.summary if summary is None else summary
                )
                new_markdown_body = (
                    current_version.markdown_body
                    if markdown_body is None
                    else markdown_body
                )
                new_disclosure = (
                    current_version.disclosure
                    if disclosure is None
                    else disclosure
                )
                snapshot = ArticleSnapshot(
                    title=new_title,
                    summary=new_summary,
                    markdown_body=new_markdown_body,
                    disclosure=new_disclosure,
                    image_hashes=tuple(
                        sorted(row.sha256 for row in asset_rows)
                    ),
                    source_snapshot_hashes=tuple(
                        row.content_hash for row in source_rows
                    ),
                )
                rendered_html = ""
                new_version = ArticleVersion(
                    article_id=article_id,
                    version_no=next_version_no,
                    parent_version_id=current_version.id,
                    title=new_title,
                    summary=new_summary,
                    markdown_body=new_markdown_body,
                    rendered_html=rendered_html,
                    disclosure=new_disclosure,
                    snapshot_hash=compute_snapshot_hash(snapshot),
                    render_hash=compute_render_hash(
                        rendered_html,
                        REVISION_RENDERER_VERSION,
                    ),
                    renderer_version=REVISION_RENDERER_VERSION,
                    generation_job_id=None,
                    production_status=ProductionStatus.GENERATED,
                    audit_status=AuditStatus.NOT_SUBMITTED,
                    publication_status=PublicationStatus.NOT_ENTERED,
                    created_by=created_by,
                )
                session.add(new_version)
                await session.flush()

                for asset, _ in asset_rows:
                    session.add(
                        ArticleAsset(
                            article_version_id=new_version.id,
                            stored_file_id=asset.stored_file_id,
                            asset_type=asset.asset_type,
                            source_type=asset.source_type,
                            prompt=asset.prompt,
                            license_note=asset.license_note,
                            width=asset.width,
                            height=asset.height,
                            cost_amount=asset.cost_amount,
                            currency=asset.currency,
                        )
                    )
                for source, _ in source_rows:
                    session.add(
                        ArticleVersionSource(
                            article_id=article_id,
                            article_version_id=new_version.id,
                            source_document_id=source.source_document_id,
                            ordinal=source.ordinal,
                        )
                    )
                await session.flush()
                await self._update_current_version(
                    session,
                    article,
                    new_version,
                )
                return RevisionResult(
                    article_id=article_id,
                    old_version_id=current_version.id,
                    new_version=new_version,
                )

    @staticmethod
    async def _update_current_version(
        session: AsyncSession,
        article: Article,
        version: ArticleVersion,
    ) -> None:
        article.current_version_id = version.id
        await session.flush()
