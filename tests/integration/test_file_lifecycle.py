import asyncio
import hashlib
import io
from datetime import UTC, datetime
from uuid import uuid4

import pytest
import pytest_asyncio
from PIL import Image, PngImagePlugin
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.support.storage import MemoryObjectStorage
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import (
    Article,
    ArticleAsset,
    ArticleVersion,
    AssetSourceType,
    AssetType,
)
from wechat_ops.models.file import (
    FileDeletionJobState,
    StorageState,
)
from wechat_ops.models.source import SourceDocument
from wechat_ops.storage.base import (
    FileInUseError,
    StorageCompensationError,
    StorageConflictError,
    StorageError,
)
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService


def _png_bytes(color: tuple[int, int, int] = (10, 120, 220)) -> bytes:
    buffer = io.BytesIO()
    marker = PngImagePlugin.PngInfo()
    marker.add_text("test_id", uuid4().hex)
    Image.new("RGB", (12, 12), color).save(buffer, format="PNG", pnginfo=marker)
    return buffer.getvalue()


@pytest_asyncio.fixture
async def lifecycle_environment(migrated_database: str):
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    repository = SqlAlchemyStoredFileRepository(session_factory)
    storage = MemoryObjectStorage()
    service = StoredFileService(
        repository=repository,
        storage=storage,
        max_upload_bytes=2 * 1024 * 1024,
    )
    try:
        yield service, repository, storage, session_factory
    finally:
        await engine.dispose()


async def _create_article_asset(session_factory, stored_file_id) -> None:
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"宠物行为研究所-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            version = ArticleVersion(
                article_id=article.id,
                version_no=1,
                title="文章",
                summary="",
                markdown_body="正文",
                rendered_html="<p>正文</p>",
                disclosure="",
                snapshot_hash="a" * 64,
                render_hash="b" * 64,
                renderer_version="v1",
                created_by="test",
            )
            session.add(version)
            await session.flush()
            session.add(
                ArticleAsset(
                    article_version_id=version.id,
                    stored_file_id=stored_file_id,
                    asset_type=AssetType.COVER,
                    source_type=AssetSourceType.USER_PROVIDED,
                    prompt="",
                    license_note="测试",
                    width=12,
                    height=12,
                    cost_amount=0,
                    currency="CNY",
                )
            )


async def _create_source_reference(session_factory, stored_file_id) -> None:
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(name=f"宠物行为研究所-{uuid4()}")
            session.add(account)
            await session.flush()
            article = Article(account_id=account.id)
            session.add(article)
            await session.flush()
            session.add(
                SourceDocument(
                    article_id=article.id,
                    title="来源",
                    publisher="测试机构",
                    source_url="https://example.com/source",
                    canonical_url="https://example.com/source",
                    published_at=datetime.now(UTC),
                    fetched_at=datetime.now(UTC),
                    source_tier="professional",
                    raw_text="来源原文",
                    raw_html_file_id=stored_file_id,
                    content_hash=hashlib.sha256(b"source").hexdigest(),
                )
            )


async def test_same_content_creates_two_business_references(
    lifecycle_environment,
) -> None:
    service, _, storage, _ = lifecycle_environment
    content = _png_bytes()

    first = await service.upload(
        content=content,
        original_name="封面一.png",
        declared_mime_type="image/png",
    )
    second = await service.upload(
        content=content,
        original_name="封面二.png",
        declared_mime_type="image/png",
    )

    assert first.id != second.id
    assert first.content_object_id == second.content_object_id
    assert first.sha256 == second.sha256 == hashlib.sha256(content).hexdigest()
    assert len(storage.objects) == 1


async def test_identical_processed_content_keeps_derivation_relation(
    lifecycle_environment,
) -> None:
    service, _, storage, _ = lifecycle_environment
    content = _png_bytes((30, 60, 90))
    original = await service.upload(
        content=content,
        original_name="原图.png",
        declared_mime_type="image/png",
    )

    processed = await service.upload(
        content=content,
        original_name="处理图.png",
        declared_mime_type="image/png",
        derived_from_file_id=original.id,
        derivation_type="image_processed",
    )

    assert processed.id != original.id
    assert processed.content_object_id == original.content_object_id
    assert processed.derived_from_file_id == original.id
    assert processed.derivation_type == "image_processed"
    assert len(storage.objects) == 1

    with pytest.raises(FileInUseError):
        await service.delete_file(original.id)


async def test_delete_unreferenced_file_is_idempotent(
    lifecycle_environment,
) -> None:
    service, repository, storage, _ = lifecycle_environment
    stored = await service.upload(
        content=_png_bytes((1, 2, 3)),
        original_name="孤立文件.png",
        declared_mime_type="image/png",
    )

    first = await service.delete_file(stored.id)
    second = await service.delete_file(stored.id)

    assert first.completed is True
    assert first.object_deleted is True
    assert second.completed is True
    assert storage.delete_count == 1
    assert await repository.get_file(stored.id) is None
    assert await repository.get_object(stored.content_object_id) is None


async def test_object_write_failure_keeps_trackable_failed_object(
    lifecycle_environment,
) -> None:
    service, repository, storage, _ = lifecycle_environment
    storage.fail_put = True
    content = _png_bytes((2, 12, 22))
    sha256 = hashlib.sha256(content).hexdigest()

    with pytest.raises(StorageError, match="写入失败"):
        await service.upload(
            content=content,
            original_name="写入失败.png",
            declared_mime_type="image/png",
        )

    object_record = await repository.get_object_by_sha256(sha256)
    assert object_record is not None
    assert object_record.storage_state is StorageState.FAILED
    assert object_record.failure_reason is not None
    assert storage.objects == {}


async def test_delete_shared_reference_keeps_object_and_other_file(
    lifecycle_environment,
) -> None:
    service, _, storage, _ = lifecycle_environment
    content = _png_bytes((40, 50, 60))
    first = await service.upload(
        content=content,
        original_name="共享一.png",
        declared_mime_type="image/png",
    )
    second = await service.upload(
        content=content,
        original_name="共享二.png",
        declared_mime_type="image/png",
    )

    result = await service.delete_file(first.id)
    fetched, returned = await service.read(second.id)

    assert result.completed is True
    assert result.object_deleted is False
    assert fetched.id == second.id
    assert returned == content
    assert len(storage.objects) == 1

    final_result = await service.delete_file(second.id)
    assert final_result.object_deleted is True
    assert storage.objects == {}


async def test_delete_rejects_article_asset_and_source_references(
    lifecycle_environment,
) -> None:
    service, _, storage, session_factory = lifecycle_environment
    asset_file = await service.upload(
        content=_png_bytes((70, 20, 30)),
        original_name="文章资源.png",
        declared_mime_type="image/png",
    )
    source_file = await service.upload(
        content=_png_bytes((80, 30, 40)),
        original_name="来源文件.png",
        declared_mime_type="image/png",
    )
    await _create_article_asset(session_factory, asset_file.id)
    await _create_source_reference(session_factory, source_file.id)

    with pytest.raises(FileInUseError, match="article_asset"):
        await service.delete_file(asset_file.id)
    with pytest.raises(FileInUseError, match="source_document"):
        await service.delete_file(source_file.id)
    assert len(storage.objects) == 2


async def test_object_delete_failure_can_be_retried(
    lifecycle_environment,
) -> None:
    service, repository, storage, _ = lifecycle_environment
    stored = await service.upload(
        content=_png_bytes((90, 10, 20)),
        original_name="删除失败.png",
        declared_mime_type="image/png",
    )
    storage.fail_delete = True

    with pytest.raises(StorageError, match="删除失败"):
        await service.delete_file(stored.id)

    job = await repository.get_deletion_job(stored.id)
    assert job is not None
    assert job.state is FileDeletionJobState.FAILED
    assert job.failure_reason is not None
    with pytest.raises(StorageConflictError, match="删除任务"):
        await service.recover_object(stored.content_object_id)

    storage.fail_delete = False
    result = await service.delete_file(stored.id)
    assert result.completed is True
    assert result.object_deleted is True


class FailingFinalizeRepository(SqlAlchemyStoredFileRepository):
    fail_next_finalize = True

    async def finalize_deletion_job(self, job_id):
        if self.fail_next_finalize:
            self.fail_next_finalize = False
            raise RuntimeError("模拟数据库最终确认失败")
        return await super().finalize_deletion_job(job_id)


async def test_object_deleted_but_db_finalize_failure_is_recoverable(
    migrated_database: str,
) -> None:
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    repository = FailingFinalizeRepository(session_factory)
    storage = MemoryObjectStorage()
    service = StoredFileService(
        repository=repository,
        storage=storage,
        max_upload_bytes=2 * 1024 * 1024,
    )
    stored = await service.upload(
        content=_png_bytes((100, 110, 120)),
        original_name="数据库失败.png",
        declared_mime_type="image/png",
    )

    with pytest.raises(StorageCompensationError):
        await service.delete_file(stored.id)
    assert storage.objects == {}
    job = await repository.get_deletion_job(stored.id)
    assert job is not None
    assert job.state is FileDeletionJobState.DELETING

    result = await service.delete_file(stored.id)
    assert result.completed is True
    assert result.object_deleted is True
    await engine.dispose()


async def test_pending_and_failed_object_recovery(
    lifecycle_environment,
) -> None:
    service, repository, storage, _ = lifecycle_environment
    content = _png_bytes((5, 15, 25))
    sha256 = hashlib.sha256(content).hexdigest()
    object_record = await repository.get_or_create_object(
        object_key=f"files/test/{sha256}.png",
        sha256=sha256,
        mime_type="image/png",
        size_bytes=len(content),
    )
    await storage.put_object(
        object_record.object_key,
        content,
        content_type="image/png",
        sha256=sha256,
    )

    recovered = await service.recover_object(object_record.id)
    assert recovered.storage_state is StorageState.READY
    repeated = await service.recover_object(object_record.id)
    assert repeated.storage_state is StorageState.READY

    missing_content = _png_bytes((6, 16, 26))
    missing = await repository.get_or_create_object(
        object_key=f"files/test/{hashlib.sha256(missing_content).hexdigest()}.png",
        sha256=hashlib.sha256(missing_content).hexdigest(),
        mime_type="image/png",
        size_bytes=len(missing_content),
    )
    failed = await service.recover_object(missing.id)
    assert failed.storage_state is StorageState.FAILED
    assert failed.failure_reason is not None

    failed_content = _png_bytes((11, 21, 31))
    failed_sha = hashlib.sha256(failed_content).hexdigest()
    failed_with_object = await repository.get_or_create_object(
        object_key=f"files/test/{failed_sha}.png",
        sha256=failed_sha,
        mime_type="image/png",
        size_bytes=len(failed_content),
    )
    await storage.put_object(
        failed_with_object.object_key,
        failed_content,
        content_type="image/png",
        sha256=failed_sha,
    )
    async with repository.lock_object(failed_with_object.id) as (session, object_record):
        object_record.storage_state = StorageState.FAILED
        object_record.failure_reason = "模拟历史失败"
        await session.flush()

    restored = await service.recover_object(failed_with_object.id)
    assert restored.storage_state is StorageState.READY
    assert restored.failure_reason is None


async def test_recovery_rejects_metadata_mismatch(
    lifecycle_environment,
) -> None:
    service, repository, storage, _ = lifecycle_environment
    expected = _png_bytes((7, 17, 27))
    expected_sha = hashlib.sha256(expected).hexdigest()
    object_record = await repository.get_or_create_object(
        object_key=f"files/test/{expected_sha}.png",
        sha256=expected_sha,
        mime_type="image/png",
        size_bytes=len(expected),
    )
    wrong = _png_bytes((8, 18, 28))
    await storage.put_object(
        object_record.object_key,
        wrong,
        content_type="image/png",
        sha256=hashlib.sha256(wrong).hexdigest(),
    )

    recovered = await service.recover_object(object_record.id)

    assert recovered.storage_state is StorageState.FAILED
    assert "校验" in (recovered.failure_reason or "")


async def test_upload_and_recovery_serialize_on_object_lock(
    lifecycle_environment,
) -> None:
    service, repository, storage, _ = lifecycle_environment
    content = _png_bytes((9, 19, 29))
    sha256 = hashlib.sha256(content).hexdigest()
    object_record = await repository.get_or_create_object(
        object_key=f"files/test/{sha256}.png",
        sha256=sha256,
        mime_type="image/png",
        size_bytes=len(content),
    )
    storage.block_put = True

    upload_task = asyncio.create_task(
        service.upload(
            content=content,
            original_name="并发上传.png",
            declared_mime_type="image/png",
        )
    )
    await asyncio.wait_for(storage.put_started.wait(), timeout=2)
    recovery_task = asyncio.create_task(service.recover_object(object_record.id))
    await asyncio.sleep(0.05)
    assert recovery_task.done() is False

    storage.release_put.set()
    uploaded, recovered = await asyncio.gather(upload_task, recovery_task)

    assert uploaded.content_object_id == object_record.id
    assert recovered.storage_state is StorageState.READY
    assert len(storage.objects) == 1
