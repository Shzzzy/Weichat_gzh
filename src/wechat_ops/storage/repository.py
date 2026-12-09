from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import joinedload

from wechat_ops.models.file import (
    FileDeletionJob,
    FileDeletionJobState,
    StorageState,
    StoredFile,
    StoredObject,
)
from wechat_ops.storage.base import StorageConflictError


class SqlAlchemyStoredFileRepository:
    """持久化共享对象和业务文件引用，并提供固定行锁边界。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_file(self, file_id: UUID) -> StoredFile | None:
        async with self._session_factory() as session:
            return (
                await session.execute(
                    select(StoredFile)
                    .options(joinedload(StoredFile.content))
                    .where(StoredFile.id == file_id)
                )
            ).scalar_one_or_none()

    async def get_object(self, object_id: UUID) -> StoredObject | None:
        async with self._session_factory() as session:
            return await session.get(StoredObject, object_id)

    async def get_object_by_sha256(self, sha256: str) -> StoredObject | None:
        async with self._session_factory() as session:
            return (
                await session.execute(select(StoredObject).where(StoredObject.sha256 == sha256))
            ).scalar_one_or_none()

    async def reserve_generation_file(
        self,
        *,
        content_object_id: UUID,
        original_name: str,
        generation_job_id: UUID,
        generation_attempt: int,
        generation_role: str,
        derived_from_file_id: UUID | None,
        derivation_type: str | None,
    ) -> StoredFile:
        async with self._session_factory() as session:
            async with session.begin():
                statement = (
                    insert(StoredFile)
                    .values(
                        content_object_id=content_object_id,
                        original_name=original_name,
                        generation_job_id=generation_job_id,
                        generation_attempt=generation_attempt,
                        generation_role=generation_role,
                        derived_from_file_id=derived_from_file_id,
                        derivation_type=derivation_type,
                    )
                    .on_conflict_do_nothing(
                        index_elements=[
                            StoredFile.generation_job_id,
                            StoredFile.generation_attempt,
                            StoredFile.generation_role,
                        ]
                    )
                    .returning(StoredFile.id)
                )
                inserted_id = (await session.execute(statement)).scalar_one_or_none()
                if inserted_id is None:
                    existing = (
                        await session.execute(
                            select(StoredFile)
                            .options(joinedload(StoredFile.content))
                            .where(
                                StoredFile.generation_job_id == generation_job_id,
                                StoredFile.generation_attempt == generation_attempt,
                                StoredFile.generation_role == generation_role,
                            )
                        )
                    ).scalar_one()
                    if existing.content_object_id != content_object_id:
                        raise StorageConflictError("同一生成任务角色已绑定不同内容对象")
                    return existing
                file = (
                    await session.execute(
                        select(StoredFile)
                        .options(joinedload(StoredFile.content))
                        .where(StoredFile.id == inserted_id)
                    )
                ).scalar_one()
                return file

    async def list_generation_files(
        self,
        generation_job_id: UUID,
        *,
        generation_attempt: int | None = None,
    ) -> list[StoredFile]:
        async with self._session_factory() as session:
            statement = (
                select(StoredFile)
                .options(joinedload(StoredFile.content))
                .where(StoredFile.generation_job_id == generation_job_id)
                .order_by(StoredFile.generation_role.desc(), StoredFile.id)
            )
            if generation_attempt is not None:
                statement = statement.where(StoredFile.generation_attempt == generation_attempt)
            return list((await session.execute(statement)).scalars().all())

    async def get_or_create_object(
        self,
        *,
        object_key: str,
        sha256: str,
        mime_type: str,
        size_bytes: int,
    ) -> StoredObject:
        async with self._session_factory() as session:
            async with session.begin():
                statement = (
                    insert(StoredObject)
                    .values(
                        object_key=object_key,
                        sha256=sha256,
                        mime_type=mime_type,
                        size_bytes=size_bytes,
                        storage_state=StorageState.PENDING,
                    )
                    .on_conflict_do_nothing(index_elements=[StoredObject.sha256])
                    .returning(StoredObject.id)
                )
                inserted_id = (await session.execute(statement)).scalar_one_or_none()
                row: StoredObject | None
                if inserted_id is None:
                    row = (
                        await session.execute(
                            select(StoredObject).where(StoredObject.sha256 == sha256)
                        )
                    ).scalar_one()
                else:
                    row = await session.get(StoredObject, inserted_id)
                if row is None:
                    raise RuntimeError("存储对象记录写入后无法读取")
                return row

    @asynccontextmanager
    async def lock_object(
        self,
        object_id: UUID,
    ) -> AsyncIterator[tuple[AsyncSession, StoredObject]]:
        async with self._session_factory() as session:
            async with session.begin():
                object_record = (
                    await session.execute(
                        select(StoredObject).where(StoredObject.id == object_id).with_for_update()
                    )
                ).scalar_one_or_none()
                if object_record is None:
                    raise LookupError(f"存储对象不存在: {object_id}")
                yield session, object_record

    async def get_deletion_job(self, stored_file_id: UUID) -> FileDeletionJob | None:
        async with self._session_factory() as session:
            return (
                await session.execute(
                    select(FileDeletionJob).where(FileDeletionJob.stored_file_id == stored_file_id)
                )
            ).scalar_one_or_none()

    async def mark_deletion_failed(
        self,
        job_id: UUID,
        object_id: UUID,
        reason: str,
    ) -> FileDeletionJob:
        async with self._session_factory() as session:
            async with session.begin():
                object_record = (
                    await session.execute(
                        select(StoredObject).where(StoredObject.id == object_id).with_for_update()
                    )
                ).scalar_one_or_none()
                job = (
                    await session.execute(
                        select(FileDeletionJob)
                        .where(FileDeletionJob.id == job_id)
                        .with_for_update()
                    )
                ).scalar_one()
                job.state = FileDeletionJobState.FAILED
                job.failure_reason = reason
                if object_record is not None:
                    object_record.storage_state = StorageState.FAILED
                    object_record.failure_reason = reason
                await session.flush()
                return job

    async def prepare_deletion_retry(self, job_id: UUID) -> FileDeletionJob:
        async with self._session_factory() as session:
            async with session.begin():
                object_id = (
                    await session.execute(
                        select(FileDeletionJob.stored_object_id).where(FileDeletionJob.id == job_id)
                    )
                ).scalar_one()
                object_record = (
                    await session.execute(
                        select(StoredObject).where(StoredObject.id == object_id).with_for_update()
                    )
                ).scalar_one_or_none()
                job = (
                    await session.execute(
                        select(FileDeletionJob)
                        .where(FileDeletionJob.id == job_id)
                        .with_for_update()
                    )
                ).scalar_one()
                if job.state is FileDeletionJobState.COMPLETED:
                    return job
                job.state = FileDeletionJobState.DELETING
                job.attempts += 1
                job.failure_reason = None
                if object_record is not None:
                    object_record.storage_state = StorageState.DELETING
                await session.flush()
                return job

    async def finalize_deletion_job(self, job_id: UUID) -> FileDeletionJob:
        async with self._session_factory() as session:
            async with session.begin():
                object_id = (
                    await session.execute(
                        select(FileDeletionJob.stored_object_id).where(FileDeletionJob.id == job_id)
                    )
                ).scalar_one()
                object_record = (
                    await session.execute(
                        select(StoredObject).where(StoredObject.id == object_id).with_for_update()
                    )
                ).scalar_one_or_none()
                job = (
                    await session.execute(
                        select(FileDeletionJob)
                        .where(FileDeletionJob.id == job_id)
                        .with_for_update()
                    )
                ).scalar_one()
                if job.state is FileDeletionJobState.COMPLETED:
                    return job

                active_files = (
                    await session.execute(
                        select(func.count(StoredFile.id)).where(
                            StoredFile.content_object_id == job.stored_object_id
                        )
                    )
                ).scalar_one()
                if active_files:
                    raise StorageConflictError("对象仍存在有效业务文件引用，不能完成回收")

                if object_record is not None:
                    await session.delete(object_record)
                job.state = FileDeletionJobState.COMPLETED
                job.object_deleted = True
                job.failure_reason = None
                await session.flush()
                return job
