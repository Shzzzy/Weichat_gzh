from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID


class StorageError(RuntimeError):
    """对象存储操作失败。"""


class ObjectNotFoundError(StorageError):
    """对象不存在。"""


class BucketSecurityError(StorageError):
    """Bucket 的公开访问状态无法确认或不安全。"""


class StorageConflictError(StorageError):
    """文件生命周期状态与当前操作冲突。"""


class StorageIntegrityError(StorageError):
    """对象实际内容与数据库元数据不一致。"""


class StoredObjectMissingError(StorageIntegrityError):
    """数据库有文件记录，但底层对象不存在。"""


class FileInUseError(StorageError):
    """文件仍被业务记录或其他文件引用。"""

    def __init__(self, file_id: UUID, references: tuple[str, ...]) -> None:
        self.file_id = file_id
        self.references = references
        super().__init__(f"文件仍被引用: {file_id}; {', '.join(references)}")


class StorageCompensationError(StorageError):
    """对象与数据库记录的一致性补偿失败。"""

    def __init__(self, object_key: str, message: str) -> None:
        super().__init__(message)
        self.object_key = object_key


@dataclass(frozen=True, slots=True)
class ObjectMetadata:
    object_key: str
    size_bytes: int
    content_type: str
    etag: str
    sha256: str | None
    last_modified: datetime | None


class ObjectStorage(Protocol):
    async def ensure_bucket(self) -> None: ...

    async def put_object(
        self,
        object_key: str,
        content: bytes,
        *,
        content_type: str,
        sha256: str,
    ) -> ObjectMetadata: ...

    async def get_object(self, object_key: str) -> bytes: ...

    async def stat_object(self, object_key: str) -> ObjectMetadata: ...

    async def delete_object(self, object_key: str) -> None: ...

    async def presigned_get_url(
        self,
        object_key: str,
        *,
        expires_in_seconds: int = 300,
    ) -> str: ...
