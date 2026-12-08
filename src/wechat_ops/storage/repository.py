from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from wechat_ops.models.file import StorageState, StoredFile


class StoredFileRepository(Protocol):
    async def get_by_id(self, file_id: UUID) -> StoredFile | None: ...

    async def get_by_sha256(self, sha256: str) -> StoredFile | None: ...

    async def create_pending(
        self,
        *,
        object_key: str,
        sha256: str,
        mime_type: str,
        size_bytes: int,
        original_name: str,
        storage_state: StorageState,
        derived_from_file_id: UUID | None,
        derivation_type: str | None,
    ) -> StoredFile: ...

    async def update_state(
        self,
        file_id: UUID,
        state: StorageState,
        reason: str | None = None,
    ) -> StoredFile: ...


class SqlAlchemyStoredFileRepository:
    """使用 PostgreSQL 唯一约束实现文件哈希级幂等。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_by_id(self, file_id: UUID) -> StoredFile | None:
        async with self._session_factory() as session:
            return await session.get(StoredFile, file_id)

    async def get_by_sha256(self, sha256: str) -> StoredFile | None:
        async with self._session_factory() as session:
            return (
                await session.execute(select(StoredFile).where(StoredFile.sha256 == sha256))
            ).scalar_one_or_none()

    async def create_pending(
        self,
        *,
        object_key: str,
        sha256: str,
        mime_type: str,
        size_bytes: int,
        original_name: str,
        storage_state: StorageState,
        derived_from_file_id: UUID | None,
        derivation_type: str | None,
    ) -> StoredFile:
        async with self._session_factory() as session:
            async with session.begin():
                statement = (
                    insert(StoredFile)
                    .values(
                        object_key=object_key,
                        sha256=sha256,
                        mime_type=mime_type,
                        size_bytes=size_bytes,
                        original_name=original_name,
                        storage_state=storage_state,
                        derived_from_file_id=derived_from_file_id,
                        derivation_type=derivation_type,
                    )
                    .on_conflict_do_nothing(index_elements=[StoredFile.sha256])
                    .returning(StoredFile.id)
                )
                inserted_id = (await session.execute(statement)).scalar_one_or_none()
                row: StoredFile | None
                if inserted_id is None:
                    row = (
                        await session.execute(select(StoredFile).where(StoredFile.sha256 == sha256))
                    ).scalar_one()
                else:
                    row = await session.get(StoredFile, inserted_id)
                if row is None:
                    raise RuntimeError("存储文件记录写入后无法读取")
                return row

    async def update_state(
        self,
        file_id: UUID,
        state: StorageState,
        reason: str | None = None,
    ) -> StoredFile:
        async with self._session_factory() as session:
            async with session.begin():
                row = (
                    await session.execute(
                        select(StoredFile).where(StoredFile.id == file_id).with_for_update()
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise LookupError(f"存储文件不存在: {file_id}")
                row.storage_state = state
                row.failure_reason = reason
                await session.flush()
                return row
