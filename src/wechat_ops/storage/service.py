from uuid import UUID

from wechat_ops.models.file import StorageState, StoredFile
from wechat_ops.storage.base import (
    ObjectMetadata,
    ObjectNotFoundError,
    ObjectStorage,
    StorageCompensationError,
)
from wechat_ops.storage.repository import StoredFileRepository
from wechat_ops.storage.validation import ValidatedUpload, validate_upload


class StoredFileService:
    """协调私有对象存储与 stored_files，并通过 pending 状态保留崩溃窗口。"""

    def __init__(
        self,
        *,
        repository: StoredFileRepository,
        storage: ObjectStorage,
        max_upload_bytes: int,
        max_presign_seconds: int = 900,
    ) -> None:
        if max_upload_bytes <= 0:
            raise ValueError("max_upload_bytes 必须大于零")
        if not 1 <= max_presign_seconds <= 900:
            raise ValueError("max_presign_seconds 必须在 1 到 900 秒之间")
        self._repository = repository
        self._storage = storage
        self._max_upload_bytes = max_upload_bytes
        self._max_presign_seconds = max_presign_seconds

    async def upload(
        self,
        *,
        content: bytes,
        original_name: str,
        declared_mime_type: str | None,
        derived_from_file_id: UUID | None = None,
        derivation_type: str | None = None,
    ) -> StoredFile:
        if (derived_from_file_id is None) != (derivation_type is None):
            raise ValueError("派生文件必须同时提供 derived_from_file_id 和 derivation_type")
        if derived_from_file_id is not None:
            source = await self._repository.get_by_id(derived_from_file_id)
            if source is None:
                raise LookupError(f"原始文件不存在: {derived_from_file_id}")

        validated = validate_upload(
            content=content,
            original_name=original_name,
            declared_mime_type=declared_mime_type,
            max_bytes=self._max_upload_bytes,
        )
        object_key = self._object_key(validated)
        await self._storage.ensure_bucket()

        existing = await self._repository.get_by_sha256(validated.sha256)
        if existing is not None and existing.storage_state is StorageState.READY:
            if await self._object_is_valid(existing):
                return existing

        record = await self._repository.create_pending(
            object_key=object_key,
            sha256=validated.sha256,
            mime_type=validated.mime_type,
            size_bytes=validated.size_bytes,
            original_name=validated.original_name,
            storage_state=StorageState.PENDING,
            derived_from_file_id=derived_from_file_id,
            derivation_type=derivation_type,
        )

        try:
            await self._storage.put_object(
                record.object_key,
                validated.content,
                content_type=validated.mime_type,
                sha256=validated.sha256,
            )
        except Exception as exc:
            await self._mark_failed_or_raise(record, f"对象写入失败: {exc}")
            raise

        try:
            return await self._repository.update_state(
                record.id,
                StorageState.READY,
            )
        except Exception as exc:
            raise StorageCompensationError(
                record.object_key,
                "对象已写入但数据库未确认 ready；pending 记录可用于恢复",
            ) from exc

    async def read(self, file_id: UUID) -> tuple[StoredFile, bytes]:
        record = await self._ready_record(file_id)
        content = await self._storage.get_object(record.object_key)
        return record, content

    async def metadata(self, file_id: UUID) -> ObjectMetadata:
        record = await self._ready_record(file_id)
        return await self._storage.stat_object(record.object_key)

    async def presigned_get_url(
        self,
        file_id: UUID,
        *,
        expires_in_seconds: int = 300,
    ) -> str:
        if not 1 <= expires_in_seconds <= self._max_presign_seconds:
            raise ValueError("预签名有效期超出允许范围")
        record = await self._ready_record(file_id)
        return await self._storage.presigned_get_url(
            record.object_key,
            expires_in_seconds=expires_in_seconds,
        )

    async def _object_is_valid(self, record: StoredFile) -> bool:
        try:
            metadata = await self._storage.stat_object(record.object_key)
        except ObjectNotFoundError:
            await self._repository.update_state(record.id, StorageState.PENDING)
            return False
        return (
            metadata.sha256 == record.sha256
            and metadata.size_bytes == record.size_bytes
            and metadata.content_type == record.mime_type
        )

    async def _mark_failed_or_raise(self, record: StoredFile, reason: str) -> None:
        try:
            await self._repository.update_state(
                record.id,
                StorageState.FAILED,
                reason,
            )
        except Exception as mark_error:
            raise StorageCompensationError(
                record.object_key,
                "对象写入失败且数据库状态无法标记 failed",
            ) from mark_error

    async def _ready_record(self, file_id: UUID) -> StoredFile:
        record = await self._repository.get_by_id(file_id)
        if record is None:
            raise LookupError(f"存储文件不存在: {file_id}")
        if record.storage_state is not StorageState.READY:
            raise RuntimeError(f"存储文件尚未就绪: {record.storage_state.value}")
        return record

    @staticmethod
    def _object_key(upload: ValidatedUpload) -> str:
        sha256 = upload.sha256
        return f"files/{sha256[:2]}/{sha256[2:4]}/{sha256}{upload.extension}"
