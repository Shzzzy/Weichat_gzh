import io
import json
import os
from uuid import uuid4

import boto3
import httpx
import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from wechat_ops.config import Settings
from wechat_ops.media.image_processor import ImageProcessor
from wechat_ops.media.image_service import ImageIngestionService
from wechat_ops.models.file import StorageState
from wechat_ops.storage.base import BucketSecurityError, ObjectNotFoundError
from wechat_ops.storage.minio import S3ObjectStorage
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LIVE_TESTS") != "1",
    reason="需要真实 MinIO 和 PostgreSQL 容器",
)


def _png_bytes(seed: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), (seed % 255, (seed * 2) % 255, 30)).save(
        buffer,
        format="PNG",
    )
    return buffer.getvalue()


def _storage() -> S3ObjectStorage:
    return S3ObjectStorage(
        endpoint_url=str(Settings(_env_file=None).minio_endpoint),
        access_key="wechat_ops",
        secret_key="wechat_ops_minio_dev",
        bucket="wechat-ops-t03-test",
        presign_expiry_seconds=300,
    )


async def test_real_minio_private_object_lifecycle() -> None:
    storage = _storage()
    await storage.ensure_bucket()
    content = b"real-minio-private-object"
    sha256 = __import__("hashlib").sha256(content).hexdigest()
    object_key = f"integration/{uuid4()}.txt"

    await storage.put_object(
        object_key,
        content,
        content_type="text/plain",
        sha256=sha256,
    )
    metadata = await storage.stat_object(object_key)
    returned = await storage.get_object(object_key)
    presigned = await storage.presigned_get_url(object_key, expires_in_seconds=90)

    assert metadata.sha256 == sha256
    assert metadata.size_bytes == len(content)
    assert returned == content

    async with httpx.AsyncClient() as client:
        public_response = await client.get(
            f"http://127.0.0.1:9000/wechat-ops-t03-test/{object_key}"
        )
        signed_response = await client.get(presigned)
    assert public_response.status_code == 403
    assert signed_response.status_code == 200
    assert signed_response.content == content

    await storage.delete_object(object_key)
    with pytest.raises(ObjectNotFoundError):
        await storage.stat_object(object_key)


async def test_existing_public_bucket_policy_is_rejected() -> None:
    bucket = f"wechat-ops-t03-public-{uuid4().hex[:8]}"
    client = boto3.client(
        "s3",
        endpoint_url="http://127.0.0.1:9000",
        aws_access_key_id="wechat_ops",
        aws_secret_access_key="wechat_ops_minio_dev",
        region_name="us-east-1",
    )
    client.create_bucket(Bucket=bucket)
    client.put_bucket_policy(
        Bucket=bucket,
        Policy=json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": "*",
                        "Action": ["s3:GetObject"],
                        "Resource": [f"arn:aws:s3:::{bucket}/*"],
                    }
                ],
            }
        ),
    )
    storage = S3ObjectStorage(
        endpoint_url=str(Settings(_env_file=None).minio_endpoint),
        access_key="wechat_ops",
        secret_key="wechat_ops_minio_dev",
        bucket=bucket,
        presign_expiry_seconds=300,
    )

    with pytest.raises(BucketSecurityError, match="公开"):
        await storage.ensure_bucket()


async def test_real_minio_and_postgres_service_reuses_shared_object(
    migrated_database: str,
) -> None:
    storage = _storage()
    await storage.ensure_bucket()
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    repository = SqlAlchemyStoredFileRepository(session_factory)
    service = StoredFileService(
        repository=repository,
        storage=storage,
        max_upload_bytes=1024 * 1024,
    )
    content = _png_bytes(uuid4().int % 255)

    first = await service.upload(
        content=content,
        original_name="真实封面.png",
        declared_mime_type="image/png",
    )
    second = await service.upload(
        content=content,
        original_name="真实封面重复.png",
        declared_mime_type="image/png",
    )
    fetched, returned = await service.read(first.id)

    assert first.id != second.id
    assert first.content_object_id == second.content_object_id
    assert first.storage_state is StorageState.READY
    assert returned == content
    assert fetched.object_key == first.object_key
    await engine.dispose()


async def test_image_ingestion_keeps_original_and_processed_relation(
    migrated_database: str,
) -> None:
    storage = _storage()
    await storage.ensure_bucket()
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    service = StoredFileService(
        repository=SqlAlchemyStoredFileRepository(session_factory),
        storage=storage,
        max_upload_bytes=2 * 1024 * 1024,
    )
    image_service = ImageIngestionService(
        file_service=service,
        processor=ImageProcessor(max_width=8, jpeg_quality=80),
    )

    result = await image_service.ingest(
        content=_png_bytes((uuid4().int % 255) + 1),
        original_name="原始配图.png",
        declared_mime_type="image/png",
    )

    assert result.original.storage_state is StorageState.READY
    assert result.processed.storage_state is StorageState.READY
    assert result.processed.derived_from_file_id == result.original.id
    assert result.processed.derivation_type == "image_processed"
    assert result.original.id != result.processed.id
    await engine.dispose()
