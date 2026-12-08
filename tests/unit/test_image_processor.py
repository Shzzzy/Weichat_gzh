import hashlib
import io

import pytest
from PIL import Image

from wechat_ops.media.image_processor import (
    ImageProcessingError,
    ImageProcessor,
)


def _jpeg_with_exif(width: int = 2400, height: int = 1200) -> bytes:
    image = Image.new("RGB", (width, height), (120, 80, 40))
    for x in range(width):
        for y in range(0, height, 24):
            image.putpixel((x, y), (x % 255, y % 255, 80))
    exif = Image.Exif()
    exif[0x010F] = "测试相机"
    # 单独保留方向字段为正常值，压缩测试重点验证尺寸和元数据清除。
    exif[0x0112] = 1
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=95, exif=exif)
    return buffer.getvalue()


def test_inspects_format_dimensions_and_mode() -> None:
    content = _jpeg_with_exif(width=32, height=16)

    info = ImageProcessor().inspect(content)

    assert info.format == "JPEG"
    assert info.mime_type == "image/jpeg"
    assert info.extension == ".jpg"
    assert info.width == 32
    assert info.height == 16
    assert info.mode == "RGB"


def test_compresses_resizes_and_removes_private_exif() -> None:
    content = _jpeg_with_exif()

    processed = ImageProcessor(max_width=1600, jpeg_quality=82).process(content)

    assert processed.width == 1600
    assert processed.height == 800
    assert processed.mime_type == "image/jpeg"
    assert processed.size_bytes == len(processed.content)
    assert processed.sha256 == hashlib.sha256(processed.content).hexdigest()
    assert processed.source_sha256 == hashlib.sha256(content).hexdigest()

    with Image.open(io.BytesIO(processed.content)) as output:
        assert len(output.getexif()) == 0
        assert output.size == (1600, 800)


def test_rejects_image_exceeding_pixel_budget_before_decode() -> None:
    content = _jpeg_with_exif(width=200, height=100)

    with pytest.raises(ImageProcessingError, match="像素"):
        ImageProcessor(max_pixels=19_000).inspect(content)


def test_rejects_image_exceeding_side_limit() -> None:
    content = _jpeg_with_exif(width=200, height=100)

    with pytest.raises(ImageProcessingError, match="边长"):
        ImageProcessor(max_side=199).inspect(content)


def test_rejects_invalid_image_payload() -> None:
    with pytest.raises(ImageProcessingError, match="图片"):
        ImageProcessor().inspect(b"not-an-image")


def test_rejects_unsupported_format() -> None:
    buffer = io.BytesIO()
    Image.new("P", (8, 8)).save(buffer, format="GIF")

    with pytest.raises(ImageProcessingError, match="格式"):
        ImageProcessor().inspect(buffer.getvalue())
