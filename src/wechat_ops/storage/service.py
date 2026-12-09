import hashlib
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from wechat_ops.models.article import ArticleAsset
from wechat_ops.models.file import (
    FileDeletionJob,
    FileDeletionJobState,
    StorageState,
    StoredFile,
    StoredObject,
)
from wechat_ops.models.source import SourceDocument
from wechat_ops.storage.base import (
    FileInUseError,
    ObjectMetadata,
    ObjectNotFoundError,
    ObjectStorage,
    StorageCompensationError,
    StorageConflictError,
    StorageIntegrityError,
    StoredObjectMissingError,
)
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.validation import ValidatedUpload, validate_upload


@dataclass(frozen=True, slots=True)
class DeleteFileResult:
    file_id: UUID
    job_id: UUID
    completed: bool
    object_deleted: bool
    attempts: int


@dataclass(frozen=True, slots=True)
class GenerationFileCleanupResult:
    deleted_file_ids: tuple[UUID, ...]
    retained_used_file_ids: tuple[UUID, ...]
    failed_file_ids: tuple[UUID, ...]


class StoredFileService:
    """协调共享内容对象、业务文件引用和可恢复删除任务。"""

    def __init__(
        self,
        *,
        repository: SqlAlchemyStoredFileRepository,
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
            source = await self._repository.get_file(derived_from_file_id)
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

        object_record = await self._repository.get_or_create_object(
            object_key=object_key,
            sha256=validated.sha256,
            mime_type=validated.mime_type,
            size_bytes=validated.size_bytes,
        )
        failure: Exception | None = None
        file_id: UUID | None = None

        async with self._repository.lock_object(object_record.id) as (session, locked_object):
            if locked_object.storage_state is StorageState.DELETING:
                raise StorageConflictError("对象正在删除，不能建立新的业务文件引用")

            if derived_from_file_id is not None:
                source = (
                    await session.execute(
                        select(StoredFile)
                        .where(StoredFile.id == derived_from_file_id)
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if source is None:
                    raise LookupError(f"原始文件不存在: {derived_from_file_id}")

            valid, _ = await self._inspect_object(locked_object)
            if not valid:
                try:
                    await self._storage.put_object(
                        locked_object.object_key,
                        validated.content,
                        content_type=validated.mime_type,
                        sha256=validated.sha256,
                    )
                except Exception as exc:
                    failure = exc
                    locked_object.storage_state = StorageState.FAILED
                    locked_object.failure_reason = f"对象写入失败: {exc}"
                else:
                    locked_object.storage_state = StorageState.READY
                    locked_object.failure_reason = None
            else:
                locked_object.storage_state = StorageState.READY
                locked_object.failure_reason = None

            if failure is None:
                file = StoredFile(
                    content_object_id=locked_object.id,
                    content=locked_object,
                    original_name=validated.original_name,
                    derived_from_file_id=derived_from_file_id,
                    derivation_type=derivation_type,
                )
                session.add(file)
                await session.flush()
                file_id = file.id

        if failure is not None:
            raise failure
        if file_id is None:
            raise RuntimeError("文件引用创建失败")
        created = await self._repository.get_file(file_id)
        if created is None:
            raise RuntimeError("文件引用创建后无法读取")
        return created

    async def upload_generated(
        self,
        *,
        content: bytes,
        original_name: str,
        declared_mime_type: str | None,
        generation_job_id: UUID,
        generation_attempt: int,
        generation_role: str,
        derived_from_file_id: UUID | None = None,
        derivation_type: str | None = None,
    ) -> StoredFile:
        if generation_attempt <= 0:
            raise ValueError("generation_attempt 必须大于零")
        if not generation_role or len(generation_role) > 64:
            raise ValueError("generation_role 长度必须在 1 到 64 之间")
        if (derived_from_file_id is None) != (derivation_type is None):
            raise ValueError("派生文件必须同时提供 derived_from_file_id 和 derivation_type")
        if derived_from_file_id is not None:
            source = await self._repository.get_file(derived_from_file_id)
            if source is None:
                raise LookupError(f"原始文件不存在: {derived_from_file_id}")

        validated = validate_upload(
            content=content,
            original_name=original_name,
            declared_mime_type=declared_mime_type,
            max_bytes=self._max_upload_bytes,
        )
        await self._storage.ensure_bucket()
        object_record = await self._repository.get_or_create_object(
            object_key=self._object_key(validated),
            sha256=validated.sha256,
            mime_type=validated.mime_type,
            size_bytes=validated.size_bytes,
        )
        reserved = await self._repository.reserve_generation_file(
            content_object_id=object_record.id,
            original_name=validated.original_name,
            generation_job_id=generation_job_id,
            generation_attempt=generation_attempt,
            generation_role=generation_role,
            derived_from_file_id=derived_from_file_id,
            derivation_type=derivation_type,
        )
        failure: Exception | None = None
        async with self._repository.lock_object(object_record.id) as (session, locked_object):
            if locked_object.storage_state is StorageState.DELETING:
                raise StorageConflictError("对象正在删除，不能完成生成文件上传")
            valid, _ = await self._inspect_object(locked_object)
            if not valid:
                try:
                    await self._storage.put_object(
                        locked_object.object_key,
                        validated.content,
                        content_type=validated.mime_type,
                        sha256=validated.sha256,
                    )
                except Exception as exc:
                    failure = exc
                    locked_object.storage_state = StorageState.FAILED
                    locked_object.failure_reason = f"对象写入失败: {exc}"
                else:
                    locked_object.storage_state = StorageState.READY
                    locked_object.failure_reason = None
            else:
                locked_object.storage_state = StorageState.READY
                locked_object.failure_reason = None
            await session.flush()

        if failure is not None:
            raise failure
        created = await self._repository.get_file(reserved.id)
        if created is None:
            raise RuntimeError("生成文件引用创建后无法读取")
        return created

    async def cleanup_generation_files(
        self,
        generation_job_id: UUID,
        *,
        generation_attempt: int | None = None,
    ) -> GenerationFileCleanupResult:
        files = await self._repository.list_generation_files(
            generation_job_id,
            generation_attempt=generation_attempt,
        )
        deleted: list[UUID] = []
        retained: list[UUID] = []
        failed: list[UUID] = []
        for file in files:
            try:
                await self.delete_file(file.id)
            except FileInUseError:
                retained.append(file.id)
            except Exception:
                failed.append(file.id)
            else:
                deleted.append(file.id)
        return GenerationFileCleanupResult(
            deleted_file_ids=tuple(deleted),
            retained_used_file_ids=tuple(retained),
            failed_file_ids=tuple(failed),
        )

    async def read(self, file_id: UUID) -> tuple[StoredFile, bytes]:
        file = await self._get_file(file_id)
        async with self._repository.lock_object(file.content_object_id) as (
            session,
            object_record,
        ):
            if object_record.storage_state is not StorageState.READY:
                raise RuntimeError(f"存储对象尚未就绪: {object_record.storage_state.value}")
            try:
                content = await self._storage.get_object(object_record.object_key)
                metadata = await self._storage.stat_object(object_record.object_key)
            except ObjectNotFoundError as exc:
                object_record.storage_state = StorageState.FAILED
                object_record.failure_reason = "读取时对象不存在"
                await session.flush()
                raise StoredObjectMissingError("对象不存在") from exc
            reason = self._integrity_failure_reason(
                object_record,
                content,
                metadata,
            )
            if reason is not None:
                object_record.storage_state = StorageState.FAILED
                object_record.failure_reason = reason
                await session.flush()
                raise StorageIntegrityError(reason)
            file.content = object_record
            return file, content

    async def metadata(self, file_id: UUID) -> ObjectMetadata:
        file = await self._get_file(file_id)
        async with self._repository.lock_object(file.content_object_id) as (
            session,
            object_record,
        ):
            if object_record.storage_state is not StorageState.READY:
                raise RuntimeError(f"存储对象尚未就绪: {object_record.storage_state.value}")
            try:
                metadata = await self._storage.stat_object(object_record.object_key)
            except ObjectNotFoundError as exc:
                object_record.storage_state = StorageState.FAILED
                object_record.failure_reason = "元数据查询时对象不存在"
                await session.flush()
                raise StoredObjectMissingError("对象不存在") from exc
            reason = self._metadata_failure_reason(object_record, metadata)
            if reason is not None:
                object_record.storage_state = StorageState.FAILED
                object_record.failure_reason = reason
                await session.flush()
                raise StorageIntegrityError(reason)
            return metadata

    async def presigned_get_url(
        self,
        file_id: UUID,
        *,
        expires_in_seconds: int = 300,
    ) -> str:
        if not 1 <= expires_in_seconds <= self._max_presign_seconds:
            raise ValueError("预签名有效期超出允许范围")
        await self.metadata(file_id)
        file = await self._get_file(file_id)
        return await self._storage.presigned_get_url(
            file.object_key,
            expires_in_seconds=expires_in_seconds,
        )

    async def recover_object(self, object_id: UUID) -> StoredObject:
        """校验实际对象内容，并将 pending/failed 记录恢复或保留为 failed。"""
        async with self._repository.lock_object(object_id) as (session, object_record):
            if object_record.storage_state is StorageState.DELETING:
                raise StorageConflictError("对象正在删除，恢复操作不能与删除竞争")
            active_deletion_job = (
                await session.execute(
                    select(FileDeletionJob)
                    .where(
                        FileDeletionJob.stored_object_id == object_id,
                        FileDeletionJob.state != FileDeletionJobState.COMPLETED,
                    )
                    .limit(1)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if active_deletion_job is not None:
                raise StorageConflictError("对象存在未完成删除任务，应继续执行文件删除恢复")
            valid, reason = await self._inspect_object(object_record)
            if valid:
                object_record.storage_state = StorageState.READY
                object_record.failure_reason = None
            else:
                object_record.storage_state = StorageState.FAILED
                object_record.failure_reason = reason
            await session.flush()
            return object_record

    async def delete_file(self, file_id: UUID) -> DeleteFileResult:
        job = await self._repository.get_deletion_job(file_id)
        if job is not None and job.state is FileDeletionJobState.COMPLETED:
            return self._delete_result(job)

        file = await self._repository.get_file(file_id)
        if file is None:
            if job is None:
                raise LookupError(f"存储文件不存在: {file_id}")
            retry_job = await self._repository.prepare_deletion_retry(job.id)
            return await self._execute_object_deletion(retry_job)

        references: tuple[str, ...] = ()
        start_object_delete = False
        job_id: UUID | None = None
        missing_job_id: UUID | None = None

        async with self._repository.lock_object(file.content_object_id) as (
            session,
            object_record,
        ):
            locked_file = (
                await session.execute(
                    select(StoredFile).where(StoredFile.id == file_id).with_for_update()
                )
            ).scalar_one_or_none()
            if locked_file is None:
                existing_job = (
                    await session.execute(
                        select(FileDeletionJob)
                        .where(FileDeletionJob.stored_file_id == file_id)
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if existing_job is None:
                    raise LookupError(f"存储文件不存在: {file_id}")
                missing_job_id = existing_job.id

            if missing_job_id is None:
                assert locked_file is not None
                references = await self._business_references(session, file_id)
                job = (
                    await session.execute(
                        select(FileDeletionJob)
                        .where(FileDeletionJob.stored_file_id == file_id)
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if job is None:
                    job = FileDeletionJob(
                        stored_file_id=file_id,
                        stored_object_id=object_record.id,
                        object_key=object_record.object_key,
                        sha256=object_record.sha256,
                        original_name=locked_file.original_name,
                    )
                    session.add(job)
                    await session.flush()
                elif job.state is FileDeletionJobState.COMPLETED:
                    return self._delete_result(job)

                if references:
                    job.state = FileDeletionJobState.PENDING
                    job.failure_reason = "文件仍被引用: " + ", ".join(references)
                    await session.flush()
                else:
                    other_references = (
                        await session.execute(
                            select(func.count(StoredFile.id)).where(
                                StoredFile.content_object_id == object_record.id,
                                StoredFile.id != file_id,
                            )
                        )
                    ).scalar_one()
                    await session.delete(locked_file)
                    if other_references:
                        job.state = FileDeletionJobState.COMPLETED
                        job.object_deleted = False
                        job.failure_reason = None
                    else:
                        object_record.storage_state = StorageState.DELETING
                        job.state = FileDeletionJobState.DELETING
                        job.attempts += 1
                        job.failure_reason = None
                        start_object_delete = True
                    await session.flush()
                    job_id = job.id

        if missing_job_id is not None:
            retry_job = await self._repository.prepare_deletion_retry(missing_job_id)
            return await self._execute_object_deletion(retry_job)
        if references:
            raise FileInUseError(file_id, references)
        if not start_object_delete:
            if job is None:
                raise RuntimeError("删除任务未创建")
            return self._delete_result(job)
        if job_id is None:
            raise RuntimeError("删除任务未写入")
        latest_job = await self._repository.get_deletion_job(file_id)
        if latest_job is None:
            raise RuntimeError("删除任务创建后无法读取")
        return await self._execute_object_deletion(latest_job)

    async def _execute_object_deletion(self, job: FileDeletionJob) -> DeleteFileResult:
        if job.state is FileDeletionJobState.COMPLETED:
            return self._delete_result(job)
        try:
            await self._storage.delete_object(job.object_key)
        except Exception as exc:
            try:
                await self._repository.mark_deletion_failed(
                    job.id,
                    job.stored_object_id,
                    f"对象删除失败: {exc}",
                )
            except Exception as mark_error:
                raise StorageCompensationError(
                    job.object_key,
                    "对象删除失败且数据库状态无法标记 failed",
                ) from mark_error
            raise

        try:
            completed = await self._repository.finalize_deletion_job(job.id)
        except Exception as exc:
            raise StorageCompensationError(
                job.object_key,
                "对象已删除但数据库删除任务尚未完成；可使用同一文件 ID 重试",
            ) from exc
        return self._delete_result(completed)

    async def _inspect_object(self, object_record: StoredObject) -> tuple[bool, str | None]:
        try:
            content = await self._storage.get_object(object_record.object_key)
            metadata = await self._storage.stat_object(object_record.object_key)
        except ObjectNotFoundError:
            return False, "对象不存在"
        reason = self._integrity_failure_reason(
            object_record,
            content,
            metadata,
        )
        return reason is None, reason

    @classmethod
    def _integrity_failure_reason(
        cls,
        object_record: StoredObject,
        content: bytes,
        metadata: ObjectMetadata,
    ) -> str | None:
        actual_sha256 = hashlib.sha256(content).hexdigest()
        if actual_sha256 != object_record.sha256:
            return "对象内容 SHA-256 校验失败"
        if len(content) != object_record.size_bytes:
            return "对象内容大小校验失败"
        return cls._metadata_failure_reason(object_record, metadata)

    @staticmethod
    def _metadata_failure_reason(
        object_record: StoredObject,
        metadata: ObjectMetadata,
    ) -> str | None:
        if metadata.sha256 is None:
            return "对象 metadata SHA-256 缺失"
        if metadata.sha256 != object_record.sha256:
            return "对象 metadata SHA-256 校验失败"
        if metadata.size_bytes != object_record.size_bytes:
            return "对象 metadata size 校验失败"
        if metadata.content_type != object_record.mime_type:
            return "对象 metadata content type 校验失败"
        return None

    async def _business_references(
        self,
        session: AsyncSession,
        file_id: UUID,
    ) -> tuple[str, ...]:
        references: list[str] = []
        if await session.scalar(
            select(ArticleAsset.id).where(ArticleAsset.stored_file_id == file_id).limit(1)
        ):
            references.append("article_asset")
        if await session.scalar(
            select(SourceDocument.id).where(SourceDocument.raw_html_file_id == file_id).limit(1)
        ):
            references.append("source_document")
        if await session.scalar(
            select(StoredFile.id).where(StoredFile.derived_from_file_id == file_id).limit(1)
        ):
            references.append("derived_file")
        return tuple(references)

    async def _get_file(self, file_id: UUID) -> StoredFile:
        file = await self._repository.get_file(file_id)
        if file is None:
            raise LookupError(f"存储文件不存在: {file_id}")
        return file

    @staticmethod
    def _delete_result(job: FileDeletionJob) -> DeleteFileResult:
        return DeleteFileResult(
            file_id=job.stored_file_id,
            job_id=job.id,
            completed=job.state is FileDeletionJobState.COMPLETED,
            object_deleted=job.object_deleted,
            attempts=job.attempts,
        )

    @staticmethod
    def _object_key(upload: ValidatedUpload) -> str:
        sha256 = upload.sha256
        return f"files/{sha256[:2]}/{sha256[2:4]}/{sha256}{upload.extension}"
