import io
from decimal import Decimal
from uuid import uuid4

import pytest
from PIL import Image
from sqlalchemy import update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.support.storage import MemoryObjectStorage
from wechat_ops.domain.statuses import AuditStatus, ProductionStatus, PublicationStatus
from wechat_ops.domain.versioning import (
    ArticleSnapshot,
    compute_render_hash,
    compute_snapshot_hash,
)
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import (
    Article,
    ArticleAsset,
    ArticleVersion,
    AssetSourceType,
    AssetType,
)
from wechat_ops.rendering.renderer import RENDERER_VERSION
from wechat_ops.rendering.service import ArticleRenderService
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (24, 16), color).save(buffer, format="PNG")
    return buffer.getvalue()


async def _create_version(
    session_factory,
    file_service: StoredFileService,
    *,
    title: str,
    markdown_body: str,
    summary: str = "摘要",
    with_assets: bool = True,
) -> tuple:
    cover = await file_service.upload(
        content=_png_bytes((20, 80, 120)),
        original_name=f"cover-{uuid4()}.png",
        declared_mime_type="image/png",
    )
    inline = await file_service.upload(
        content=_png_bytes((90, 120, 40)),
        original_name=f"inline-{uuid4()}.png",
        declared_mime_type="image/png",
    )
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"宠物行为研究所-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            snapshot = ArticleSnapshot(
                title=title,
                summary=summary,
                markdown_body=markdown_body,
                disclosure="本文不含商业推广。",
                image_hashes=(cover.sha256, inline.sha256) if with_assets else (),
                source_snapshot_hashes=(),
            )
            unrendered_html = ""
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                title=title,
                summary=summary,
                markdown_body=markdown_body,
                rendered_html=unrendered_html,
                disclosure="本文不含商业推广。",
                snapshot_hash=compute_snapshot_hash(snapshot),
                render_hash=compute_render_hash(unrendered_html, "t04-unrendered"),
                renderer_version="t04-unrendered",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="test",
            )
            session.add(version)
            await session.flush()
            if with_assets:
                session.add_all(
                    [
                        ArticleAsset(
                            article_version_id=version.id,
                            stored_file_id=cover.id,
                            asset_type=AssetType.COVER,
                            source_type=AssetSourceType.AI_GENERATED,
                            prompt="cover",
                            license_note="test",
                            width=24,
                            height=16,
                            cost_amount=Decimal("0"),
                            currency="CNY",
                        ),
                        ArticleAsset(
                            article_version_id=version.id,
                            stored_file_id=inline.id,
                            asset_type=AssetType.INLINE,
                            source_type=AssetSourceType.AI_GENERATED,
                            prompt="inline",
                            license_note="test",
                            width=24,
                            height=16,
                            cost_amount=Decimal("0"),
                            currency="CNY",
                        ),
                    ]
                )
            article.current_version_id = version.id
            await session.flush()
        return article.id, version.id, cover, inline


@pytest.fixture
async def render_environment(migrated_database: str):
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    storage = MemoryObjectStorage()
    file_service = StoredFileService(
        repository=SqlAlchemyStoredFileRepository(session_factory),
        storage=storage,
        max_upload_bytes=2 * 1024 * 1024,
    )
    render_service = ArticleRenderService(session_factory=session_factory)
    try:
        yield session_factory, file_service, render_service
    finally:
        await engine.dispose()


async def test_render_persists_html_render_hash_and_does_not_modify_content(
    render_environment,
) -> None:
    session_factory, file_service, render_service = render_environment
    article_id, version_id, cover, _ = await _create_version(
        session_factory,
        file_service,
        title="猫为什么总爱踩奶",
        markdown_body="## 常见原因\n\n猫咪踩奶与**安全感**有关。",
    )

    result = await render_service.render_version(article_id, version_id)

    assert result.reused is False
    assert result.renderer_version == RENDERER_VERSION
    assert result.render_hash == compute_render_hash(result.rendered_html, RENDERER_VERSION)
    assert cover.id.__str__() in result.rendered_html
    async with session_factory() as session:
        version = await session.get(ArticleVersion, version_id)
    assert version is not None
    assert version.rendered_html == result.rendered_html
    assert version.render_hash == result.render_hash
    assert version.renderer_version == RENDERER_VERSION
    assert version.title == "猫为什么总爱踩奶"
    assert version.markdown_body.startswith("## 常见原因")


async def test_existing_render_is_reused_and_hash_verified(render_environment) -> None:
    session_factory, file_service, render_service = render_environment
    article_id, version_id, _, _ = await _create_version(
        session_factory,
        file_service,
        title="稳定渲染",
        markdown_body="稳定正文。",
    )
    first = await render_service.render_version(article_id, version_id)
    second = await render_service.render_version(article_id, version_id)

    assert second.reused is True
    assert second.rendered_html == first.rendered_html
    assert second.render_hash == first.render_hash


async def test_versions_are_isolated_by_article_and_version(render_environment) -> None:
    session_factory, file_service, render_service = render_environment
    article_one, version_one, _, _ = await _create_version(
        session_factory,
        file_service,
        title="第一篇",
        markdown_body="正文一。",
    )
    article_two, version_two, _, _ = await _create_version(
        session_factory,
        file_service,
        title="第二篇",
        markdown_body="正文二。",
    )

    first = await render_service.render_version(article_one, version_one)
    second = await render_service.render_version(article_two, version_two)

    assert "正文一" in first.rendered_html
    assert "正文二" not in first.rendered_html
    assert "正文二" in second.rendered_html
    assert "正文一" not in second.rendered_html
    assert first.render_hash != second.render_hash


async def test_two_versions_of_same_article_do_not_share_rendered_html(
    render_environment,
) -> None:
    session_factory, file_service, render_service = render_environment
    article_id, version_one_id, _, _ = await _create_version(
        session_factory,
        file_service,
        title="第一版",
        markdown_body="第一版正文。",
    )
    body_two = "第二版正文。"
    snapshot_two = ArticleSnapshot(
        title="第二版",
        summary="第二版摘要",
        markdown_body=body_two,
        disclosure="本文不含商业推广。",
        image_hashes=(),
        source_snapshot_hashes=(),
    )
    async with session_factory() as session:
        async with session.begin():
            version_two = ArticleVersion(
                article_id=article_id,
                version_no=2,
                parent_version_id=version_one_id,
                title="第二版",
                summary="第二版摘要",
                markdown_body=body_two,
                rendered_html="",
                disclosure="本文不含商业推广。",
                snapshot_hash=compute_snapshot_hash(snapshot_two),
                render_hash=compute_render_hash("", "t04-unrendered"),
                renderer_version="t04-unrendered",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="test",
            )
            session.add(version_two)
            await session.flush()
            article = await session.get(Article, article_id)
            assert article is not None
            article.current_version_id = version_two.id
        version_two_id = version_two.id

    first = await render_service.render_version(article_id, version_one_id)
    second = await render_service.render_version(article_id, version_two_id)

    assert "第一版正文" in first.rendered_html
    assert "第二版正文" not in first.rendered_html
    assert "第二版正文" in second.rendered_html
    assert "第一版正文" not in second.rendered_html
    assert first.render_hash != second.render_hash


async def test_render_failure_does_not_overwrite_existing_valid_render(
    render_environment,
) -> None:
    session_factory, file_service, render_service = render_environment
    article_id, version_id, _, _ = await _create_version(
        session_factory,
        file_service,
        title="保留有效渲染",
        markdown_body="有效内容。",
    )
    first = await render_service.render_version(article_id, version_id)

    class FailingRenderer:
        def render(self, request):
            raise RuntimeError("模拟渲染失败")

    failing_service = ArticleRenderService(
        session_factory=session_factory,
        renderer=FailingRenderer(),
    )
    reused = await failing_service.render_version(article_id, version_id)

    assert reused.reused is True
    assert reused.rendered_html == first.rendered_html


async def test_content_remains_immutable_after_rendering(render_environment) -> None:
    session_factory, file_service, render_service = render_environment
    article_id, version_id, _, _ = await _create_version(
        session_factory,
        file_service,
        title="不可变标题",
        markdown_body="不可变正文。",
    )
    await render_service.render_version(article_id, version_id)

    async with session_factory() as session:
        with pytest.raises(DBAPIError, match="article version content is immutable"):
            async with session.begin_nested():
                await session.execute(
                    update(ArticleVersion)
                    .where(ArticleVersion.id == version_id)
                    .values(title="尝试修改")
                )


async def test_rendering_update_is_one_time_only(render_environment) -> None:
    session_factory, file_service, render_service = render_environment
    article_id, version_id, _, _ = await _create_version(
        session_factory,
        file_service,
        title="只渲染一次",
        markdown_body="正文。",
    )
    result = await render_service.render_version(article_id, version_id)

    async with session_factory() as session:
        with pytest.raises(DBAPIError, match="rendering is immutable"):
            async with session.begin_nested():
                await session.execute(
                    update(ArticleVersion)
                    .where(ArticleVersion.id == version_id)
                    .values(rendered_html=result.rendered_html + "篡改")
                )
