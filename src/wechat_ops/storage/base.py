from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class StorageError(RuntimeError):
    """对象存储操作失败。"""


class ObjectNotFoundError(StorageError):
    """对象不存在。"""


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
