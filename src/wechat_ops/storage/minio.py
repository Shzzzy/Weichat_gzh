from __future__ import annotations

import asyncio
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from wechat_ops.storage.base import (
    ObjectMetadata,
    ObjectNotFoundError,
    StorageError,
)

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client


class S3ObjectStorage:
    """MinIO/S3 兼容适配器；Bucket 始终按私有方式创建。"""

    def __init__(
        self,
        *,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        region: str = "us-east-1",
        presign_expiry_seconds: int = 300,
    ) -> None:
        if not 1 <= presign_expiry_seconds <= 900:
            raise ValueError("预签名有效期必须在 1 到 900 秒之间")
        self._bucket = bucket
        self._presign_expiry_seconds = presign_expiry_seconds
        self._client: S3Client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=5,
                read_timeout=30,
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        )

    async def ensure_bucket(self) -> None:
        await asyncio.to_thread(self._ensure_bucket_sync)

    async def put_object(
        self,
        object_key: str,
        content: bytes,
        *,
        content_type: str,
        sha256: str,
    ) -> ObjectMetadata:
        return await asyncio.to_thread(
            partial(
                self._put_object_sync,
                object_key,
                content,
                content_type,
                sha256,
            )
        )

    async def get_object(self, object_key: str) -> bytes:
        return await asyncio.to_thread(self._get_object_sync, object_key)

    async def stat_object(self, object_key: str) -> ObjectMetadata:
        return await asyncio.to_thread(self._stat_object_sync, object_key)

    async def delete_object(self, object_key: str) -> None:
        await asyncio.to_thread(self._delete_object_sync, object_key)

    async def presigned_get_url(
        self,
        object_key: str,
        *,
        expires_in_seconds: int = 300,
    ) -> str:
        if not 1 <= expires_in_seconds <= self._presign_expiry_seconds:
            raise ValueError(f"预签名有效期不能超过 {self._presign_expiry_seconds} 秒")
        return await asyncio.to_thread(
            self._client.generate_presigned_url,
            "get_object",
            Params={"Bucket": self._bucket, "Key": object_key},
            ExpiresIn=expires_in_seconds,
        )

    def _ensure_bucket_sync(self) -> None:
        try:
            self._client.head_bucket(Bucket=self._bucket)
            return
        except ClientError as exc:
            if not self._is_missing_bucket(exc):
                raise StorageError("无法检查对象存储 Bucket") from exc

        try:
            self._client.create_bucket(Bucket=self._bucket)
        except (BotoCoreError, ClientError) as exc:
            raise StorageError("无法创建私有对象存储 Bucket") from exc

    def _put_object_sync(
        self,
        object_key: str,
        content: bytes,
        content_type: str,
        sha256: str,
    ) -> ObjectMetadata:
        try:
            response = self._client.put_object(
                Bucket=self._bucket,
                Key=object_key,
                Body=content,
                ContentType=content_type,
                Metadata={"sha256": sha256},
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageError("对象写入失败") from exc
        return ObjectMetadata(
            object_key=object_key,
            size_bytes=len(content),
            content_type=content_type,
            etag=str(response.get("ETag", "")).strip('"'),
            sha256=sha256,
            last_modified=None,
        )

    def _get_object_sync(self, object_key: str) -> bytes:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=object_key)
            content = response["Body"].read()
        except ClientError as exc:
            if self._is_missing_object(exc):
                raise ObjectNotFoundError(object_key) from exc
            raise StorageError("对象读取失败") from exc
        except BotoCoreError as exc:
            raise StorageError("对象读取失败") from exc
        return bytes(content)

    def _stat_object_sync(self, object_key: str) -> ObjectMetadata:
        try:
            response = self._client.head_object(
                Bucket=self._bucket,
                Key=object_key,
            )
        except ClientError as exc:
            if self._is_missing_object(exc):
                raise ObjectNotFoundError(object_key) from exc
            raise StorageError("对象元数据读取失败") from exc
        except BotoCoreError as exc:
            raise StorageError("对象元数据读取失败") from exc

        metadata = response.get("Metadata", {})
        last_modified = response.get("LastModified")
        return ObjectMetadata(
            object_key=object_key,
            size_bytes=int(response.get("ContentLength", 0)),
            content_type=str(response.get("ContentType", "application/octet-stream")),
            etag=str(response.get("ETag", "")).strip('"'),
            sha256=metadata.get("sha256"),
            last_modified=last_modified if isinstance(last_modified, datetime) else None,
        )

    def _delete_object_sync(self, object_key: str) -> None:
        try:
            self._client.delete_object(Bucket=self._bucket, Key=object_key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageError("对象删除失败") from exc

    @staticmethod
    def _is_missing_bucket(exc: ClientError) -> bool:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        return code in {"404", "NoSuchBucket", "NotFound"}

    @staticmethod
    def _is_missing_object(exc: ClientError) -> bool:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        return code in {"404", "NoSuchKey", "NotFound"}
