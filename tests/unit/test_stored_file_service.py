import hashlib
import io
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from PIL import Image

from wechat_ops.models.file import StorageState, StoredFile
from wechat_ops.storage.base import (
    ObjectMetadata,
    ObjectNotFoundError,
    StorageCompensationError,
)
from wechat_ops.storage.service import StoredFileService


def _png_bytes(color: tuple[int, int, int] = (10, 120, 220)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (12, 12), color).save(buffer, format="PNG")
    return buffer.getvalue()


class MemoryObjectStorage:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str, str]] = {}
        self.fail_put = False

    async def ensure_bucket(self) -> None:
        return None

    async def put_object(
        self,
        object_key: str,
        content: bytes,
        *,
        content_type: str,
        sha256: str,
    ) -> ObjectMetadata:
        if self.fail_put:
            raise RuntimeError("模拟对象写入失败")
        self.objects[object_key] = (content, content_type, sha256)
        return ObjectMetadata(
            object_key=object_key,
            size_bytes=len(content),
            content_type=content_type,
            etag="memory-etag",
            sha256=sha256,
            last_modified=datetime.now(UTC),
        )

    async def get_object(self, object_key: str) -> bytes:
        try:
            return self.objects[object_key][0]
        except KeyError as exc:
            raise ObjectNotFoundError(object_key) from exc

    async def stat_object(self, object_key: str) -> ObjectMetadata:
        try:
            content, content_type, sha256 = self.objects[object_key]
        except KeyError as exc:
            raise ObjectNotFoundError(object_key) from exc
        return ObjectMetadata(
            object_key=object_key,
            size_bytes=len(content),
            content_type=content_type,
            etag="memory-etag",
            sha256=sha256,
            last_modified=datetime.now(UTC),
        )

    async def delete_object(self, object_key: str) -> None:
        self.objects.pop(object_key, None)

    async def presigned_get_url(
        self,
        object_key: str,
        *,
        expires_in_seconds: int = 300,
    ) -> str:
        if object_key not in self.objects:
            raise ObjectNotFoundError(object_key)
        return f"https://storage.example/{object_key}?expires={expires_in_seconds}"


class MemoryStoredFileRepository:
    def __init__(self) -> None:
        self.rows: dict[str, StoredFile] = {}
        self.fail_mark_ready = False

    async def get_by_id(self, file_id):
        return self.rows.get(str(file_id))

    async def get_by_sha256(self, sha256: str):
        return next((row for row in self.rows.values() if row.sha256 == sha256), None)

    async def create_pending(self, **values) -> StoredFile:
        existing = await self.get_by_sha256(values["sha256"])
        if existing is not None:
            return existing
        row = StoredFile(
            id=uuid4(),
            object_key=values["object_key"],
            sha256=values["sha256"],
            mime_type=values["mime_type"],
            size_bytes=values["size_bytes"],
            original_name=values["original_name"],
            storage_state=values["storage_state"],
            derived_from_file_id=values.get("derived_from_file_id"),
            derivation_type=values.get("derivation_type"),
            failure_reason=None,
        )
        self.rows[str(row.id)] = row
        return row

    async def update_state(self, file_id, state: StorageState, reason: str | None = None):
        row = self.rows[str(file_id)]
        if self.fail_mark_ready and state is StorageState.READY:
            raise RuntimeError("模拟数据库提交失败")
        row.storage_state = state
        row.failure_reason = reason
        return row


def _service(storage, repository) -> StoredFileService:
    return StoredFileService(
        repository=repository,
        storage=storage,
        max_upload_bytes=1024 * 1024,
    )


async def test_upload_is_idempotent_for_same_content() -> None:
    storage = MemoryObjectStorage()
    repository = MemoryStoredFileRepository()
    service = _service(storage, repository)
    content = _png_bytes()

    first = await service.upload(
        content=content,
        original_name="封面.png",
        declared_mime_type="image/png",
    )
    second = await service.upload(
        content=content,
        original_name="重复封面.png",
        declared_mime_type="image/png",
    )

    assert second.id == first.id
    assert len(repository.rows) == 1
    assert len(storage.objects) == 1
    assert first.sha256 == hashlib.sha256(content).hexdigest()
    assert first.storage_state is StorageState.READY


async def test_object_write_failure_marks_database_record_failed() -> None:
    storage = MemoryObjectStorage()
    storage.fail_put = True
    repository = MemoryStoredFileRepository()
    service = _service(storage, repository)

    with pytest.raises(RuntimeError, match="对象写入失败"):
        await service.upload(
            content=_png_bytes((90, 30, 10)),
            original_name="失败.png",
            declared_mime_type="image/png",
        )

    row = next(iter(repository.rows.values()))
    assert row.storage_state is StorageState.FAILED
    assert row.failure_reason is not None
    assert storage.objects == {}


async def test_database_ready_failure_leaves_trackable_pending_record() -> None:
    storage = MemoryObjectStorage()
    repository = MemoryStoredFileRepository()
    repository.fail_mark_ready = True
    service = _service(storage, repository)

    with pytest.raises(StorageCompensationError) as error:
        await service.upload(
            content=_png_bytes((3, 80, 5)),
            original_name="待补偿.png",
            declared_mime_type="image/png",
        )

    row = next(iter(repository.rows.values()))
    assert row.storage_state is StorageState.PENDING
    assert row.object_key in storage.objects
    assert error.value.object_key == row.object_key


async def test_presigned_url_uses_short_expiry_and_ready_record() -> None:
    storage = MemoryObjectStorage()
    repository = MemoryStoredFileRepository()
    service = _service(storage, repository)
    stored = await service.upload(
        content=_png_bytes((4, 5, 6)),
        original_name="访问.png",
        declared_mime_type="image/png",
    )

    url = await service.presigned_get_url(stored.id, expires_in_seconds=120)

    assert "expires=120" in url
    assert stored.object_key in url
