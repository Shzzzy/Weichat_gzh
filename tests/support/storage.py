import asyncio
from datetime import UTC, datetime

from wechat_ops.storage.base import ObjectMetadata, ObjectNotFoundError, StorageError


class MemoryObjectStorage:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str, str]] = {}
        self.fail_put = False
        self.fail_delete = False
        self.put_count = 0
        self.delete_count = 0
        self.put_started = asyncio.Event()
        self.release_put = asyncio.Event()
        self.block_put = False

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
        self.put_count += 1
        self.put_started.set()
        if self.block_put:
            await self.release_put.wait()
        if self.fail_put:
            raise StorageError("模拟对象写入失败")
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
        self.delete_count += 1
        if self.fail_delete:
            raise StorageError("模拟对象删除失败")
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
