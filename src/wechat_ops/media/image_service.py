from dataclasses import dataclass
from uuid import UUID

from wechat_ops.media.image_processor import ImageInfo, ImageProcessor, ProcessedImage
from wechat_ops.models.file import StoredFile
from wechat_ops.storage.service import StoredFileService


@dataclass(frozen=True, slots=True)
class ImageIngestionResult:
    original: StoredFile
    processed: StoredFile
    info: ImageInfo
    processed_image: ProcessedImage


class ImageIngestionService:
    """先保存原图，再保存可追溯的处理图。"""

    def __init__(
        self,
        *,
        file_service: StoredFileService,
        processor: ImageProcessor,
    ) -> None:
        self._file_service = file_service
        self._processor = processor

    async def ingest(
        self,
        *,
        content: bytes,
        original_name: str,
        declared_mime_type: str | None,
    ) -> ImageIngestionResult:
        info = self._processor.inspect(content)
        original = await self._file_service.upload(
            content=content,
            original_name=original_name,
            declared_mime_type=declared_mime_type,
        )
        processed_image = self._processor.process(content)
        processed_name = self._processed_name(original_name, processed_image.extension)
        processed = await self._file_service.upload(
            content=processed_image.content,
            original_name=processed_name,
            declared_mime_type=processed_image.mime_type,
            derived_from_file_id=original.id,
            derivation_type="image_processed",
        )
        return ImageIngestionResult(
            original=original,
            processed=processed,
            info=info,
            processed_image=processed_image,
        )

    async def ingest_generated(
        self,
        *,
        content: bytes,
        original_name: str,
        declared_mime_type: str | None,
        generation_job_id: UUID,
        generation_attempt: int,
        generation_role_prefix: str,
    ) -> ImageIngestionResult:
        info = self._processor.inspect(content)
        original_role = f"{generation_role_prefix}_original"
        original = await self._file_service.upload_generated(
            content=content,
            original_name=original_name,
            declared_mime_type=declared_mime_type,
            generation_job_id=generation_job_id,
            generation_attempt=generation_attempt,
            generation_role=original_role,
        )
        processed_image = self._processor.process(content)
        processed_name = self._processed_name(original_name, processed_image.extension)
        processed_role = f"{generation_role_prefix}_processed"
        processed = await self._file_service.upload_generated(
            content=processed_image.content,
            original_name=processed_name,
            declared_mime_type=processed_image.mime_type,
            generation_job_id=generation_job_id,
            generation_attempt=generation_attempt,
            generation_role=processed_role,
            derived_from_file_id=original.id,
            derivation_type="image_processed",
        )
        return ImageIngestionResult(
            original=original,
            processed=processed,
            info=info,
            processed_image=processed_image,
        )

    @staticmethod
    def _processed_name(original_name: str, extension: str) -> str:
        stem = original_name.rsplit(".", maxsplit=1)[0]
        return f"{stem}-processed{extension}"
