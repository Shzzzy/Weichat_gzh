import pytest

from wechat_ops.storage.service import StoredFileService


def _service() -> StoredFileService:
    return StoredFileService(
        repository=object(),  # type: ignore[arg-type]
        storage=object(),  # type: ignore[arg-type]
        max_upload_bytes=1024 * 1024,
    )


@pytest.mark.asyncio
async def test_service_rejects_incomplete_derivation_before_storage_calls() -> None:
    service = _service()

    with pytest.raises(ValueError, match="派生文件"):
        await service.upload(
            content=b"invalid",
            original_name="图片.png",
            declared_mime_type="image/png",
            derived_from_file_id=None,
            derivation_type="image_processed",
        )


def test_service_rejects_invalid_presign_limit() -> None:
    with pytest.raises(ValueError, match="max_presign_seconds"):
        StoredFileService(
            repository=object(),  # type: ignore[arg-type]
            storage=object(),  # type: ignore[arg-type]
            max_upload_bytes=1024,
            max_presign_seconds=901,
        )
