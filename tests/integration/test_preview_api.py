import hashlib
import io
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.support.storage import MemoryObjectStorage
from wechat_ops.api.dependencies import ApplicationServices
from wechat_ops.domain.statuses import AuditStatus, ProductionStatus, PublicationStatus
from wechat_ops.domain.versioning import ArticleSnapshot, compute_render_hash, compute_snapshot_hash
from wechat_ops.health import DependencyStatus, HealthReport
from wechat_ops.main import create_app
from wechat_ops.model_providers.fake import FakeModelProvider
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import (
    Article,
    ArticleAsset,
    ArticleVersion,
    AssetSourceType,
    AssetType,
)
from wechat_ops.models.file import StorageState, StoredFile, StoredObject
from wechat_ops.publication.service import PublicationEligibilityService
from wechat_ops.qa.service import ArticleQAService
from wechat_ops.rendering.service import ArticleRenderService
from wechat_ops.review.service import ReviewService
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService
from wechat_ops.versions.service import RevisionService


class StubHealthService:
    async def check(self) -> HealthReport:
        return HealthReport(
            status="ok",
            checks={
                "app": DependencyStatus(status="ok"),
                "postgres": DependencyStatus(status="ok"),
                "redis": DependencyStatus(status="ok"),
                "minio": DependencyStatus(status="ok"),
            },
            checked_at=datetime.now(UTC),
        )


class ReadFailingStorage(MemoryObjectStorage):
    def __init__(self) -> None:
        super().__init__()
        self.fail_reads = False

    async def get_object(self, object_key: str) -> bytes:
        if self.fail_reads:
            from wechat_ops.storage.base import ObjectNotFoundError

            raise ObjectNotFoundError(object_key)
        return await super().get_object(object_key)


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (24, 16), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _image_bytes(
    image_format: str,
    color: tuple[int, int, int] = (20, 80, 120),
) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (24, 16), color).save(buffer, format=image_format)
    return buffer.getvalue()


async def _create_preview_data(
    session_factory,
    file_service: StoredFileService,
    *,
    title: str,
) -> tuple:
    cover = await file_service.upload(
        content=_png_bytes((10, 90, 50)),
        original_name="cover.png",
        declared_mime_type="image/png",
    )
    inline = await file_service.upload(
        content=_png_bytes((120, 70, 30)),
        original_name="inline.png",
        declared_mime_type="image/png",
    )
    markdown_body = f"## 行为观察\n\n正文内容。\n\n![配图](asset:{inline.id})"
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
                summary="预览摘要",
                markdown_body=markdown_body,
                disclosure="本文不含商业推广。",
                image_hashes=(cover.sha256, inline.sha256),
                source_snapshot_hashes=(),
            )
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                title=title,
                summary="预览摘要",
                markdown_body=markdown_body,
                rendered_html="",
                disclosure="本文不含商业推广。",
                snapshot_hash=compute_snapshot_hash(snapshot),
                render_hash=compute_render_hash("", "t04-unrendered"),
                renderer_version="t04-unrendered",
                production_status=ProductionStatus.GENERATED,
                audit_status=AuditStatus.NOT_SUBMITTED,
                publication_status=PublicationStatus.NOT_ENTERED,
                created_by="test",
            )
            session.add(version)
            await session.flush()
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
        return article.id, version.id, cover.id, inline.id


async def _attach_existing_file(
    session_factory,
    version_id,
    stored_file_id,
    *,
    asset_type: AssetType = AssetType.INLINE,
) -> None:
    async with session_factory() as session:
        async with session.begin():
            session.add(
                ArticleAsset(
                    article_version_id=version_id,
                    stored_file_id=stored_file_id,
                    asset_type=asset_type,
                    source_type=AssetSourceType.AI_GENERATED,
                    prompt="mime test",
                    license_note="test",
                    width=24,
                    height=16,
                    cost_amount=Decimal("0"),
                    currency="CNY",
                )
            )


async def _create_arbitrary_stored_file(
    session_factory,
    storage: ReadFailingStorage,
    *,
    content: bytes,
    mime_type: str,
    original_name: str,
):
    sha256 = hashlib.sha256(content).hexdigest()
    object_key = f"mime-tests/{uuid4()}"
    await storage.put_object(
        object_key,
        content,
        content_type=mime_type,
        sha256=sha256,
    )
    async with session_factory() as session:
        async with session.begin():
            object_record = StoredObject(
                sha256=sha256,
                object_key=object_key,
                mime_type=mime_type,
                size_bytes=len(content),
                storage_state=StorageState.READY,
            )
            session.add(object_record)
            await session.flush()
            stored_file = StoredFile(
                content_object_id=object_record.id,
                original_name=original_name,
            )
            session.add(stored_file)
            await session.flush()
        return stored_file.id


@pytest.fixture
async def preview_api_environment(migrated_database: str):
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    storage = ReadFailingStorage()
    file_service = StoredFileService(
        repository=SqlAlchemyStoredFileRepository(session_factory),
        storage=storage,
        max_upload_bytes=2 * 1024 * 1024,
    )
    render_service = ArticleRenderService(session_factory=session_factory)
    services = ApplicationServices(
        session_factory=session_factory,
        file_service=file_service,
        render_service=render_service,
        qa_service=ArticleQAService(
            session_factory=session_factory,
            provider=FakeModelProvider(),
            job_type=f"preview-qa-{uuid4()}",
        ),
        review_service=ReviewService(session_factory=session_factory),
        revision_service=RevisionService(session_factory=session_factory),
        publication_eligibility_service=PublicationEligibilityService(
            session_factory=session_factory
        ),
    )
    app = create_app(
        health_service=StubHealthService(),
        application_services=services,
    )
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            yield client, session_factory, file_service, storage
    finally:
        await engine.dispose()


async def test_preview_api_returns_persisted_html_and_private_assets(
    preview_api_environment,
) -> None:
    client, session_factory, file_service, _ = preview_api_environment
    article_id, version_id, cover_id, inline_id = await _create_preview_data(
        session_factory,
        file_service,
        title="猫为什么总爱踩奶",
    )

    response = await client.get(f"/api/articles/{article_id}/versions/{version_id}/preview")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "猫为什么总爱踩奶" in response.text
    assert "预览摘要" in response.text
    assert "正文内容" in response.text
    assert str(cover_id) in response.text
    assert str(inline_id) in response.text
    assert "minio" not in response.text.lower()
    assert "default-src 'none'" in response.headers["content-security-policy"]

    cover_response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/assets/{cover_id}"
    )
    inline_response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/assets/{inline_id}"
    )
    assert cover_response.status_code == 200
    assert cover_response.headers["content-type"] == "image/png"
    assert cover_response.content.startswith(b"\x89PNG")
    assert inline_response.status_code == 200

    async with session_factory() as session:
        version = await session.get(ArticleVersion, version_id)
    assert version is not None
    assert version.rendered_html == response.text


async def test_preview_api_never_falls_back_to_another_version(
    preview_api_environment,
) -> None:
    client, session_factory, file_service, _ = preview_api_environment
    article_id, _, _, _ = await _create_preview_data(
        session_factory,
        file_service,
        title="文章正文",
    )
    _, other_version_id, _, _ = await _create_preview_data(
        session_factory,
        file_service,
        title="其他文章正文",
    )

    response = await client.get(f"/api/articles/{article_id}/versions/{other_version_id}/preview")

    assert response.status_code == 404
    assert response.json()["detail"] == "文章版本不存在"


@pytest.mark.parametrize(
    ("image_format", "mime_type", "extension"),
    [
        ("PNG", "image/png", ".png"),
        ("JPEG", "image/jpeg", ".jpg"),
        ("WEBP", "image/webp", ".webp"),
    ],
)
async def test_asset_proxy_accepts_supported_image_mime_types(
    preview_api_environment,
    image_format: str,
    mime_type: str,
    extension: str,
) -> None:
    client, session_factory, file_service, _ = preview_api_environment
    article_id, version_id, cover_id, _ = await _create_preview_data(
        session_factory,
        file_service,
        title=f"{image_format} 图片预览",
    )
    if image_format == "PNG":
        stored_file_id = cover_id
    else:
        stored = await file_service.upload(
            content=_image_bytes(image_format),
            original_name=f"asset{extension}",
            declared_mime_type=mime_type,
        )
        await _attach_existing_file(session_factory, version_id, stored.id)
        stored_file_id = stored.id

    response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/assets/{stored_file_id}"
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == mime_type
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "private, max-age=300"


async def test_asset_proxy_rejects_html_asset(
    preview_api_environment,
) -> None:
    client, session_factory, file_service, _ = preview_api_environment
    article_id, version_id, _, _ = await _create_preview_data(
        session_factory,
        file_service,
        title="HTML 注入测试",
    )
    html_file = await file_service.upload(
        content=b"<!doctype html><html><body><script>alert(1)</script></body></html>",
        original_name="payload.html",
        declared_mime_type="text/html",
    )
    await _attach_existing_file(session_factory, version_id, html_file.id)

    response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/assets/{html_file.id}"
    )

    assert response.status_code == 415
    assert response.json()["detail"] == "文件不是受支持的图片类型"
    assert b"<script>" not in response.content


async def test_asset_proxy_rejects_plain_text_asset(
    preview_api_environment,
) -> None:
    client, session_factory, file_service, storage = preview_api_environment
    article_id, version_id, _, _ = await _create_preview_data(
        session_factory,
        file_service,
        title="纯文本测试",
    )
    text_file_id = await _create_arbitrary_stored_file(
        session_factory,
        storage,
        content=b"plain text content " + uuid4().bytes,
        mime_type="text/plain",
        original_name="payload.txt",
    )
    await _attach_existing_file(session_factory, version_id, text_file_id)

    response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/assets/{text_file_id}"
    )

    assert response.status_code == 415
    assert response.json()["detail"] == "文件不是受支持的图片类型"
    assert b"plain text content" not in response.content


async def test_asset_proxy_rejects_unsupported_binary_mime(
    preview_api_environment,
) -> None:
    client, session_factory, file_service, storage = preview_api_environment
    article_id, version_id, _, _ = await _create_preview_data(
        session_factory,
        file_service,
        title="非法 MIME 测试",
    )
    binary_id = await _create_arbitrary_stored_file(
        session_factory,
        storage,
        content=b"\x00\x01binary" + uuid4().bytes,
        mime_type="application/octet-stream",
        original_name="payload.bin",
    )
    await _attach_existing_file(session_factory, version_id, binary_id)

    response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/assets/{binary_id}"
    )

    assert response.status_code == 415
    assert response.json()["detail"] == "文件不是受支持的图片类型"


async def test_asset_from_another_version_is_not_accessible(
    preview_api_environment,
) -> None:
    client, session_factory, file_service, _ = preview_api_environment
    article_id, version_id, _, _ = await _create_preview_data(
        session_factory,
        file_service,
        title="当前文章",
    )
    _, _, other_cover_id, _ = await _create_preview_data(
        session_factory,
        file_service,
        title="其他文章",
    )

    response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/assets/{other_cover_id}"
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "图片不属于指定文章版本"


async def test_missing_private_object_returns_clear_error(
    preview_api_environment,
) -> None:
    client, session_factory, file_service, storage = preview_api_environment
    article_id, version_id, cover_id, _ = await _create_preview_data(
        session_factory,
        file_service,
        title="图片缺失",
    )
    storage.fail_reads = True

    response = await client.get(
        f"/api/articles/{article_id}/versions/{version_id}/assets/{cover_id}"
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "图片对象不存在"


async def test_management_preview_page_uses_same_real_version(
    preview_api_environment,
) -> None:
    client, session_factory, file_service, _ = preview_api_environment
    article_id, version_id, _, _ = await _create_preview_data(
        session_factory,
        file_service,
        title="管理端预览标题",
    )

    response = await client.get(f"/preview/articles/{article_id}/versions/{version_id}")

    assert response.status_code == 200
    assert "管理端预览标题" in response.text
    assert "viewport" in response.text
